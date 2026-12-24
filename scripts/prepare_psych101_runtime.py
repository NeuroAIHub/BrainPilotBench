"""Build the read-only Fit and inference filesystems from a stable Python installation."""

import argparse
import csv
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.psych101_runtime.protocol import contracts, enc, need, read, regular_bytes, sha
from artifact_checks import digest
from scripts.psych101_runtime.runtime import FIT_UID, Runtime

PACKAGES = (
    "numpy",
    "numpy.libs",
    "scipy",
    "scipy.libs",
    "scikit_learn.libs",
    "sklearn",
    "torch",
    "torchgen",
    "joblib",
    "threadpoolctl.py",
    "sympy",
    "mpmath",
    "safetensors",
    "functorch",
    "typing_extensions.py",
    "filelock",
    "networkx",
    "jinja2",
    "markupsafe",
    "fsspec",
    "cloudpickle",
)


def libraries(root):
    lib = Path(sys.base_prefix) / "lib/python3.12"
    site = Path(sys.prefix) / "lib/python3.12/site-packages"
    shutil.copytree(
        lib,
        root / "stdlib",
        ignore=shutil.ignore_patterns(
            "test", "tests", "site-packages", "__pycache__", "idlelib", "ensurepip"
        ),
    )
    target = root / "site"
    target.mkdir()
    for name in PACKAGES:
        src = site / name
        if src.is_dir():
            shutil.copytree(
                src, target / name, ignore=shutil.ignore_patterns("__pycache__", "tests", "include")
            )
        else:
            shutil.copyfile(src, target / name)
    for p in root.rglob("*"):
        need(not p.is_symlink() and (p.is_dir() or p.is_file()), "库目录中存在特殊文件")
        p.chmod(0o555 if p.is_dir() else 0o444)
    root.chmod(0o555)


def provision(runtime, public, reports, splits):
    need(
        sys.version_info[:2] == (3, 12) and os.geteuid() == 0 and sys.platform == "linux",
        "需要领域 Python 3.12 和可降权的 Linux 控制端",
    )
    for p in (runtime, splits, Path(sys.prefix), Path(sys.base_prefix)):
        need(".cache" not in p.resolve().parts and not p.stat().st_mode & 0o022, "请使用独立的受控安装目录")
    need(runtime.resolve() == runtime and not runtime.stat().st_mode & 0o077, "运行根目录必须为本人专用")
    dest = runtime / "resources"
    need(not os.path.lexists(dest), "安装位置已存在，请使用新版本目录")
    panel = contracts(public)
    manifest = read(splits / "manifest.json")
    with tempfile.TemporaryDirectory(dir=runtime) as tmp:
        root = Path(tmp) / "resources"
        root.mkdir()
        config = dict(format="psych101-runtime/1", splits=str(splits), files={}, fit={})

        def metadata(path, data):
            f = root / path
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(data)
            config["files"][path] = sha(data)

        for name in (
            "six-domain-selection.csv",
            "six-domain-baseline-results.csv",
            "_shared/prompts/cognitive.md",
            "_shared/prompts/open.md",
            "_shared/prompts/cognitive-modeling-v1.md",
        ):
            metadata("contracts/" + name, regular_bytes(public, Path(name), 256001))
        for task in panel:
            for name in ("contract.json", "evaluator.lock", "task.yaml", "data.lock", "prompt/turns.yaml"):
                metadata(f"contracts/{task}/{name}", regular_bytes(public, Path(task) / name, 256001))
        with (root / "contracts/six-domain-selection.csv").open() as stream:
            tasks = [row["task_id"] for row in csv.DictReader(stream)]
        lib = root / "predict-box"
        libraries(lib)
        for i, task in enumerate(tasks):
            report = reports / task / "behavior_baselines/fit.json"
            stats = json.loads(report.read_bytes())
            stats.pop("by_participant", None)
            fit = manifest["tasks"][task]["splits"]["fit"]
            need(
                (stats["task_id"], stats["split"], stats["participants"], stats["responses"])
                == (task, "fit", fit["rows"], fit["responses"]),
                "Fit 汇总与划分不符",
            )
            metadata(f"public/{task}/fit.json", enc(stats))
            p = splits / task / "fit.jsonl"
            need(
                p.resolve() == p and not p.stat().st_mode & 0o077 and digest(p) == fit["sha256"],
                "Fit 输入不符",
            )
            box = root / f"fit-box-{i}"
            box.mkdir()
            for group in ("stdlib", "site"):
                shutil.copytree(lib / group, box / group, copy_function=os.link)
            f = box / "fit.jsonl"
            shutil.copyfile(p, f)
            os.chown(f, 0, FIT_UID)
            f.chmod(0o440)
            box.chmod(0o555)
            config["fit"][task] = digest(f)
            need(config["fit"][task] == fit["sha256"], "Fit 副本不完整")
        (root / "runtime.json").write_bytes(enc(config))
        root.rename(dest)
    for task in tasks:
        Runtime(runtime, task, None).verify_fit()
    print(
        "Verified six read-only Fit inputs, one data-free inference environment and twelve prompt bindings."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("runtime", "public", "reports", "splits"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    provision(*(p.absolute() for p in (args.runtime, args.public, args.reports, args.splits)))
