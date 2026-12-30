"""Alignment file contract v1. Stdlib only, vendored at both ends of the exchange."""

import hashlib
import hmac
import json
import os
import re
import stat
import tempfile
import uuid
from pathlib import Path

VERSION = "brain-score-alignment/1"
RUN = re.compile(r"run-[a-f0-9]{12}")
SHA = re.compile(r"[a-f0-9]{64}")


def check(value, reason):
    if not value:
        raise ValueError(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False, ensure_ascii=False
    ).encode()


def fingerprint(value):
    return sha(canonical(value))


def plain(path):
    check(
        path.absolute() == path.resolve(strict=True) and stat.S_ISREG(path.lstat().st_mode),
        "expected a regular file without symlinks",
    )
    return path


def file_hash(path):
    with plain(path).open("rb") as stream:
        h = hashlib.sha256()
        for part in iter(lambda: stream.read(1 << 20), b""):
            h.update(part)
    return h.hexdigest()


def key_bytes(path):
    st = plain(path).stat()
    check(
        st.st_size == 32 and not st.st_mode & 0o077 and st.st_uid == os.geteuid(),
        "use a private 32-byte exchange key",
    )
    return path.read_bytes()


def directory(path):
    path = path.absolute()
    check(
        path == path.resolve(strict=True)
        and path.is_dir()
        and not path.stat().st_mode & 0o077
        and path.stat().st_uid == os.geteuid(),
        "expected a private operator directory",
    )
    return path


def load(path):
    def unique(items):
        fields = dict(items)
        check(len(fields) == len(items), "duplicate JSON field")
        return fields

    check(plain(path).stat().st_size <= 2_000_000, "oversized record")
    obj = json.loads(path.read_bytes(), object_pairs_hook=unique)
    canonical(obj)
    return obj


def put(path, value, *, replace=False, mode=0o600):
    """No-clobber by default, including when two launchers race."""
    check(path.parent.absolute() == path.parent.resolve(strict=True), "unexpected directory link")
    data = canonical(value) + b"\n"
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fchmod(tmp.fileno(), mode)
        os.fsync(tmp.fileno())
    try:
        if replace:
            os.replace(tmp.name, path)
        else:
            os.link(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def mac(key, envelope):
    return hmac.digest(key, canonical(envelope), "sha256").hex()


def send(path, kind, body, key):
    envelope = dict(schema=VERSION, kind=kind, body=body)
    put(path, dict(envelope, mac=mac(key, envelope)))


def receive(path, kind, key):
    obj = load(path)
    check(isinstance(obj, dict) and set(obj) == {"schema", "kind", "body", "mac"}, "invalid envelope")
    tag = obj.pop("mac")
    check(
        obj["schema"] == VERSION
        and obj["kind"] == kind
        and isinstance(tag, str)
        and hmac.compare_digest(tag, mac(key, obj)),
        "unauthenticated or incompatible " + kind,
    )
    return obj["body"]


def schedule(root, parent, retries):
    check(type(retries) is int and retries >= 0, "invalid retry count")
    result = []
    for i in range(retries + 1):
        rid = root if i == 0 else "run-" + uuid.uuid4().hex[:12]
        result.append(dict(run_id=rid, parent_episode_id=parent))
        parent = rid
    return result


def verify(ticket, release, root):
    check(
        ticket["release_sha256"] == fingerprint(release) and release["schema"] == VERSION,
        "wrong runner release",
    )
    check(ticket["scope"] in ("registered", "standalone", "legacy"), "unknown registration type")
    spec = release["tasks"][ticket["target"]]
    check(
        ticket["task"] in (spec["task"], spec["legacy_task"]) and ticket["domain"] == "alignment",
        "wrong target",
    )
    check(ticket["profile"] == release["profiles"][ticket["arm_id"]], "wrong client configuration")
    for field in ("development_manifest", "owner_manifest", "card_sha256", "prompt_sha256"):
        check(SHA.fullmatch(ticket[field]), "invalid digest " + field)
    check(ticket["development_manifest"] != ticket["owner_manifest"], "mixed data roles")
    check(
        all(
            isinstance(ticket[f], str) and ticket[f].strip()
            for f in ("claimant", "batch_id", "task_version", "scorer_version")
        ),
        "missing identity",
    )
    text = ticket["prompt"]
    check(sha(text.encode()) == ticket["prompt_sha256"], "prompt changed")
    if ticket["task"] == spec["task"]:
        check(ticket["prompt_sha256"] == spec["prompt_sha256"], "unexpected task text")
    else:
        check(
            ticket["scope"] == "legacy"
            and sha(text.partition("\n")[2].encode()) == spec["legacy_body_sha256"],
            "unexpected historical prompt or budget",
        )
    attempts = ticket["attempts"]
    check(attempts and attempts[0]["run_id"] == root, "wrong registration ID")
    parent = attempts[0]["parent_episode_id"]
    check(parent is None or RUN.fullmatch(parent), "bad parent")
    seen = {parent}
    for ref in attempts:
        check(set(ref) == {"run_id", "parent_episode_id"}, "malformed attempt")
        rid = ref["run_id"]
        check(
            RUN.fullmatch(rid) and rid not in seen and ref["parent_episode_id"] == parent,
            "invalid attempt chain",
        )
        seen.add(rid)
        parent = rid


def registration(exchange, root, key, release):
    check(RUN.fullmatch(root), "invalid run ID")
    folder = directory(directory(exchange) / root)
    ticket = receive(folder / "registration.json", "registration", key)
    verify(ticket, release, root)
    return folder, ticket


def binding(ticket, ref):
    return dict(registration_sha256=fingerprint(ticket), **ref)


def bound(path, kind, ref, key):
    record = receive(path, kind, key)
    check(record["binding"] == ref, "receipt belongs to another attempt")
    return record
