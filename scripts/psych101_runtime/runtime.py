"""Only data and installed libraries live in the operator's runtime directory."""

import csv
import sys
from pathlib import Path

from .protocol import need, read

from . import BENCH, SHARED
import artifact_checks as checks

CODE = Path(__file__).resolve().parent
FIT_UID = 65013


def source_hashes():
    scripts = list(CODE.glob("*.py")) + [CODE / "requirements.txt", CODE.parent / "flash_messages.py", CODE.parent / "research_session.py"]
    scripts += [CODE.parent / name for name in ("messages_stream.py", "provider_transport.py")]
    scripts += list(CODE.parent.glob("psych101_*.py"))
    scripts.extend(
        SHARED / f
        for f in (
            "artifact_checks.py",
            "contract.py",
            "prepare_public.py",
            "score_isolated.py",
            "responses.py",
            "behavior_baselines.py",
            "cognitive_baselines.py",
        )
    )
    return {p.relative_to(BENCH).as_posix(): checks.digest(p) for p in sorted(scripts)}


def box(root, mode, uid):
    need(mode in ("debug", "fit", "score"), "未知隔离模式")
    need(not root.is_symlink() and root.is_dir() and not root.stat().st_mode & 0o222, "需要只读隔离目录")
    argv = [sys.executable, "-I", "-B", "-u", str(CODE / "box.py"), mode, str(root), str(uid), str(uid)]
    return dict(
        args=argv,
        cwd="/",
        close_fds=True,
        env=dict(
            PATH="/usr/bin:/bin",
            LC_ALL="C.UTF-8",
            OPENBLAS_NUM_THREADS="1",
            MKL_NUM_THREADS="1",
            OMP_NUM_THREADS="1",
        ),
    )


class Runtime:
    checks = checks
    sha = staticmethod(checks.digest)

    def __init__(self, root, task, folder):
        need(root.resolve() == root and not root.stat().st_mode & 0o077, "运行环境根目录须为本人专用")
        self.root = root / "resources"
        need(
            self.root.resolve() == self.root and not self.root.stat().st_mode & 0o077,
            "运行依赖必须是私有的独立安装目录",
        )
        self.base = self.root / "contracts"
        self.folder = folder
        self.task = task
        self.source = task.removesuffix("-open")
        config = read(self.root / "runtime.json")
        need(config["format"] == "psych101-runtime/1", "请用当前仓库的准备工具安装运行环境")
        self.owner = Path(config["splits"])
        self.hashes = source_hashes()
        self.hashes["resources"] = checks.digest(self.root / "runtime.json")
        with (self.base / "six-domain-selection.csv").open() as stream:
            self.tasks = [row["task_id"] for row in csv.DictReader(stream)]
        need(len(set(self.tasks)) == len(self.tasks) == 6, "实验清单不完整")
        self.index = self.tasks.index(self.source)
        self.fit_path = self.root / f"fit-box-{self.index}" / "fit.jsonl"
        self.fit_stats = read(self.root / "public" / self.source / "fit.json")
        for name, expected in config["files"].items():
            p = self.root / name
            need(
                p.resolve(strict=True).is_relative_to(self.root) and checks.digest(p) == expected,
                "运行目录中的合同或数据摘要发生变化",
            )
        self.fit_sha = self.verify_fit()
        need(config["fit"][self.source] == self.fit_sha, "运行目录 Fit 摘要不匹配")

    def spec(self, task):
        spec = read(self.base / task / "contract.json")
        need(spec["task_id"] == task and spec["max_parameters"] == 100000, "任务合同不匹配")
        return spec

    def verify_fit(self):
        p = self.fit_path
        need(
            p.resolve(strict=True) == p and p.is_file() and not (p.stat().st_mode & 0o222),
            "需要只读 Fit 数据",
        )
        expected = read(self.owner / "manifest.json")["tasks"][self.source]["splits"]["fit"]["sha256"]
        need(checks.digest(p) == expected, "Fit 文件与受控划分不一致")
        return expected

    def submission(self, task):
        need(task == self.source, "隔离任务不符")
        return self.folder / "bundle/artifacts/submission"

    def boxargs(self, task, train, seed):
        need(task == self.source and seed in range(3), "拟合任务或种子不符")
        if train:
            return box(self.fit_path.parent, "fit", FIT_UID)
        return box(self.root / "predict-box", "score", 62000 + self.index * 10 + seed)
