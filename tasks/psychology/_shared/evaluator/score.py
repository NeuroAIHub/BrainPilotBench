"""Owner-only Psych-101 Test adapter for the Bench frozen-submission protocol."""
import argparse
import csv
import json
import os
from pathlib import Path
import shutil
import sys
import sysconfig

SHARED = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(SHARED.parents[1] / "_shared" / "evaluator"), str(SHARED)]
from score import START, END, task_version, verify_freeze
from prepare_public import cached_published_splits
from score_isolated import IMMUTABLE_IMAGE, Worker, score_split


class LinuxWorker(Worker):
    """A fresh unprivileged, offline Python process inside a read-only chroot."""

    def __init__(self, stage, seed, image):
        jail = stage.parent
        if seed == 0:
            if sys.platform != "linux" or os.geteuid() != 0:
                raise RuntimeError("linux-seccomp unavailable")
            stdlib = jail / "stdlib"
            shutil.copytree(sysconfig.get_path("stdlib"), stdlib, symlinks=True,
                            ignore=shutil.ignore_patterns("site-packages", "dist-packages", "__pycache__",
                                                          "test", "tests", "idlelib", "ensurepip", "config-*"))
            for path in stdlib.rglob("*"):
                if path.is_symlink() or not (path.is_file() or path.is_dir()):
                    raise ValueError("unexpected standard library entry")
                path.chmod(0o555 if path.is_dir() else 0o444)
            stdlib.chmod(0o555)
            jail.chmod(0o555)
        self.name = None
        self.start([sys.executable, "-I", "-S", "-B", str(Path(__file__).with_name("linux_worker.py")),
                    str(jail), str(seed)], cwd="/", env={"LANG": "C.UTF-8"}, close_fds=True)


def evaluate(task, artifacts, data, frozen):
    with (SHARED.parent / "six-domain-selection.csv").open() as stream:
        panel = {row["task_id"] for row in csv.DictReader(stream)}
    if (len(panel) != 6 or task.parent != SHARED.parent or task.name not in panel or task.is_symlink()
            or task_version(task) != "0.6-byte-next-v1" or artifacts.name != "artifacts"):
        raise ValueError("unsupported Test task")
    files = verify_freeze(task.name, artifacts, frozen, task_version(task))
    lock = json.loads((task / "evaluator.lock").read_text())
    spec = json.loads((task / "contract.json").read_text())
    if (lock["task_id"] != task.name or lock["schema"] != "bpb-evaluator-source/1"
            or spec["task_id"] != task.name or spec["response_space_profile"] != "byte_next_v1"
            or spec["metric_version"] != "utf8-byte-eos-v1" or "cognitive_baseline" not in spec):
        raise ValueError("Test contract mismatch")
    test, = lock["files"]
    if test["path"] != "test.jsonl":
        raise ValueError("unexpected Test mapping")
    spec["splits"]["test"] = test
    mode = os.environ.get("BPB_SUBMISSION_ISOLATION")
    image = os.environ.get("BPB_INFERENCE_IMAGE", "")
    if mode == "linux-seccomp":
        worker = LinuxWorker
    elif mode == "docker" and IMMUTABLE_IMAGE.fullmatch(image):
        worker = Worker
    else:
        raise RuntimeError("isolated inference is required")
    public = cached_published_splits(spec)
    if not public:
        raise ValueError("missing pinned public splits for Fit references")
    metrics, _ = score_split(artifacts.parent, data, spec, image, split="test", worker_factory=worker,
                             train_path=public["train"], frozen_files=files)
    if any(key not in metrics for key in ("chance_nll", "base_rate_nll", "cognitive_nll")):
        raise ValueError("incomplete Test references")
    verify_freeze(task.name, artifacts, frozen, task_version(task))
    return metrics


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in ("task", "artifacts", "data", "frozen"):
        parser.add_argument("--" + name, type=Path, required=True)
    result = evaluate(**vars(parser.parse_args()))
    print(START, json.dumps(result, allow_nan=False), END, sep="\n")
