"""Invoke the existing independent evaluator once for an explicitly selected delivery."""

import fcntl
import json
import os

from . import wire
from .contract import require, write
from .release import metadata


def sealed(episode, expected):
    path = episode / "seal.json"
    require(wire.file_hash(path) == expected, "unexpected seal")
    seal = wire.load(path)
    require(set(seal["files"]) == {"solution.py", "report.md"}, "incomplete seal")
    for name, h in seal["files"].items():
        require(wire.file_hash(episode / "submission" / name) == h, "changed submission")
    return seal


def begin(folder, binding, key):
    """Only a recorded grading error permits another explicit scoring invocation."""
    n = 1
    while True:
        lock = folder / f"grading-{n}.json"
        if not lock.exists():
            wire.send(lock, "grading", dict(binding=binding, attempt=n), key)
            return n
        previous = wire.bound(lock, "grading", binding, key)
        failed = folder / f"error-{n}.json"
        require(failed.exists(), "grading started without a terminal receipt, review first")
        error = wire.bound(failed, "grading-error", binding, key)
        require(previous["attempt"] == error["attempt"] == n, "inconsistent grading history")
        n += 1


def evaluate(a):
    # No model credential or API broker is needed in this process.
    for k in list(os.environ):
        if k.startswith(("DEEPSEEK_", "GLM_", "KIMIK_", "GPT_API_", "CLAUDE_API_", "ANTHROPIC_", "OPENAI_")):
            os.environ.pop(k)
    from . import evaluation, sandbox

    run = a.run.absolute()
    d = run.parent
    out = a.out.absolute()
    lab = wire.load(run / "lab.json")
    require(not os.path.lexists(out) and not (run / "grade.json").exists(), "grade already present")
    if not a.exchange:
        # Original #86 CLI for unregistered serve sessions only. Keep a durable
        # completion receipt even if a different output path is supplied later.
        require(
            not any((a.key_file, a.run_id, a.authorize_seal))
            and "binding" not in lab
            and not any(
                (d / name).exists()
                for name in ("binding.json", "result.json", "session.json", "grade.json")
            ),
            "registered or historical run needs a bound grading request",
        )
        with (run / "grade.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return standalone(a, run, out, evaluation)
    require(a.run_id and a.key_file and a.authorize_seal, "specify registration and authorized seal")
    key = wire.key_bytes(a.key_file)
    folder, ticket = wire.registration(a.exchange, a.run_id, key, metadata())
    require(
        run.name == "episode" and out == d / "grade.json", "use the selected episode and its grade.json"
    )
    ref = next((r for r in ticket["attempts"] if r["run_id"] == d.name), None)
    require(ref is not None, "attempt not registered")
    binding = wire.binding(ticket, ref)
    exchange = wire.directory(folder / d.name)
    require(not os.path.lexists(exchange / "score.json"), "attempt already graded")
    start = wire.bound(exchange / "started.json", "started", binding, key)
    session = wire.bound(exchange / "session.json", "session", binding, key)
    require(
        session["decision"] == "SEALED"
        and (ticket["scope"] == "legacy" or session["exit_kind"] == "completed")
        and session["started_sha256"] == wire.fingerprint(start)
        and session["seal_sha256"] == a.authorize_seal
        and session["seal"] == sealed(run, a.authorize_seal)
        and session["lab_sha256"] == wire.file_hash(run / "lab.json"),
        "wrong or incomplete sealed delivery",
    )
    require(
        wire.file_hash(exchange / "trajectory.jsonl") == session["trace"]["sha256"], "trajectory changed"
    )
    if ticket["scope"] == "legacy":
        prior = wire.load(d / "result.json")
        require(
            prior["status"] == "PENDING_EVAL"
            and not prior["test"]
            and prior["run_id"] == d.name
            and wire.file_hash(d / "result.json") == ticket["legacy_sha256"],
            "legacy record changed",
        )
    else:
        require(
            lab.get("binding") == binding
            and wire.load(d / "binding.json") == binding
            and wire.load(d / "session.json") == session,
            "unbound episode",
        )
    require(
        lab["uid"] != a.uid
        and lab["model"] == ticket["target"] == session["seal"]["model"]
        and lab["manifest"] == ticket["development_manifest"]
        and a.sha256 == ticket["owner_manifest"]
        and wire.file_hash(a.manifest) == a.sha256,
        "wrong evaluator or manifest",
    )
    n = begin(exchange, binding, key)
    receipt = dict(
        binding=binding,
        session_sha256=wire.fingerprint(session),
        seal_sha256=a.authorize_seal,
        owner_manifest=a.sha256,
        attempt=n,
    )
    try:
        result = evaluation.grade(run, a.uid, a.data, a.manifest, a.sha256, a.assemblies, out)
    except sandbox.InvalidProgram:
        wire.send(exchange / "score.json", "score", dict(receipt, status="AGENT_FAIL"), key)
        return "AGENT_FAIL"
    except Exception:
        if not out.exists():
            wire.send(
                exchange / f"error-{n}.json", "grading-error", dict(binding=binding, attempt=n), key
            )
        raise
    require(
        wire.load(out) == result
        and result["seal_sha256"] == a.authorize_seal
        and result["owner_manifest"] == a.sha256
        and result["development_manifest"] == ticket["development_manifest"]
        and result["model"] == ticket["target"]
        and len(result["scores"]) == 3,
        "inconsistent grade",
    )
    # Keep all raw values, fitted outputs and stimuli on the owner host.
    wire.send(
        exchange / "score.json",
        "score",
        dict(
            receipt,
            status="PASS",
            grade_sha256=wire.file_hash(out),
            upstream=result["upstream"],
            benchmarks=[x["benchmark"] for x in result["scores"]],
            reproduction=result["reproduction"],
            mean_signed_gain=result["mean_signed_gain"],
        ),
        key,
    )
    print(json.dumps(result))
    return "PASS"


def standalone(a, run, out, evaluation):
    marker = run / "grading.json"
    if marker.exists():
        previous = wire.load(marker)
        require(
            previous.get("state") == "error"
            and previous["seal_sha256"] == wire.file_hash(run / "seal.json"),
            "already graded or ambiguous grading state",
        )
    state = dict(state="started", seal_sha256=wire.file_hash(run / "seal.json"))
    write(marker, state, replace=marker.exists())
    try:
        result = evaluation.grade(run, a.uid, a.data, a.manifest, a.sha256, a.assemblies, out)
    except Exception as exc:
        from .sandbox import InvalidProgram

        if not out.exists() and not isinstance(exc, InvalidProgram):
            write(marker, dict(state, state="error"), replace=True)
        raise
    write(marker, dict(state, state="done", grade_sha256=wire.file_hash(out)), replace=True)
    print(json.dumps(result))
    return "PASS"
