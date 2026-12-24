"""Run the twelve Psych-101 tasks through the normal Bench CLI and compare frozen pairs."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
from statistics import mean
import subprocess
import tempfile

from artifact_checks import digest, strict_json
from prepare_public import panel_sources
from score_isolated import FILES, stage_required

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
CLI = REPO / "dist/cli.js"


def plan():
    """Counterbalance which condition starts first across the six experiments."""
    sources = panel_sources()
    for index, source in enumerate(dict.fromkeys(sources.values())):
        pair = [task for task in sources if sources[task] == source]
        for task in pair[::1 if index % 2 == 0 else -1]:
            yield {"source": source, "task": task, "condition": "cognitive" if source == task else "open"}


def save(path, obj):
    with path.open("x", encoding="utf-8") as handle:
        json.dump(obj, handle, indent=2, allow_nan=False)
        handle.write("\n")


def event(out, task, phase, **fields):
    record = dict(at=datetime.now(timezone.utc).isoformat(), task=task, phase=phase, **fields)
    with (out / "history" / (task + ".jsonl")).open("a", encoding="utf-8") as handle:
        print(json.dumps(record), file=handle)


def bench(*args):
    subprocess.run(["node", str(CLI), *map(str, args)], cwd=REPO, check=True)


def fingerprint(bundle, task):
    """Validate the same files as the scorer without importing Agent code."""
    meta = strict_json(bundle / "meta.json")
    if meta["taskId"] != task or not strict_json(bundle / "signals.json")["completed"]:
        raise ValueError(f"Incomplete or mismatched submission for {task}")
    spec = strict_json(ROOT / task / "contract.json")
    with tempfile.TemporaryDirectory() as tmp:
        stage_required(bundle, Path(tmp), spec)
    artifacts = bundle / "artifacts"
    paths = [artifacts / "report.md"]
    paths.extend(artifacts / "submission" / f"seed-{seed}" / name
                 for seed in spec["model_seeds"] for name in FILES)
    return {"meta": meta, "files": {str(p.relative_to(artifacts)): digest(p) for p in paths}}


def verify(out):
    frozen = strict_json(out / "frozen.json")
    if set(frozen) != set(panel_sources()):
        raise ValueError("Incomplete panel freeze")
    if len({record["meta"]["agent"] for record in frozen.values()}) != 1:
        raise ValueError("Cannot pool submissions from different Agents")
    for task, record in frozen.items():
        if fingerprint(out / "bundles" / task, task) != record:
            raise ValueError(f"Frozen submission changed for {task}")
    return frozen


def run_task(args, item):
    task = item["task"]
    out = args.out
    bundle = out / "bundles" / task
    workspace = out / "workspaces" / task
    if args.phase == "run":
        opts = ["--adapter", "manual"] if args.manual else [
            "--adapter", "command", "--isolation", "docker", "--network", "none",
            "--command", args.command, "--image", args.image, "--cpus", "1", "--memory", "6g"]
        bench("run", task, "--agent", args.agent, "--run-id", task, "--out", bundle.parent,
              "--workspace", workspace, *opts)
    elif args.phase == "collect":
        state = strict_json(bundle / "run-state.json")
        if state["workspaceDir"] != str(workspace) or state["taskId"] != task:
            raise ValueError("Manual workspace identity mismatch")
        bench("run", task, "--adapter", "manual", "--resume", bundle)
    elif args.phase == "score":
        opts = ["--isolation", "linux-seccomp"] if args.linux_seccomp else [
            "--isolation", "docker", "--inference-image", args.inference_image]
        if args.evaluators:
            opts.extend(["--private", "--evaluator-root", args.evaluators / task / "evaluator"])
        bench("score", bundle, *opts)


def summarize(out, private):
    frozen = verify(out)
    scores = {}
    filename = "scores.private.json" if private else "scores.json"
    for task in panel_sources():
        score = strict_json(out / "bundles" / task / filename)
        if (score["state"] != "scored" or score["taskId"] != task
                or score["version"] != frozen[task]["meta"]["agent"]
                or (score.get("evaluationScope") == "independent-evaluator-test") != private):
            raise ValueError(f"Invalid score identity or scope for {task}")
        result, = score["results"]
        metrics = result["value"]
        if metrics.get("nll_infinite") or not math.isfinite(metrics["mean_response_nll"]):
            raise ValueError(f"Infinite NLL for {task}. Retain the raw score and omit the panel average.")
        scores[task] = metrics
    rows = []
    for source in dict.fromkeys(panel_sources().values()):
        a, b = scores[source], scores[source + "-open"]
        for key in ("participants", "responses", "cognitive_responses", "chance_nll", "base_rate_nll", "cognitive_nll"):
            if a[key] != b[key]:
                raise ValueError(f"Unmatched {key} for {source}")
        rows.append({"experiment": source, "responses": a["responses"],
                     "cognitive": a["mean_response_nll"], "open": b["mean_response_nll"],
                     "cognitive_minus_open": a["mean_response_nll"] - b["mean_response_nll"]})
    keys = ("cognitive", "open", "cognitive_minus_open")
    return {"split": "test" if private else "valid", "pairs": rows,
            "macro": {k: mean(row[k] for row in rows) for k in keys},
            "weighted": {k: math.fsum(r[k] * r["responses"] for r in rows) / sum(r["responses"] for r in rows)
                         for k in keys}, "metrics": scores}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("plan", "run", "collect", "score", "summary"))
    parser.add_argument("--out", type=Path, help="Fresh directory for run, same directory for later steps")
    parser.add_argument("--agent")
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--manual", action="store_true")
    parser.add_argument("--image", help="Docker Agent image")
    parser.add_argument("--command", help="Command inside the isolated Agent image")
    parser.add_argument("--inference-image")
    parser.add_argument("--evaluators", type=Path, help="Owner directory containing <task-id>/evaluator for Test")
    parser.add_argument("--linux-seccomp", action="store_true", help="Owner Test only, standard library models")
    parser.add_argument("--private", action="store_true", help="Summarize owner Test results")
    args = parser.parse_args()
    items = list(plan())
    if args.phase == "plan":
        print(json.dumps(items, indent=2))
        return
    if args.out is None or not 1 <= args.jobs <= len(items):
        parser.error("Specify --out and a job count between 1 and 12")
    if (args.evaluators or args.linux_seccomp or args.inference_image) and args.phase != "score":
        parser.error("--evaluators, --linux-seccomp and --inference-image apply only to score")
    if args.private and args.phase != "summary":
        parser.error("Use --evaluators <owner-dir> for Test scoring. --private applies only to summary.")
    args.out = out = args.out.resolve()
    os.umask(0o077)
    if args.phase == "summary":
        print(json.dumps(summarize(out, args.private), indent=2, allow_nan=False))
        return
    if args.phase == "run":
        if not args.agent or (not args.manual and not (args.image and args.command)):
            parser.error("Specify --agent and either --manual or both --image and --command")
        out.mkdir(parents=True, exist_ok=False)
        (out / "history").mkdir()
        save(out / "plan.json", dict(tasks=items, agent=args.agent, manual=args.manual, image=args.image))
    elif args.phase == "collect":
        if (out / "frozen.json").exists() or not strict_json(out / "plan.json")["manual"]:
            parser.error("collect requires an unfrozen manual panel")
    else:
        if args.linux_seccomp and not args.evaluators:
            parser.error("--linux-seccomp requires --evaluators")
        if not args.linux_seccomp and not args.inference_image:
            parser.error("Specify an immutable --inference-image for Docker scoring")
        if args.evaluators:
            args.evaluators = args.evaluators.resolve()
        verify(out)

    def execute(item):
        task = item["task"]
        scope = {"split": "test" if args.evaluators else "valid"} if args.phase == "score" else {}
        event(out, task, args.phase, status="started", **scope)
        try:
            run_task(args, item)
        except Exception as exc:
            event(out, task, args.phase, status="failed", error=type(exc).__name__, **scope)
            raise
        event(out, task, args.phase, status="finished", **scope)

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        list(pool.map(execute, items))
    if args.phase == "score":
        verify(out)
    elif args.phase == "collect" or not args.manual:
        save(out / "frozen.json", {t: fingerprint(out / "bundles" / t, t) for t in panel_sources()})


if __name__ == "__main__":
    main()
