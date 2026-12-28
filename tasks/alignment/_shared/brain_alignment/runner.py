"""One fresh CLI session per registered attempt. Only structured tool calls can seal."""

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

from . import broker, resources, wire
from .broker import MODEL
from .client import run_cli
from .contract import require as need
from .release import metadata
from .session import TOOLS, Lab


def now():
    return datetime.now(timezone.utc).isoformat()


def decision(sealed, exit_kind, rejected=False):
    if sealed:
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
    # Exclusive claims on both the durable exchange and local workspace. Never
    # remove a marker, even if the process dies before receiving a response.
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
    print(rid, "RUNNING", flush=True)
    began = time.monotonic()
    episode = d / "episode"
    lab = None
    kind = "local"
    old = signal.getsignal(signal.SIGALRM)
    try:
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
        signal.signal(signal.SIGALRM, timeout)
        signal.setitimer(signal.ITIMER_REAL, lab.remaining())
        run_cli(
            ticket["profile"]["harness"], a.cli.resolve(), d, ticket["prompt"], TOOLS,
            lab.execute, model=ticket["profile"]["model"],
        )
        kind = "completed"
    except broker.Interruption:
        kind = "upstream"
    except TimeoutError:
        kind = "deadline"
    except Exception as exc:
        wire.put(d / "error.json", dict(kind=type(exc).__name__))
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)
    elapsed = round(time.monotonic() - began, 3)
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
        with trace.open("rb") as src, (dest / "trajectory.jsonl").open("xb") as dst:
            shutil.copyfileobj(src, dst)
        need(wire.file_hash(dest / "trajectory.jsonl") == trace_sha, "trajectory changed")
    elif seal.exists():
        result = "REVIEW"
    if lab:
        try:
            lab.probe("after")
        except (RuntimeError, ValueError, OSError):
            result = "REVIEW"
    counts = usage(d, ticket["profile"]["model"])
    if seal.exists() and (not counts["returned_model"] or not counts["token_counts"]):
        result = "REVIEW"
    session = dict(
        binding=binding,
        started_sha256=wire.fingerprint(start),
        finished_at=finished,
        seconds=elapsed,
        exit_kind=kind,
        decision=result,
        rejected=rejected,
        seal=wire.load(seal) if seal.exists() else None,
        seal_sha256=wire.file_hash(seal) if seal.exists() else None,
        lab_sha256=wire.file_hash(episode / "lab.json") if lab else None,
        trace=dict(
            sha256=trace_sha,
            calls=len(calls),
            submissions=sum(x["name"] == "submit" and not x["status"] for x in calls),
        ),
        visibility=visibility(episode),
        **counts,
    )
    wire.put(d / "session.json", session)
    wire.send(dest / "session.json", "session", session, key)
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
    for ref in ticket["attempts"]:
        for base in (root, a.runtime):
            need(
                not os.path.lexists(base / ref["run_id"]),
                "attempt already started or unknown, review its receipts",
            )
    need(
        type(a.uid) is int and 0 < a.uid < 2**31 and os.geteuid() == 0, "use the isolated operator host"
    )
    verify_version(a.cli.resolve(), ticket["profile"])
    resources.verify(a.data, ticket["target"], "development", a.manifest, ticket["development_manifest"])
    broker.credentials(ticket["profile"]["model"])
    peers = [p for p in a.runtime.glob("run-*") if not p.is_symlink()]
    for ref in ticket["attempts"]:
        # A retry may follow a long call. Recheck both the release and binary
        # on the new attempt instead of using mutable files from the first one.
        if ref != ticket["attempts"][0]:
            wire.verify(ticket, metadata(), a.run_id)
            verify_version(a.cli.resolve(), ticket["profile"])
        result = attempt(a, ticket, ref, root, key, peers)
        if result != "INTERRUPTED":
            break
        peers.append(a.runtime / ref["run_id"])
    return result
