"""Replay a frozen panel model against local Brain-Score plugins and record per-leaf observations."""
import argparse
import fcntl
import hashlib
import json
import math
import os
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def digest(path, algorithm="sha256"):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, algorithm).hexdigest()


def write(path, content):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        json.dump(content, f, indent=2, allow_nan=False)
        f.write("\n")
    os.replace(f.name, path)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("owner", type=Path)
    p.add_argument("model")
    p.add_argument("benchmarks", nargs="*")
    p.add_argument("--retry", action="store_true")
    p.add_argument("--cpu-control", action="store_true", help="repeat the same registered vision protocol on CPU in a separate receipt")
    args = p.parse_args()
    panel = json.loads((ROOT / "panel-v1.json").read_text())
    domain, config = next((d,c) for d,c in panel["modalities"].items() if any(m["model"] == args.model for m in c["models"]))
    model = next(m for m in config["models"] if m["model"] == args.model)
    benchmarks = {b["id"]: b["version"] for b in config["benchmarks"]}
    if set(args.benchmarks) - set(benchmarks):
        p.error("unknown benchmark")
    lock = json.loads((ROOT / "model-lock-v1.json").read_text())["models"][args.model]
    weights = args.owner / ".cache/panel-v1-weights" / args.model
    if "repo" in lock:
        filename, expected = next((k,v) for k,v in lock["files_sha256"].items() if k.endswith(".safetensors"))
        alg = "sha256"
    else:
        filename = lock["url"].split("/")[-1]
        alg = "sha256" if "sha256" in lock else "sha1"
        expected = lock[alg]
    if digest(weights / filename, alg) != expected:
        raise ValueError(f"wrong checkpoint for {args.model}")
    revision = panel["upstream"][domain]
    upstream = args.owner / ".cache/upstream" / f"{domain}-{revision}"
    if not upstream.is_dir():
        raise FileNotFoundError(upstream)
    sys.path[:0] = [str(upstream), str(args.owner / "fp32")]
    os.environ.update(BS_INSTALL_DEPENDENCIES="no", RESULTCACHING_DISABLE="1", HF_HUB_OFFLINE="1")
    if args.cpu_control:
        if domain != "vision":
            p.error("--cpu-control applies to vision")
        os.environ["CUDA_VISIBLE_DEVICES"] = ""
        import torch
        torch.set_num_threads(6)
    else:
        from common import precision
        precision()
    if domain == "language":
        from panel_language import evaluate
    else:
        from panel_vision import evaluate
    out = args.owner / "artifacts/panel-replay-v1" / args.model
    failed = []
    for name in args.benchmarks or benchmarks:
        folder = out / name
        if args.cpu_control:
            folder = folder / "cpu-control"
        folder.mkdir(exist_ok=True, parents=True)
        baseline = folder / "baseline.json"
        with (folder / ".lock").open("a") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX)
            if baseline.exists() and not args.retry:
                continue
            print(f"starting {args.model} {name}", flush=True)
            try:
                result = evaluate(args.owner, args.model, name, weights, folder)
                if result["version"] != benchmarks[name] or not math.isfinite(result["score"]) or not result["observations"]:
                    raise ValueError("invalid benchmark result")
                row = dict(result, model=args.model, benchmark=name, submission_id=model["submission_id"],
                           upstream=revision, checkpoint={alg:expected}, panel_sha256=digest(ROOT/"panel-v1.json"),
                           device="cpu" if args.cpu_control else "cuda")
                write(baseline, row)
                (folder / "error.txt").unlink(missing_ok=True)
                print(f"measured {args.model} {name} {result['score']:.9f}", flush=True)
            except Exception:
                (folder / "error.txt").write_text(traceback.format_exc())
                failed.append(name)
                print(f"failed {args.model} {name}: {traceback.format_exc().splitlines()[-1]}", flush=True)
    if failed:
        raise SystemExit("Failed: " + ", ".join(failed))


if __name__ == "__main__":
    main()
