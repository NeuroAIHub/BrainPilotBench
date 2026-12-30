"""One native research session per attempt. Resume only an authenticated interruption."""

import json
import os
import shutil
import signal
import subprocess
import tempfile
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from scripts import research_session as rs
from . import broker, resources, wire
from .broker import MODEL
from .client import run_cli
from .contract import require as need
from .release import metadata
from .session import TOOLS, Lab


def now():
    return datetime.now(timezone.utc).isoformat()


def decision(sealed, exit_kind, rejected=False):
    if sealed and exit_kind == "completed":
        return "SEALED"
    if exit_kind == "upstream":
        return "INTERRUPTED"
    if exit_kind == "deadline":
        return "DEADLINE"
    if exit_kind == "completed":
        return "INVALID" if rejected else "STOPPED"
    return "INFRA"


def timeout(*_):
    raise TimeoutError("session deadline")


def visibility(episode):
    probes = []
    for phase in ("before", "during", "after"):
        p = episode / (phase + ".json")
        if p.exists():
            row = wire.load(p)
            need(row["offline"] and row["uid"] > 0, "unsafe development worker")
            at = datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            probes.append(dict(phase=phase, denied=row["denied"], at_utc=at))
    return probes


def verify_version(binary, profile):
    output = subprocess.check_output(
        [str(binary), "--version"],
        text=True,
        timeout=15,
        env=dict(PATH=os.environ["PATH"], DISABLE_AUTOUPDATER="1"),
    ).split()
    expected = profile["harness_version"]
    if profile["harness"] == "codex":
        need(output[:2] == ["codex-cli", expected], "wrong Codex version")
    else:
        need(output[0] == expected and "Claude Code" in " ".join(output), "wrong Claude Code version")


def usage(d, model=MODEL):
    items = (
        [json.loads(line) for line in (d / "transport.jsonl").read_text().splitlines()]
        if (d / "transport.jsonl").exists()
        else []
    )
    counts = Counter()
    for item in items:
        if item["event"] == "response":
            need(item["returned_model"] == model, "unexpected response model")
            counts.update(item["usage"])
    efforts = {item.get("sent_effort") for item in items if item["event"] == "request"}
    return dict(
        returned_model=model if counts else None,
        token_counts=dict(counts),
        sent_effort=next(iter(efforts)) if len(efforts) == 1 else None,
    )


def smoke(harness, cli, model=MODEL):
    from .session import TOOLS

    seen = []

    def call(name, args):
        seen.append(name)
        return 0, "score 2718" if name == "run_python" else "Submission frozen"

    with tempfile.TemporaryDirectory() as root:
        d = Path(root)
        run_cli(
            harness,
            cli,
            d,
            "Perform an offline test of the two permitted tools.",
            TOOLS,
            call,
            mock=True,
            model=model,
        )
        rows = [json.loads(line) for line in (d / "transport.jsonl").read_text().splitlines()]
        need(
            seen == ["run_python", "submit"]
            and sum(x.get("usage", {}).get("output_tokens", 0) for x in rows) == 45000,
            "incomplete offline exchange",
        )
        need((d / "trajectory.jsonl").stat().st_size > 0, "missing CLI trajectory")
        print(harness, "offline tools and trajectory OK")


def attempt(a, ticket, ref, root, key, peers):
    binding = wire.binding(ticket, ref)
    rid = ref["run_id"]
    d = a.runtime / rid
    dest = root / rid
    resume = getattr(a, "action", None) == "resume"
    episode = d / "episode"
    if resume:
        options = rs.resume_options(a)
        wire.directory(d)
        wire.directory(dest)
        start = wire.bound(dest / "started.json", "started", binding, key)
        prev = wire.bound(dest / "session.json", "session", binding, key)
        need(
            prev == wire.load(d / "session.json")
            and prev["started_sha256"] == wire.fingerprint(start)
            and prev["decision"] == "INTERRUPTED"
            and prev["exit_kind"] == "upstream"
            and prev["checkpoint"] == options["authorization"]
            and prev["trace"]["sha256"] == wire.file_hash(dest / "trajectory.jsonl")
            and prev["lab_sha256"] == wire.file_hash(episode / "lab.json")
            and start["profile"] == ticket["profile"]
            and start["prompt_sha256"] == ticket["prompt_sha256"]
            and not (dest / "score.json").exists()
            and wire.load(d / "binding.json") == binding,
            "not an authenticated paused run",
        )
        lab = Lab(episode, peers=peers)
        need(lab.uid == a.uid and lab.model == ticket["target"], "wrong original lab")
        for name, checksum in lab.files.items():
            need(wire.file_hash(lab.box / "data" / name) == checksum, "development inputs changed")
        parent = wire.fingerprint(prev)
    else:
        options = parent = None
        dest.mkdir(mode=0o700)
        d.mkdir(mode=0o700)
        start = dict(
            binding=binding,
            started_at=now(),
            prompt_sha256=ticket["prompt_sha256"],
            profile=ticket["profile"],
        )
        wire.send(dest / "started.json", "started", start, key)
        wire.put(d / "binding.json", binding)
        lab = Lab.create(
            episode,
            ticket["target"],
            a.uid,
            a.data,
            a.manifest,
            ticket["development_manifest"],
            peers=peers,
            binding=binding,
        )
    profile = ticket["profile"]
    identity = dict(
        binding=binding,
        harness=profile["harness"],
        profile=profile,
        prompt_sha256=ticket["prompt_sha256"],
        uid=lab.uid,
        tools=TOOLS,
    )
    with rs.Segment(d, lab.box / "work", identity, metadata()["limits"]["seconds"], options) as segment:
        if resume:
            need(segment.elapsed == prev["seconds"], "clock differs from receipt")
        return research(a, ticket, d, dest, key, start, lab, segment, parent)


def research(a, ticket, d, dest, key, start, lab, segment, parent):
    binding = start["binding"]
    rid = d.name
    episode = lab.root
    print(rid, "RESUMING" if parent else "RUNNING", flush=True)
    kind = "local"
    reason = None
    old = signal.getsignal(signal.SIGALRM)
    clock = wire.load(episode / "clock.json")
    segment.begin()
    clock["start"] = segment.started - segment.elapsed
    wire.put(episode / "clock.json", clock, replace=True)
    try:
        signal.signal(signal.SIGALRM, timeout)
        signal.setitimer(signal.ITIMER_REAL, lab.remaining())
        run_cli(
            ticket["profile"]["harness"],
            a.cli.resolve(),
            d,
            ticket["prompt"],
            TOOLS,
            lab.execute,
            model=ticket["profile"]["model"],
            segment=segment,
        )
        kind = "completed"
    except broker.Interruption as exc:
        kind, reason = "upstream", str(exc)
    except TimeoutError:
        kind = "deadline"
    except Exception as exc:
        wire.put(segment.path / "error.json", dict(kind=type(exc).__name__))
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)
    elapsed = time.monotonic() - segment.started
    if elapsed + segment.elapsed >= segment.limit and kind == "upstream":
        kind = "deadline"
    finished = now()
    seal = episode / "seal.json"
    tools = episode / "tools.jsonl"
    calls = list(map(json.loads, tools.read_text().splitlines())) if tools.exists() else []
    rejected = any(x["name"] == "submit" and x["status"] for x in calls)
    result = decision(seal.exists(), kind, rejected)
    trace = d / "trajectory.jsonl"
    trace_sha = None
    if trace.exists() and trace.stat().st_size:
        trace_sha = wire.file_hash(trace)
    elif result == "SEALED":
        result = "REVIEW"
    if result != "INTERRUPTED":
        try:
            lab.probe("after")
        except (RuntimeError, ValueError, OSError):
            result = "REVIEW"
    counts = usage(d, ticket["profile"]["model"])
    if result == "SEALED" and (not counts["returned_model"] or not counts["token_counts"]):
        result = "REVIEW"
    events = Counter(
        x["event"] for x in rs.lines(d / "transport.jsonl") if x.get("segment_id") == segment.path.name
    )
    segment.finish(
        {"upstream": "interrupted", "deadline": "deadline", "completed": "completed"}.get(kind, "review"),
        elapsed,
        reason,
        [
            "binding.json",
            "trajectory.jsonl",
            "trace.jsonl",
            "transport.jsonl",
            "app-server.jsonl",
            "episode/clock.json",
            "episode/lab.json",
            "episode/tools.jsonl",
            "episode/seal.json",
            "episode/submission/solution.py",
            "episode/submission/report.md",
        ],
        events["response"],
        events["request"] - events["response"],
    )
    # A seal before an interrupted final turn remains a checkpoint, ineligible for grading.
    delivered = result == "SEALED"
    session = dict(
        binding=binding,
        started_sha256=wire.fingerprint(start),
        finished_at=finished,
        seconds=segment.elapsed,
        exit_kind=kind,
        decision=result,
        rejected=rejected,
        seal=wire.load(seal) if delivered else None,
        seal_sha256=wire.file_hash(seal) if delivered else None,
        lab_sha256=wire.file_hash(episode / "lab.json"),
        trace=dict(
            sha256=trace_sha,
            calls=len(calls),
            submissions=sum(x["name"] == "submit" and not x["status"] for x in calls) if delivered else 0,
        ),
        visibility=visibility(episode),
        previous_session=parent,
        checkpoint=rs.digest(segment.path / "end.json"),
        segment_id=segment.path.name,
        native_session_resumed=bool(parent),
        **counts,
    )
    # Keep each signed receipt immutable. The top-level pair is the current view.
    history = dest / "segments"
    history.mkdir(mode=0o700, exist_ok=True)
    branch = wire.directory(history) / segment.path.name
    branch.mkdir(mode=0o700)
    if trace_sha:
        shutil.copyfile(trace, branch / "trajectory.jsonl")
        need(wire.file_hash(branch / "trajectory.jsonl") == trace_sha, "trajectory changed")
        tmp = branch / "current"
        shutil.copyfile(trace, tmp)
        os.replace(tmp, dest / "trajectory.jsonl")
    shutil.copyfile(segment.path / "end.json", branch / "end.json")
    wire.send(branch / "session.json", "session", session, key)
    wire.put(d / "session.json", session, replace=bool(parent))
    wire.put(dest / "session.json", wire.load(branch / "session.json"), replace=bool(parent))
    print(rid, result, session["seal_sha256"] or "", flush=True)
    return result


def start(a):
    key = wire.key_bytes(a.key_file)
    root, ticket = wire.registration(a.exchange, a.run_id, key, metadata())
    need(ticket["scope"] != "legacy", "a historical episode cannot be launched")
    a.runtime = wire.directory(a.runtime)
    need(
        not a.runtime.is_relative_to(root.parent) and not root.parent.is_relative_to(a.runtime),
        "keep workspaces separate",
    )
    resume = getattr(a, "action", None) == "resume"
    for ref in ticket["attempts"]:
        if resume and ref["run_id"] == a.run_id:
            continue
        for base in (root, a.runtime):
            need(
                not os.path.lexists(base / ref["run_id"]),
                "attempt already started or unknown, review its receipts",
            )
    need(type(a.uid) is int and 0 < a.uid < 2**31 and os.geteuid() == 0, "use the isolated operator host")
    verify_version(a.cli.resolve(), ticket["profile"])
    resources.verify(a.data, ticket["target"], "development", a.manifest, ticket["development_manifest"])
    broker.credentials(ticket["profile"]["model"])
    peers = [p for p in a.runtime.glob("run-*") if not p.is_symlink() and p.name != a.run_id]
    return attempt(a, ticket, ticket["attempts"][0], root, key, peers)
