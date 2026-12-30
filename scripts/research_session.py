"""Private, same-run checkpoints for the two managed research clients."""

import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

POLICY = "skills/brainbench/assets/resume-prompt.json"


def check(ok, error):
    if not ok:
        raise ValueError(error)


def digest(path):
    check(path.resolve(strict=True) == path.absolute() and path.is_file(), "unsafe checkpoint file")
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def save(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        json.dump(value, f, allow_nan=False, ensure_ascii=False, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def policy(repo):
    """Read the clean asset from one checkout, without executing any Internal code."""
    repo = Path(repo).absolute()
    path = repo / POLICY
    digest(path)
    rev = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"], text=True).strip()
    check(re.fullmatch("[0-9a-f]{40}", rev), "missing Skill revision")
    raw = subprocess.check_output(["git", "-C", repo, "show", rev + ":" + POLICY])
    check(raw == path.read_bytes(), "uncommitted resume message")
    message = json.loads(raw)["message"]
    check(
        isinstance(message, str) and message and message.strip() == message and "\x00" not in message,
        "invalid resume message",
    )
    return dict(
        skill_commit=rev, message=message, message_sha256=hashlib.sha256(message.encode()).hexdigest()
    )


def add_options(parser):
    parser.add_argument("--resume-skill", type=Path, help="Internal checkout containing the standard message")
    parser.add_argument("--authorize-resume", help="Reviewed end.json SHA-256, after upstream charge review")


def resume_options(args):
    auth = getattr(args, "authorize_resume", None)
    repo = getattr(args, "resume_skill", None)
    check(
        auth and repo and re.fullmatch("[0-9a-f]{64}", auth), "resume requires reviewed checkpoint and Skill"
    )
    return dict(authorization=auth, **policy(repo))


def lines(path):
    if path.is_file():
        with path.open("rb") as stream:
            for line in stream:
                if line.strip():
                    yield json.loads(line)


def fingerprint(work):
    check(work.is_dir() and work.resolve(strict=True) == work.absolute(), "missing or linked workspace")
    files = {}
    for f in sorted(work.rglob("*")):
        check(not f.is_symlink(), "linked workspace entry")
        if not f.is_dir():
            check(f.is_file() and f.stat().st_nlink == 1, "unexpected workspace file")
            files[str(f.relative_to(work))] = digest(f)
    return files


def session_id(path):
    return identifier(lines(path))


def identifier(rows):
    ids = set()
    for row in rows:
        if row.get("type") == "session_meta":
            ids.add(row["payload"]["id"])
        elif row.get("type") == "thread.started":
            ids.add(row["thread_id"])
        elif row.get("type") == "system" and row.get("subtype") == "init":
            ids.add(row["session_id"])
    if not ids:
        return None
    check(len(ids) == 1 and re.fullmatch(r"[0-9a-fA-F-]{36}", next(iter(ids))), "ambiguous session ID")
    return ids.pop()


def require_completed(root):
    """Fresh protocol research is eligible only after a verified natural end."""
    launch = root / "launch.json"
    if not launch.is_file() or json.loads(launch.read_bytes()).get("segment_protocol") != 1:
        return
    d = sorted((root / "segments").iterdir())[-1]
    record = json.loads((d / "end.json").read_bytes())
    check(
        record["outcome"] == "completed"
        and record["session_id"]
        and record["active_seconds"] == json.loads((root / "elapsed.json").read_bytes())["seconds"]
        and json.loads((root / "exit.json").read_bytes())["code"] == 0
        and not (root / "transport-error.json").exists(),
        "research has no verified natural end",
    )
    for name in ("launch.json", "trajectory.jsonl", "responses.jsonl", "prompt.md", "system.md"):
        check(digest(root / name) == record["files"][name], "changed final research evidence")


def native_file(home, harness, sid):
    if not sid:
        return None
    if harness == "codex":
        matches = list((home / "sessions").glob("**/rollout-*-" + sid + ".jsonl"))
    else:
        matches = list((home / ".claude/projects").glob("*/" + sid + ".jsonl"))
    if len(matches) != 1 or not matches[0].stat().st_size:
        return None
    return matches[0]


class Segment:
    """Reserve before dispatch. An unclosed segment blocks all further launches."""

    def __init__(self, root, work, binding, limit, resume=None):
        self.root, self.work, self.binding = root, work, binding
        self.home = root / "client-home"
        self.records = root / "segments"
        self.resume, self.limit = resume, limit
        self.sid = None
        self.prior = []
        self.elapsed = 0.0
        self.started = None
        self.client_cache = {}

    def __enter__(self):
        check(self.root.resolve(strict=True) == self.root.absolute(), "unsafe run path")
        check(not self.root.stat().st_mode & 0o077, "use a private run directory")
        self.lock = os.open(self.root, os.O_DIRECTORY | os.O_RDONLY)
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.reserve()
            return self
        except BaseException:
            os.close(self.lock)
            raise

    def __exit__(self, *_):
        os.close(self.lock)

    def reserve(self):
        if self.resume is None:
            self.records.mkdir(mode=0o700)
            self.home.mkdir(mode=0o700)
        else:
            for directory in (self.home, self.records):
                check(
                    directory.resolve(strict=True) == directory.absolute()
                    and directory.is_dir()
                    and not directory.stat().st_mode & 0o077,
                    "invalid saved session",
                )
            parent = None
            for n, d in enumerate(sorted(self.records.iterdir()), 1):
                check(d.name == f"{n:04d}" and not d.is_symlink(), "segment gap")
                end = d / "end.json"
                token = digest(end)
                item = json.loads(end.read_bytes())
                check(
                    item["binding"] == self.binding
                    and item["previous"] == parent
                    and item["outcome"] == "interrupted",
                    "different or completed research",
                )
                check(
                    item["session_id"] and (self.sid is None or self.sid == item["session_id"]),
                    "native session cannot be identified",
                )
                check(math.isfinite(item["elapsed_s"]) and item["elapsed_s"] >= 0, "invalid duration")
                for name, checksum in item["files"].items():
                    check(digest(d / name) == checksum, "archived evidence changed")
                self.sid = item["session_id"]
                self.elapsed += item["elapsed_s"]
                check(self.elapsed == item["active_seconds"], "invalid cumulative clock")
                self.prior.append(item)
                parent = token
            check(parent and parent == self.resume["authorization"], "stale or missing authorization")
            last = self.prior[-1]
            check(self.elapsed < self.limit, "research budget exhausted")
            check(last["reason"], "unknown cause, review before continuing")
            native = native_file(self.home, self.binding["harness"], self.sid)
            check(native and digest(native) == last["native_sha256"], "native session missing or changed")
            check(fingerprint(self.work) == last["workspace"], "workspace changed after interruption")
            for name, checksum in last["files"].items():
                check(digest(self.root / name) == checksum, "changed research evidence")
            cache = self.records / f"{len(self.prior):04d}" / "adapter.json"
            check(digest(cache) == last["adapter_sha256"], "changed adapter state")
            self.client_cache = json.loads(cache.read_bytes())
            check(
                "trajectory.jsonl" in last["files"]
                and session_id(self.root / "trajectory.jsonl") == self.sid,
                "wrong previous session",
            )
        self.path = self.records / f"{len(self.prior) + 1:04d}"
        self.path.mkdir(mode=0o700)
        self.record = dict(
            binding=self.binding,
            segment_id=self.path.name,
            previous=self.resume["authorization"] if self.resume else None,
            resume=self.resume,
            prepared_at=time.time(),
        )
        save(self.path / "start.json", self.record)

    def begin(self):
        self.record["start"] = time.time()
        self.started = time.monotonic()
        return self.limit - self.elapsed

    def text(self, original):
        return self.resume["message"] if self.resume else original

    def sent(self):
        if self.resume:
            self.record["sent_at"] = time.time()
            save(self.path / "sent.json", dict(session_id=self.sid, **self.record))

    def confirm(self, messages):
        if self.resume and "outbound_at" not in self.record:
            # Do not accept a CLI which silently started a new thread or lost its history.
            users = [item for item in messages if item.get("role") == "user"]
            check(len(users) >= 2, "missing resumed conversation")
            body = users[-1]["content"]
            texts = (
                [body]
                if isinstance(body, str)
                else [b["text"] for b in body if b.get("type") in ("text", "input_text")]
            )
            check(texts == [self.resume["message"]], "unexpected continuation text")
            self.record["outbound_at"] = time.time()

    def finish(self, outcome, elapsed, reason, filenames, responses, unanswered):
        sid = session_id(self.root / "trajectory.jsonl")
        check(self.sid is None or self.sid == sid, "client changed native session")
        native = native_file(self.home, self.binding["harness"], sid)
        save(self.path / "adapter.json", self.client_cache)
        files = {}
        for name in filenames:
            f = self.root / name
            if f.is_file():
                files[name] = digest(f)
                target = self.path / name
                target.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
                shutil.copyfile(f, target)
        self.elapsed += elapsed
        if outcome == "interrupted" and self.elapsed >= self.limit:
            outcome = "deadline"
        if outcome == "completed":
            check(sid, "natural termination without a session ID")
        if self.resume and outcome == "completed":
            check("outbound_at" in self.record and responses, "missing continuation acknowledgement")
        if outcome == "interrupted":
            # Keep the exact pre-resume files even when the next turn overwrites them.
            fileset = fingerprint(self.work)
            for name, checksum in fileset.items():
                dst = self.path / "workspace" / name
                dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                shutil.copyfile(self.work / name, dst)
                check(digest(dst) == checksum, "changed snapshot")
            if native:
                shutil.copyfile(native, self.path / "native.jsonl")
        else:
            fileset = {}
        source = "responses.jsonl" if "responses.jsonl" in filenames else "transport.jsonl"
        requests = [
            dict(id=item.get("response_id"), usage=item.get("provider_usage", item["usage"]))
            for item in lines(self.root / source)
            if item.get("segment_id") == self.path.name and "usage" in item
        ]
        check(0 <= unanswered and len(requests) == responses, "inconsistent request ledger")
        self.record.update(
            elapsed_s=elapsed,
            active_seconds=self.elapsed,
            outcome=outcome,
            requests=requests,
            response_received=bool(responses),
            reason=reason,
            session_id=sid,
            files=files,
            workspace=fileset,
            native_sha256=digest(native) if native else None,
            adapter_sha256=digest(self.path / "adapter.json"),
            responses=responses,
            unreported_requests=unanswered,
        )
        save(self.path / "end.json", self.record)
        self.usage_ledger()
        if outcome == "interrupted" and native:
            print("Paused, review segment before resume", digest(self.path / "end.json"), flush=True)
        return self.record

    def usage_ledger(self):
        """Private evidence for per-run-v1. Only completed response IDs can be priced."""
        rid = self.root.name
        parts = []
        for rec in self.prior + [self.record]:
            requests = [q for q in rec["requests"] if q["id"]]
            parts.append(
                dict(
                    run_id=rid,
                    segment_id=rec["segment_id"],
                    start=rec["start"],
                    elapsed_s=rec["elapsed_s"],
                    requests=requests,
                    unreported_requests=rec["unreported_requests"] + rec["responses"] - len(requests),
                )
            )
        save(self.path / "usage-segments.json", parts)
