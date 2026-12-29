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
    write(folder / "trace.json", record)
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
    try:
        receipts = launch(
            client,
            cli,
            domain.c.root,
            domain.index,
            folder,
            prompt,
            domain.system,
            tr,
            upstream=fixture.mock_provider if mock else None,
        )
    finally:
        if (folder / "trajectory.jsonl").is_file():
            archive(folder, arm, args.team)
    need(
        receipts
        and all(
            r["prompt_sha256"] == entry["prompt_sha256"] and r["requested_model"] == r["returned_model"] == model for r in receipts
        ),
        "Unexpected model or prompt",
    )
    domain.freeze()
    if mock:
        domain.evaluate(["holdout", "valid"])
        for split in ("holdout", "valid"):
            for seed in SEEDS:
                need(math.isclose(domain.check_score(split, seed)["nll"], math.log(2)), "Bad fixture NLL")
        need((folder / "workspace/model.py").read_text() == fixture.MODEL_FILE, "Workspace mismatch")
    print(json.dumps(dict(run_id=rid, frozen=True, synthetic=mock, model_called=not mock, seeds=SEEDS)))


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
    parser.add_argument("phase", choices=["plan", "run", "smoke", "evaluate"])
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
    args = parser.parse_args()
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
