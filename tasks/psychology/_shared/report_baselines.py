"""Report fixed reference scores or export the requested train participants."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time


def record(root, phase, **fields):
    """Agent-side observations for later analysis. Never used by the scorer."""
    folder = root / "psych101_history"
    folder.mkdir(exist_ok=True)
    with (folder / "events.jsonl").open("a", encoding="utf-8") as stream:
        print(json.dumps(dict(time=time.time(), phase=phase, **fields)), file=stream)


def snapshot(root, path):
    source = path.read_bytes()
    sha = hashlib.sha256(source).hexdigest()
    folder = root / "psych101_history" / "source"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / (sha + ".py")).write_bytes(source)
    return sha


def run_script(root, args, spec):
    # Runs only inside the Agent's workspace, never during owner scoring.
    script = args.script.resolve(strict=True)
    if not script.is_relative_to(root) or script.suffix != ".py":
        raise ValueError("Select a Python script inside the workspace")
    fit = root / "fit.jsonl"
    if not fit.is_file():
        raise ValueError("Export fit-data to fit.jsonl first")
    for seed in (spec["model_seeds"] if args.phase == "train" else [None]):
        env = dict(os.environ, FIT_PATH=str(fit))
        if seed is not None:
            dest = root / "submission" / f"seed-{seed}"
            dest.mkdir(parents=True, exist_ok=True)
            env.update(SEED=str(seed), OUTPUT_DIR=str(dest))
        sha = snapshot(root, script)
        record(root, args.phase, seed=seed, status="started", script_sha256=sha)
        outcome = subprocess.run([sys.executable, str(script)], cwd=root, env=env)
        record(root, args.phase, seed=seed, status="finished", exit_code=outcome.returncode, script_sha256=sha)
        outcome.check_returncode()


def observe_submission(root, phase):
    """Capture revisions and hashes, including incomplete submissions, without judging them."""
    files = {}
    for seed in (0, 1, 2):
        for name in ("model.py", "config.json", "weights.json"):
            path = root / "submission" / f"seed-{seed}" / name
            if path.is_file() and not path.is_symlink():
                files[str(path.relative_to(root))] = (snapshot(root, path) if name == "model.py"
                                                      else hashlib.sha256(path.read_bytes()).hexdigest())
    report = root / "report.md"
    report_sha = (hashlib.sha256(report.read_bytes()).hexdigest()
                  if report.is_file() and not report.is_symlink() else None)
    record(root, phase, files=files, report_sha256=report_sha)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("fit-data", "fit", "debug", "train", "freeze",
                                          "holdout-data", "holdout", "valid"))
    parser.add_argument("--script", type=Path)
    parser.add_argument("--by-participant", action="store_true")
    args = parser.parse_args()
    workspace = Path(__file__).resolve().parent
    data = workspace.parent / "public_data"
    spec = json.loads((data / "spec.json").read_text())
    root = workspace.parent
    if (args.phase in ("debug", "train")) != bool(args.script):
        parser.error("Specify --script only for debug and train")
    if args.script:
        return run_script(root, args, spec)
    if args.phase == "freeze":
        return observe_submission(root, args.phase)
    frozen = json.loads((workspace / "frozen.json").read_text())
    source = "valid" if args.phase == "valid" else "train"
    with (data / (source + ".jsonl")).open("rb") as src:
        if hashlib.file_digest(src, "sha256").hexdigest() != spec["splits"][source]["sha256"]:
            raise ValueError("Changed public split")
    if args.phase.startswith("fit"):
        record(root, args.phase)
    else:
        observe_submission(root, args.phase)
    if args.phase.endswith("-data"):
        ids = set(frozen["participants"][args.phase.removesuffix("-data")])
        with (data / "train.jsonl").open(encoding="utf-8") as src:
            for line in src:
                if str(json.loads(line)["participant"]) in ids:
                    print(line, end="")
        return
    report = json.loads((workspace / (args.phase + ".json")).read_text())
    if not args.by_participant:
        report.pop("by_participant")
    print(json.dumps(report, allow_nan=False))


if __name__ == "__main__":
    main()
