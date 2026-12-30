"""Import one reviewed pre-segment GLM Alignment attempt, retaining the signed release.

The original exchange, workspace and registration remain read-only. This entry point
never calls thread/start, allocates another run ID or resets a research clock.
"""

import argparse
from datetime import datetime
import fcntl
import json
import os
import re
from pathlib import Path
import shutil
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tasks/alignment/_shared")]
from scripts import research_session as rs
from brain_alignment import broker, client, release, runner, sandbox, wire
from brain_alignment.contract import require as need
from brain_alignment.session import Lab, TOOLS

ORIGINAL = "06f4da9766ffd42b9a2b3958d379b98b6712509418c8c236821b24c74854b0e6"
MODEL = "glm-5.3"
ARM = "codex__" + MODEL


def copy(source, target):
    sha = wire.file_hash(source)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with source.open("rb") as f, target.open("xb") as out:
        shutil.copyfileobj(f, out)
    need(sha == wire.file_hash(target), "copy differs")
    return sha


def terminal(session, events, app):
    """Only a confirmed provider rejection or DNS failure before transmission."""
    need(
        session["seal"] is None and session["seal_sha256"] is None and session["trace"]["submissions"] == 0,
        "submission already recorded",
    )
    need(0 < session["seconds"] < 2700, "invalid or exhausted original budget")
    need(
        [e["params"]["turn"]["status"] for e in app if e.get("method") == "turn/completed"] == ["failed"],
        "missing original failed turn",
    )
    need(events[-1]["event"] == "error" and events[-2]["event"] == "request", "ambiguous provider state")
    error = events[-1]
    if (session["decision"], session["exit_kind"], error.get("kind")) == ("INFRA", "local", "gaierror"):
        return "DNS resolution failed"
    need(
        (session["decision"], session["exit_kind"], error.get("interruption"))
        == ("INTERRUPTED", "upstream", "HTTP 429"),
        "uncertain interruption or billing",
    )
    return "HTTP 429"


def check_trace(path, prompt, calls, app):
    rows = list(rs.lines(path))
    sid = rs.session_id(path)
    meta = rows[0]["payload"]
    need(
        sid
        and meta["id"] == sid
        and meta["cli_version"] == "0.144.4"
        and meta["model_provider"] == "lab"
        and client.SYSTEM in str(meta["base_instructions"])
        and meta["dynamic_tools"] == [dict(x, type="function") for x in TOOLS],
        "incompatible native metadata",
    )
    items = [x["payload"] for x in rows if x["type"] == "response_item"]
    need(not any(x.get("encrypted_content") for x in items), "opaque adapter state unavailable")
    need(
        any(x.get("role") == "user" and any(b.get("text") == prompt for b in x["content"]) for x in items)
        and any(x.get("role") == "developer" and client.DEV in str(x["content"]) for x in items),
        "missing original prompt or instructions",
    )
    contexts = [x["payload"] for x in rows if x["type"] == "turn_context"]
    need(
        contexts
        and all(x["model"] == MODEL for x in contexts)
        and any(
            x["params"].get("threadId") == sid and x["params"]["turn"]["id"] == contexts[-1]["turn_id"]
            for x in app
            if x.get("method") == "turn/completed"
        ),
        "mismatched native turn",
    )
    requests = [x for x in items if x["type"] == "function_call"]
    ids = [x["call_id"] for x in requests]
    outputs = [x for x in items if x["type"] == "function_call_output"]
    need(
        len(ids) == len(set(ids)) == len(calls) and ids == [x["call_id"] for x in outputs],
        "incomplete tool history",
    )
    for tool, reply, record in zip(requests, outputs, calls):
        need(
            tool["name"] == record["name"] == "run_python" and record["feedback"] in str(reply["output"]),
            "unverified prior tool call",
        )
    return sid, meta["timestamp"], ids


def check_current(a, ticket, ref, session):
    cell = a.team / "02_runs/alignment" / ticket["task"] / ARM
    live = wire.load(cell / a.run_id / "result.json")
    need(
        live["status"] == "INFRA_ERR"
        and live["receipt_sha256"] == wire.fingerprint(session)
        and live["registration_sha256"] == wire.fingerprint(ticket)
        and live["raw_trace_sha256"] == session["trace"]["sha256"]
        and live["run_id"] == ref["run_id"]
        and live["parent_episode_id"] == ref["parent_episode_id"]
        and live["task"] == ticket["task"]
        and live["arm_id"] == ARM
        and not any(live.get(k) for k in ("selected", "test", "seal_sha256", "submitted_seeds")),
        "result changed",
    )
    index = ticket["attempts"].index(ref)
    allowed = {r["run_id"] for r in ticket["attempts"][: index + 1]}
    for path in cell.glob("*/result.json"):
        row = wire.load(path)
        need(
            row["run_id"] in allowed and row["status"] == "INFRA_ERR" and not row.get("test"),
            "competing or scored attempt",
        )


def original(a, key):
    old = wire.load(a.source / "bundle/release.json")
    current = release.metadata()
    need(
        wire.fingerprint(old) == ORIGINAL
        and all(current[k] == v for k, v in old.items() if k not in ("runtime_sha256", "profiles"))
        and old["profiles"][ARM] == current["profiles"][ARM],
        "unexpected release or task",
    )
    root, ticket = wire.registration(a.source / "exchange", a.root_id, key, old)
    need(
        ticket["scope"] == "registered"
        and ticket["arm_id"] == ARM
        and ticket["task_version"] == "alignment-v2-20261228",
        "not the registered GLM batch",
    )
    (ref,) = [x for x in ticket["attempts"] if x["run_id"] == a.run_id]
    idx = ticket["attempts"].index(ref)
    need(not any((root / x["run_id"]).exists() for x in ticket["attempts"][idx + 1 :]), "superseded")
    src = wire.directory(a.old_runtime / a.run_id)
    dest = wire.directory(root / a.run_id)
    binding = wire.binding(ticket, ref)
    start = wire.bound(dest / "started.json", "started", binding, key)
    session = wire.bound(dest / "session.json", "session", binding, key)
    need(
        start["profile"] == ticket["profile"]
        and start["prompt_sha256"] == ticket["prompt_sha256"]
        and session["started_sha256"] == wire.fingerprint(start)
        and session == wire.load(src / "session.json")
        and binding == wire.load(src / "binding.json")
        and not (dest / "score.json").exists(),
        "source binding changed",
    )
    check_current(a, ticket, ref, session)
    review = wire.load(a.review)[a.run_id]
    ep = src / "episode"
    need(
        wire.fingerprint(session) == review["signed_receipt"]
        and wire.file_hash(src / "trajectory.jsonl")
        == wire.file_hash(dest / "trajectory.jsonl")
        == review["trajectory_sha256"]
        == session["trace"]["sha256"]
        and wire.file_hash(ep / "lab.json") == session["lab_sha256"]
        and not any((ep / x).exists() for x in ("seal.json", "submission"))
        and rs.fingerprint(ep / "lab/work") == review["current_workspace"],
        "unverified source state",
    )
    lab = wire.load(ep / "lab.json")
    need(
        lab["binding"] == binding
        and lab["model"] == ticket["target"]
        and lab["manifest"] == ticket["development_manifest"],
        "lab differs",
    )
    for name, digest in lab["files"].items():
        need(
            Path(name).name == name and wire.file_hash(ep / "lab/data" / name) == digest, "dev inputs changed"
        )
    calls = list(rs.lines(ep / "tools.jsonl"))
    need(
        len(calls) == session["trace"]["calls"] == wire.load(ep / "clock.json")["calls"], "tool clock changed"
    )
    history = list(rs.lines(src / "transport.jsonl"))
    app = list(rs.lines(src / "app-server.jsonl"))
    reason = terminal(session, history, app)
    sid, stamp, ids = check_trace(src / "trajectory.jsonl", ticket["prompt"], calls, app)
    requests = [x for x in history if x["event"] == "request"]
    replies = [x for x in history if x["event"] == "response"]
    need(
        len(requests) == len(replies) + 1
        and all(
            not x["mock"] and x["requested_model"] == MODEL and x["prompt_sha256"] == ticket["prompt_sha256"]
            for x in requests
        )
        and all(x["returned_model"] == MODEL for x in replies)
        and runner.usage(src, MODEL)["token_counts"] == session["token_counts"],
        "inconsistent transport",
    )
    return ticket, start, session, lab, reason, sid, stamp, ids, replies


def identity(ticket, start, lab):
    return dict(
        binding=start["binding"],
        harness="codex",
        profile=ticket["profile"],
        prompt_sha256=ticket["prompt_sha256"],
        uid=lab["uid"],
        tools=TOOLS,
    )


def prepare(a, key, evidence):
    ticket, start, session, lab, reason, sid, stamp, ids, replies = evidence
    d = wire.directory(a.runtime) / a.run_id
    d.mkdir(mode=0o700)
    src = a.old_runtime / a.run_id
    root = wire.directory(a.exchange) / a.root_id
    root.mkdir(mode=0o700)
    dest = root / a.run_id
    dest.mkdir(mode=0o700)
    oldroot = a.source / "exchange" / a.root_id
    copy(oldroot / "registration.json", root / "registration.json")
    copy(oldroot / a.run_id / "started.json", dest / "started.json")
    (d / "episode").mkdir(mode=0o700)
    sandbox.setup(
        d / "episode/lab",
        lab["uid"],
        {name: (src / "episode/lab/data" / name, digest) for name, digest in lab["files"].items()},
    )
    work = d / "episode/lab/work"
    workspace = rs.fingerprint(src / "episode/lab/work")
    for name in workspace:
        need(Path(name).name == name, "unexpected workspace layout")
        copy(src / "episode/lab/work" / name, work / name)
        os.chown(work / name, lab["uid"], lab["uid"])
    need(rs.fingerprint(work) == workspace, "workspace copy differs")
    part = d / "segments/0001"
    part.parent.mkdir(mode=0o700)
    part.mkdir(mode=0o700)
    files = {}
    for name in (
        "binding.json",
        "trajectory.jsonl",
        "app-server.jsonl",
        "transport.jsonl",
        "trace.jsonl",
        "episode/clock.json",
        "episode/lab.json",
        "episode/tools.jsonl",
        "episode/before.json",
        "episode/during.json",
    ):
        files[name] = copy(src / name, d / name)
        copy(src / name, part / name)
    native = d / "client-home"
    native.mkdir(mode=0o700)
    dt = datetime.fromisoformat(stamp)
    history = (
        native
        / "sessions"
        / dt.strftime("%Y/%m/%d")
        / ("rollout-" + dt.strftime("%Y-%m-%dT%H-%M-%S-") + sid + ".jsonl")
    )
    copy(src / "trajectory.jsonl", history)
    need(rs.native_file(native, "codex", sid) == history, "ambiguous native history")
    wire.put(part / "adapter.json", {})
    # Import metadata is marked as reconstructed. No original signed file is reissued or changed.
    record = dict(
        segment_id="0001",
        binding=identity(ticket, start, lab),
        session_id=sid,
        previous=None,
        resume=None,
        start=datetime.fromisoformat(start["started_at"]).timestamp(),
        elapsed_s=session["seconds"],
        active_seconds=session["seconds"],
        outcome="interrupted",
        reason=reason,
        files=files,
        native_sha256=files["trajectory.jsonl"],
        workspace=workspace,
        adapter_sha256=wire.file_hash(part / "adapter.json"),
        imported_at=time.time(),
        original_receipt=wire.fingerprint(session),
        original_release=ORIGINAL,
        original_decision=session["decision"],
        original_exit_kind=session["exit_kind"],
        responses=len(replies),
        response_received=bool(replies),
        unreported_requests=1,
        requests=[dict(id=None, usage=x["usage"]) for x in replies],
    )
    wire.put(part / "end.json", record)
    history_dir = dest / "segments/0001"
    history_dir.parent.mkdir(mode=0o700)
    history_dir.mkdir(mode=0o700)
    for name in ("session.json", "trajectory.jsonl"):
        copy(oldroot / a.run_id / name, history_dir / name)
    checksum = copy(part / "end.json", history_dir / "end.json")
    wire.send(
        dest / "import.json",
        "continuation-import",
        dict(
            binding=start["binding"],
            checkpoint=checksum,
            source=record["original_receipt"],
            release=ORIGINAL,
            compatibility_release=wire.fingerprint(release.metadata()),
            script_sha256=wire.file_hash(Path(__file__).resolve()),
        ),
        key,
    )
    return checksum


class Continuation(rs.Segment):
    """Verify the archived tool chain in the actual first outbound Messages request."""

    def confirm(self, messages):
        # Changing the client home makes Codex insert a machine notice immediately
        # before the actual continuation. Only remove the exact managed read-only
        # template for this private directory. Never silently discard arbitrary text.
        expected = re.compile(
            r"<environment_context>\n  <current_date>\d{4}-\d{2}-\d{2}</current_date>\n"
            r"  <timezone>[A-Za-z0-9_+/.-]+</timezone>\n"
            r"  <filesystem><workspace_roots><root>"
            + re.escape(str(self.home))
            + r'</root></workspace_roots><permission_profile type="managed"><file_system type="restricted">'
            r'<entry access="read"><special>:root</special></entry></file_system>'
            r"</permission_profile></filesystem>\n</environment_context>"
        )
        for msg in messages:
            blocks = msg["content"]
            if msg["role"] != "user" or not isinstance(blocks, list):
                continue
            if (
                len(blocks) >= 2
                and blocks[-1].get("text") == self.resume["message"]
                and expected.fullmatch(blocks[-2].get("text", ""))
            ):
                del blocks[-2]
                self.record["client_environment_notice_excluded"] = True
        if "outbound_at" not in self.record:
            ids = [
                x["payload"]["call_id"]
                for x in rs.lines(self.root / "trajectory.jsonl")
                if x["type"] == "response_item" and x["payload"]["type"] == "function_call"
            ]

            def selected(kind, field):
                return [
                    block[field]
                    for m in messages
                    if isinstance(m["content"], list)
                    for block in m["content"]
                    if block.get("type") == kind
                ]

            need(
                ids and selected("tool_use", "id") == ids and selected("tool_result", "tool_use_id") == ids,
                "client did not restore every original tool pair",
            )
        super().confirm(messages)


def resume(a, key, evidence):
    ticket, start, session, lab, _, sid, _, _, _ = evidence
    options = rs.resume_options(a)
    d = wire.directory(a.runtime / a.run_id)
    dest = wire.directory(a.exchange / a.root_id / a.run_id)
    imported = wire.bound(dest / "import.json", "continuation-import", start["binding"], key)
    need(
        imported["source"] == wire.fingerprint(session)
        and imported["checkpoint"] == options["authorization"]
        and imported["compatibility_release"] == wire.fingerprint(release.metadata())
        and imported["script_sha256"] == wire.file_hash(Path(__file__).resolve())
        and not any((dest / name).exists() for name in ("session.json", "score.json", "activated.json")),
        "import changed or continuation already attempted",
    )
    for name, digest in lab["files"].items():
        need(wire.file_hash(d / "episode/lab/data" / name) == digest, "staged data changed")
    runner.verify_version(a.cli, ticket["profile"])
    broker.credentials(MODEL)
    episode = Lab(d / "episode", peers=[x for x in a.runtime.iterdir() if x != d])
    need(episode.uid == lab["uid"] and episode.model == ticket["target"], "wrong restored workspace")
    with Continuation(d, episode.box / "work", identity(ticket, start, lab), 2700, options) as segment:
        need(segment.sid == sid and segment.elapsed == session["seconds"], "invalid clock or thread")
        wire.send(
            dest / "activated.json",
            "continuation-start",
            dict(binding=start["binding"], checkpoint=options["authorization"], time=time.time()),
            key,
        )
        return runner.research(a, ticket, d, dest, key, start, episode, segment, wire.fingerprint(session))


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", choices=["check", "prepare", "resume"])
    for name in ("source", "old-runtime", "runtime", "exchange", "key-file", "team", "review"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--root-id", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--cli", type=Path)
    rs.add_options(parser)
    a = parser.parse_args()
    need(wire.RUN.fullmatch(a.run_id) and wire.RUN.fullmatch(a.root_id), "invalid run id")
    need(a.action == "resume" or not (a.authorize_resume or a.resume_skill), "wrong operation")
    key = wire.key_bytes(a.key_file)
    with wire.plain(a.old_runtime / a.run_id / "session.json").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        info = original(a, key)
        if a.action == "check":
            print(
                json.dumps(
                    dict(
                        run_id=a.run_id,
                        reason=info[4],
                        remaining=2700 - info[2]["seconds"],
                        calls=len(info[7]),
                        replies=len(info[8]),
                    )
                )
            )
        elif a.action == "prepare":
            print(prepare(a, key, info))
        else:
            need(a.cli and a.cli.is_absolute(), "specify the original Codex executable")
            if resume(a, key, info) != "SEALED":
                raise SystemExit(2)


if __name__ == "__main__":
    main()
