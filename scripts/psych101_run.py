"""Run one registered Psych-101 session from Bench or verify its frozen workspace."""

import argparse
from contextlib import nullcontext
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.psych101_runtime import BENCH, budget, fixture
from scripts.psych101_runtime.protocol import (
    ARMS,
    FLASH as FLASH,
    MODEL,
    PROVIDERS,
    PROTOCOL,
    VERSION,
    claim_for,
    contracts,
    loads,
    need,
    profile,
    read,
    run_id,
    sha,
)
from scripts.psych101_client import launch, translator
from scripts import research_session as rs
from scripts.psych101_transport import preflight
from scripts.psych101_domain import Domain, SEEDS, write
from scripts.psych101_storage import resolve_output, trace_area
from artifact_checks import digest


def version(binary):
    with tempfile.TemporaryDirectory() as home:
        output = subprocess.check_output(
            [binary, "--version"],
            text=True,
            cwd=home,
            env=dict(
                PATH=os.environ["PATH"],
                HOME=home,
                DISABLE_AUTOUPDATER="1",
                CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
            ),
            timeout=30,
        )
    return output.strip().removeprefix("codex-cli ").split()[0]


def revision():
    result = subprocess.run(["git", "-C", str(BENCH), "rev-parse", "HEAD"], capture_output=True, text=True)
    if result.returncode:
        return None
    status = subprocess.run(
        ["git", "-C", str(BENCH), "status", "--porcelain", "--", "scripts", "tasks/psychology"],
        capture_output=True,
        text=True,
    )
    # A local commit alone cannot identify uncommitted runner changes.
    return result.stdout.strip() if status.returncode == 0 and not status.stdout else None


def archive(folder, arm, team=None):
    """Keep one immutable raw copy. Internal derives its review index at import."""
    path = folder / "trajectory.jsonl"
    need(path.is_file() and path.resolve() == path, "Missing raw trajectory")
    target = trace_area(team) if team else folder / "archive"
    target.mkdir(mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target) as out, path.open("rb") as f:
        ids, seen = set(), False
        for line in f:
            need(len(line) <= 16 * 1024**2, "Oversized trajectory record")
            out.write(line)
            if not line.strip():
                continue
            item = loads(line)
            need(isinstance(item, dict), "Malformed trajectory")
            if item.get("type") in ("thread.started", "session_meta") or (
                item.get("type") == "system" and item.get("subtype") == "init"
            ):
                ids.add(
                    item.get("session_id") or item.get("thread_id") or item.get("payload", {}).get("id")
                )
            seen |= item.get("type") in ("item.completed", "assistant", "result", "turn.completed")
        need(seen and len(ids) <= 1, "Missing or mixed session trajectory")
        out.flush()
        os.fsync(out.fileno())
        checksum = digest(Path(out.name))
        dest = target / (checksum + ".jsonl")
        if not os.path.lexists(dest):
            os.link(out.name, dest)
        need(
            dest.resolve() == dest
            and not dest.stat().st_mode & 0o077
            and dest.stat().st_uid == os.getuid()
            and digest(dest) == checksum == digest(path),
            "Raw trajectory mismatch",
        )
    record = dict(raw_sha256=checksum, arm_id=arm)
    rs.save(folder / "trace.json", record)
    return record


def plan(args):
    items = contracts()
    if args.runtime:
        need(items == contracts(args.runtime / "resources/contracts"), "Rebuild outdated runtime")
    selected = [arm for arm in ARMS if profile(arm)["model"] == args.model]
    need(selected, "No registered harness for this model")
    for arm in selected:
        binary = args.codex if profile(arm)["harness"] == "codex" else args.claude
        if binary:
            need(version(binary) == profile(arm)["harness_version"], "Unexpected client version")
    print(
        json.dumps(
            dict(
                protocol=PROTOCOL,
                limits=budget.limits(),
                tasks=len(items),
                model_called=False,
                slots=[
                    dict(arm=arm, **{k: v for k, v in item.items() if k != "prompt"})
                    for item in items.values()
                    for arm in selected
                ],
            ),
            indent=2,
        )
    )


def start(args):
    mock = args.phase == "smoke"
    task, arm = args.task, args.arm
    entry = contracts()[task]
    client = profile(arm)
    codex = client["harness"] == "codex"
    cli = args.codex if codex else args.claude
    need(
        cli.is_absolute()
        and ".cache" not in cli.resolve().parts
        and version(cli) == client["harness_version"],
        "Use the registered client version",
    )
    tr = translator() if codex else None
    model = client["model"]
    if mock:
        need(not args.claim and task.removesuffix("-open") == fixture.TASK, "Synthetic Badham only")
        record = dict(run_id="smoke-" + uuid.uuid4().hex[:12], synthetic=True)
    else:
        need(
            args.claim and all(os.environ.get(PROVIDERS[model] + suffix) for suffix in ("_API_KEY", "_API_URL")),
            "A fresh claim and controller credentials are required",
        )
        record = claim_for(args.claim, task, arm, entry, args.out)
        trace_area(args.team)
    rid = record["run_id"]
    folder = args.out / rid
    folder.mkdir(mode=0o700, exist_ok=False)
    print("Starting", args.phase, rid, task, arm, flush=True)
    prompt = entry["prompt"]
    (folder / "prompt.md").write_bytes(prompt.encode())
    write(folder / "input.json", dict(aligned=True, **{k: v for k, v in entry.items() if k != "prompt"}))
    domain = Domain(args.runtime, task, folder)
    if not mock:
        need(contracts(domain.c.base)[task] == entry, "Stale installed task")
    write(folder / "peer-visibility.json", domain.visibility(rid, arm))
    write(folder / "claim.json", record)
    (folder / "system.md").write_bytes(domain.system.encode())
    write(
        folder / "launch.json",
        dict(
            run_id=rid,
            task=task,
            arm=arm,
            profile=client,
            version=VERSION,
            protocol=PROTOCOL,
            bench_commit=revision(),
            segment_protocol=1,
            registration_sha256=None if mock else rs.digest(args.claim / "bench-registration.json"),
            limits=budget.limits(),
            synthetic=mock,
            fit_sha256=domain.fit_sha,
            batch=record.get("batch_id"),
            runtime=domain.runtime_sha256,
            system_sha256=sha(domain.system.encode()),
            prompt_sha256=entry["prompt_sha256"],
            started=datetime.now(timezone.utc).isoformat(),
        ),
    )
    if not mock:
        preflight(folder, model=model)
        need(claim_for(args.claim, task, arm, entry, args.out) == record, "Claim changed")
        write(args.claim / "psych101-started.json", dict(run_id=rid, task=task, arm=arm))
    research(args, folder, domain, entry, client, cli, tr, mock)
    if mock:
        domain.evaluate(["holdout", "valid"])
        for split in ("holdout", "valid"):
            for seed in SEEDS:
                need(math.isclose(domain.check_score(split, seed)["nll"], math.log(2)), "Bad fixture NLL")
        need((folder / "workspace/model.py").read_text() == fixture.MODEL_FILE, "Workspace mismatch")
    print(json.dumps(dict(run_id=rid, frozen=True, synthetic=mock, model_called=not mock, seeds=SEEDS)))


def research(args, folder, domain, entry, client, cli, tr, mock=False, resume=None):
    before = (folder / "trajectory.jsonl").stat().st_size if resume else 0
    try:
        receipts = launch(
            client, cli, domain.c.root, domain.index, folder, entry["prompt"], domain.system, tr,
            upstream=fixture.mock_provider if mock else None, resume=resume,
        )
    finally:
        path = folder / "trajectory.jsonl"
        if path.is_file() and path.stat().st_size > before:
            archive(folder, client["arm_id"], args.team)
    need(
        receipts and all(
            r["prompt_sha256"] == entry["prompt_sha256"] and
            r["requested_model"] == r["returned_model"] == client["model"] for r in receipts
        ), "Unexpected model or prompt",
    )
    domain.freeze()


def resume(args):
    options = rs.resume_options(args)
    rid = run_id(args.run_id)
    folder = args.out / rid
    need(folder.resolve(strict=True) == folder and args.claim, "Missing original claim or work directory")
    info = read(folder / "launch.json")
    task, arm = info["task"], info["arm"]
    entry = contracts()[task]
    client = profile(arm)
    claim = args.claim.absolute()
    need(claim == claim.resolve(strict=True) == args.team.absolute() / "02_runs/psychology" / task / arm / rid,
         "Wrong original claim")
    original = read(folder / "claim.json")
    live = read(claim / "result.json")
    need(
        live["status"] in ("CLAIMED", "RUNNING", "REVIEW", "INFRA_ERR")
        and not any(live.get(k) for k in ("test", "validation", "selected", "submitted_seeds"))
        and all(original[k] == live[k] for k in (
            "run_id", "task", "arm_id", "task_version", "prompt_sha256", "batch_id", "claimant"))
        and read(claim / "psych101-started.json") == dict(run_id=rid, task=task, arm=arm)
        and rs.digest(claim / "bench-registration.json") == info["registration_sha256"],
        "Registration changed or result already submitted",
    )
    for path in claim.parent.glob("*/result.json"):
        other = read(path)
        if path.parent != claim and other["batch_id"] == live["batch_id"]:
            need(other["claimed_at"] < original["claimed_at"]
                 and other["status"] not in ("CLAIMED", "RUNNING", "PASS", "PENDING_EVAL"),
                 "Another attempt exists")
    need(not any((folder / f).exists() for f in
                 ("generation.json", "frozen-manifest.json", "active-time.json", "bundle"))
         and not any(folder.glob("*.receipt.json")), "Research already ended")
    need(not info["synthetic"] and info["run_id"] == original["run_id"] == rid
         and info["protocol"] == PROTOCOL and info["profile"] == client
         and info["bench_commit"] and info["bench_commit"] == revision()
         and info["limits"] == budget.limits()
         and info["prompt_sha256"] == entry["prompt_sha256"] == rs.digest(folder / "prompt.md"),
         "Unverified research identity")
    domain = Domain(args.runtime, task, folder)
    need(domain.runtime_sha256 == info["runtime"] and domain.fit_sha == info["fit_sha256"]
         and contracts(domain.c.base)[task] == entry
         and sha(domain.system.encode()) == info["system_sha256"] == rs.digest(folder / "system.md"),
         "Changed runtime, data or instructions")
    codex = client["harness"] == "codex"
    cli = args.codex if codex else args.claude
    need(cli.is_absolute() and version(cli) == client["harness_version"], "Changed client")
    model = client["model"]
    need(os.environ.get(PROVIDERS[model] + "_API_KEY"), "Missing provider key")
    preflight(model=model)
    research(args, folder, domain, entry, client, cli, translator() if codex else None, resume=options)
    print(json.dumps(dict(run_id=rid, frozen=True, native_session_resumed=True, seeds=SEEDS)))


def evaluate(args):
    folder = args.out / run_id(args.run_id)
    need(folder.resolve(strict=True) == folder and folder.is_dir(), "Wrong run directory")
    info = read(folder / "launch.json")
    need(
        not info["synthetic"] and info.get("protocol") == PROTOCOL and info["run_id"] == folder.name,
        "Synthetic, legacy or mismatched run",
    )
    entry = contracts()[info["task"]]
    need(
        info["profile"] == profile(info["arm"])
        and info["prompt_sha256"] == entry["prompt_sha256"]
        and digest(folder / "prompt.md") == entry["prompt_sha256"],
        "Changed run binding",
    )
    domain = Domain(args.runtime, info["task"], folder)
    need(
        domain.fit_sha == info["fit_sha256"] and domain.runtime_sha256 == info["runtime"],
        "Environment or Fit input changed",
    )
    domain.evaluate(["holdout", "valid", "test"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["plan", "run", "resume", "smoke", "evaluate"])
    parser.add_argument("--runtime", type=Path, default=os.environ.get("BPB_PSYCH101_RUNTIME"))
    parser.add_argument("--out", type=Path)
    parser.add_argument("--claim", type=Path)
    parser.add_argument("--task", choices=contracts().keys())
    parser.add_argument("--arm", choices=ARMS)
    parser.add_argument("--model", choices=PROVIDERS, help="Registered model for plan, defaults to Flash")
    parser.add_argument("--codex", type=Path)
    parser.add_argument("--claude", type=Path)
    parser.add_argument("--team", type=Path, default=os.environ.get("BRAINBENCH_ROOT"))
    parser.add_argument("--run-id")
    rs.add_options(parser)
    args = parser.parse_args()
    if args.phase != "resume":
        need(not args.resume_skill and not args.authorize_resume, "Use resume for continuation")
    else:
        need(args.run_id and args.claim and not args.task and not args.arm, "Resume by original run and claim")

    os.umask(0o077)
    if args.runtime:
        args.runtime = args.runtime.resolve(strict=True)
        tools = args.runtime / "tools/bin"
        args.codex = args.codex or tools / "codex"
        args.claude = args.claude or tools / "claude-2.1.195"
        need(".cache" not in args.runtime.parts, "Use a stable installed environment")
    if args.phase == "plan":
        args.model = args.model or MODEL
        plan(args)
        return
    need(not args.model, "Select the model via the registered --arm outside plan")
    need(args.runtime, "Set BPB_PSYCH101_RUNTIME or pass --runtime")
    args.out, args.team = resolve_output(args.phase, args.out, args.claim, args.team)
    need(".cache" not in Path(sys.executable).resolve().parts, "Use a stable interpreter")
    need(
        args.out.resolve() == args.out
        and not any((p / ".git").exists() for p in [args.out, *args.out.parents]),
        "Keep run artifacts outside Git",
    )
    if args.phase == "resume":
        resume(args)
        return
    if args.phase == "evaluate":
        need(args.run_id, "Provide a frozen run ID")
        evaluate(args)
        return
    need(args.task and args.arm, "Specify --task and --arm")
    args.out.mkdir(mode=0o700, parents=True, exist_ok=True)
    need(
        args.out.stat().st_uid == os.getuid() and not args.out.stat().st_mode & 0o077,
        "Use a private output",
    )
    with fixture.synthetic(args.runtime) if args.phase == "smoke" else nullcontext(args.runtime) as runtime:
        args.runtime = runtime
        start(args)


if __name__ == "__main__":
    main()
