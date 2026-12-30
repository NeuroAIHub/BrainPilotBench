"""Owner-side integration with the versioned Psych-101 Fit/byte runner.

Only data and the sandbox environment are installed separately. Workspace files are validated
here and executed exclusively in separate read-only offline workers.
"""

import csv
from contextlib import ExitStack
from statistics import mean
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys

from scripts.research_session import require_completed
from scripts.psych101_fit import SESSION_SECONDS, REMINDER_SECONDS
from scripts.psych101_runtime import budget, fit_mcp
from scripts.psych101_runtime.runtime import Runtime
from scripts.psych101_runtime.evaluate import Evaluation

from scripts.psych101_runtime.protocol import enc, loads, need, read, sha
from scripts.psych101_runtime.workspace import read_file

SEEDS = (0, 1, 2)


def write(path, obj):
    with path.open("xb") as file:
        file.write(enc(obj))


def system_message(stats):
    return f"""You are a modeling agent in the managed Bench environment. Follow the task and choose the model yourself.
The session has {SESSION_SECONDS // 60} minutes including tools and saving your files. Every tool reports time remaining. Reserve the last {REMINDER_SECONDS // 60} minutes for submission.
Your working directory is a private writable workspace. Save two real files with mcp__fit__write_file(path, content). You can inspect them with mcp__fit__read_file(path) and replace them before time expires. Chat messages do not submit files.
Only Fit is available during research. Use mcp__fit__python(code) for offline Python with read-only FIT_PATH and load_model() to import your saved model.py. Calls start fresh, with 12 minutes, one thread and 6 GiB each. Print only aggregate diagnostics. No other datasets, shell or network.
Fit has {stats["participants"]} participants and {stats["responses"]} marked responses. Fit NLLs are chance {stats["chance_nll"]:.6f}, human frequency {stats["base_rate_nll"]:.6f}, and task reference {stats["cognitive_nll"]:.6f} on {stats["cognitive_responses"]} responses.
For this workspace the controller runs the training, seed packaging, freeze and evaluation commands from the task. Your deliverables are:
- model.py (up to 256 KiB), a complete, self-contained Python 3.12 file. Define fit(path, seed) returning a JSON dictionary of weights and an integer parameter count as a pair. Define Model(config, weights) with predict_next(prefix, response_prefix_bytes) exactly as specified in the task. Responses are single ASCII keys. Return EOS with probability one after a key. No fitting, subprocesses or file reads during inference.
- Implement Model.event(self) in that same file. After predict_next(prefix, b"") return a list of target keys for a frequent, prespecified condition, otherwise None. Use no current response or future information. Do not mutate state in event().
- report.md (up to 64 KiB) describing the model, equations, parameters, seed handling, limitations, the pre-response condition, target and falsifiable prediction. The controller computes its rate from Fit probabilities and appends public evaluation results.
The controller fits seeds 0, 1 and 2 from your unchanged model.py and generates config.json and weights.json for each. It checks the prediction on Holdout and evaluates Valid and private Test after freezing. No held-out information is returned to you. Confirm both files were saved before ending."""


class Domain:
    def __init__(self, runtime, task, folder):
        need(__debug__ and sys.version_info[:2] == (3, 12), "请使用领域 Python 3.12 环境并启用校验")
        self.directory, self.task, self.folder = runtime, task, folder
        self.source = task.removesuffix("-open")
        self.c = Runtime(runtime, task, folder)
        self.ev = Evaluation(self.c)
        self.index = self.c.index
        self.runtime_sha256 = self.c.hashes
        self.fit_sha = self.c.fit_sha
        self.spec = self.c.spec(task)
        need(dict(self.spec, task_id=self.source) == self.c.spec(self.source), "任务合同不匹配")
        stats = self.c.fit_stats
        need(stats["task_id"] == self.source and stats["split"] == "fit", "Fit 参考摘要不符")
        self.system = system_message(stats)
        self.fit_stats = stats

    def visibility(self, run_id, arm_id):
        # Probe from inside a real Fit process, with the exact tool identity.
        # These owner directories exist outside the jail. Only counts come back.
        paths = [str(self.folder.parent), str(self.c.owner), str(self.directory)]
        need(all(Path(s).is_dir() for s in paths), "缺少对照目录")
        code = f"""import os, json
assert os.geteuid()!=0 and not os.getgroups()
assert set(os.listdir('/')) == {{'fit.jsonl','site','stdlib'}}
assert os.access(FIT_PATH,os.R_OK) and not os.access(FIT_PATH,os.W_OK)
with open(FIT_PATH) as f:
    assert len(f.readline())>0
counts=dict(targets=0,listed=0,readable=0,denied=0,skipped=0)
for p in {paths!r}:
    counts['targets']+=1
    try: os.stat(p)
    except (FileNotFoundError,PermissionError): counts['denied']+=1
    else: counts['skipped']+=1
print(json.dumps(counts))"""
        output, failed = fit_mcp.worker(self.c.root, self.index, code)
        need(not failed, "实际 Fit 身份隔离检查失败")
        receipt = dict(
            loads(output.splitlines()[-1]),
            schema="brainbench.peer-visibility/1",
            phase="before",
            run_id=run_id,
            arm_id=arm_id,
            scope="selected",
            privileged=False,
            at_utc=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        need(receipt["denied"] == receipt["targets"] == len(paths), "隔离检查无法确认隐藏目录不可见")
        return receipt

    def freeze(self):
        folder = self.folder
        require_completed(folder)
        workspace = folder / "workspace"
        code = read_file(workspace, "model.py")
        description = read_file(workspace, "report.md")
        research = budget.research_seconds(folder)
        stage = budget.Stage("fit", budget.FIT_SECONDS, research)
        with stage.enforce():
            self._fit(code, description, stage)
            self.verify()
            manifest = self.binding()
            budget.record_fit(folder, manifest, research, stage)
        write(folder / "frozen-manifest.json", manifest)

    def _fit(self, code, description, stage):
        c, ev, folder, t = self.c, self.ev, self.folder, self.source
        write(
            folder / "generation.json",
            dict(
                description=description,
                source_sha256=sha(code.encode()),
                report_sha256=sha(description.encode()),
                fit_sha256=self.fit_sha,
                task_id=self.task,
                source_task_id=t,
            ),
        )
        for seed in SEEDS:
            args = c.boxargs(t, True, seed)
            payload = json.dumps(dict(code=code, seed=seed)).encode() + b"\n"
            with (folder / f"fit-{seed}.stderr").open("xb") as err:
                result = subprocess.run(
                    **args,
                    input=payload,
                    stdout=subprocess.PIPE,
                    stderr=err,
                    timeout=min(720, stage.remaining()),
                )
            result.check_returncode()
            need(len(result.stdout) <= 16 * 1024**2, "参数文件过大")
            weights, count = loads(result.stdout)
            need(
                isinstance(weights, dict)
                and type(count) is int
                and 0 <= count <= self.spec["max_parameters"]
                and c.checks.numeric_elements(weights) <= self.spec["max_saved_numeric_state"],
                "拟合参数超限",
            )
            dest = c.submission(t) / f"seed-{seed}"
            dest.mkdir(parents=True)
            (dest / "model.py").write_bytes(code.encode("utf-8"))
            (dest / "weights.json").write_text(json.dumps(weights, allow_nan=False, separators=(",", ":")))
            write(
                dest / "config.json",
                dict(
                    seed=seed,
                    parameter_count=count,
                    training_command=f"fit(FIT_PATH, {seed})",
                    training_data="Fit SHA256 " + self.fit_sha,
                    seed_handling="separate fits",
                    fit_determinism="stochastic",
                    saved_state_description=description[:5500],
                    response_space_profile="byte_next_v1",
                ),
            )
            write(
                folder / f"trained-{seed}.json",
                dict(
                    seed=seed,
                    fit_sha256=self.fit_sha,
                    code_sha256=sha(code.encode()),
                    weights_sha256=c.sha(dest / "weights.json"),
                    exit_code=result.returncode,
                ),
            )
            ev.score_one(t, seed, "fit", stage)
        stage.remaining()
        ev.calibrate(t)

    def binding(self):
        paths = [
            "prompt.md",
            "system.md",
            "launch.json",
            "input.json",
            "prediction.json",
            "sealed.json",
            "generation.json",
            "trace.json",
            "peer-visibility.json",
            "claim.json",
            "workspace/model.py",
            "workspace/report.md",
        ]
        return {name: self.c.sha(self.folder / name) for name in paths}

    def verify(self):
        manifest = self.folder / "frozen-manifest.json"
        if manifest.exists():
            need(read(manifest) == self.binding(), "题面、会话或冻结预测已改变")
        seal = read(self.folder / "sealed.json")
        need(
            seal["task"] == self.task
            and seal["files"] == self.ev.weights_hashes(self.source)
            and len(seal["files"]) == 9
            and (self.folder / "prediction.json").is_file(),
            "冻结件已变化或不完整",
        )
        generation = read(self.folder / "generation.json")
        need(
            generation["source_sha256"]
            == seal["model_sha256"]
            == self.c.sha(self.folder / "workspace/model.py")
            and generation["report_sha256"] == self.c.sha(self.folder / "workspace/report.md"),
            "Workspace changed after submission",
        )
        for k in SEEDS:
            fit = read(self.folder / f"trained-{k}.json")
            need(
                fit["seed"] == k
                and fit["exit_code"] == 0
                and fit["fit_sha256"] == self.fit_sha
                and fit["code_sha256"] == seal["model_sha256"]
                and fit["weights_sha256"] == seal["files"][f"seed-{k}/weights.json"],
                "实际拟合回执不一致",
            )

    def check_score(self, split, seed):
        receipt = read(self.folder / f"{split}-{seed}.receipt.json")
        need(receipt == self.score_receipt(split, seed), "独评回执已变化")
        return read(self.folder / f"{split}-{seed}.json")

    def score_receipt(self, split, seed):
        return dict(
            task=self.task,
            seed=seed,
            split=split,
            manifest=self.c.sha(self.folder / "frozen-manifest.json"),
            score=self.c.sha(self.folder / f"{split}-{seed}.json"),
            sums=self.c.sha(self.folder / f"{split}-{seed}-sums.npy"),
        )

    def evaluate(self, splits):
        require_completed(self.folder)
        need((self.folder / "frozen-manifest.json").is_file(), "缺少冻结清单")
        self.verify()
        # A receipt-only check is read-only and consumes no new inference budget.
        with ExitStack() as stack:
            self._score_splits(splits, stack)
        if {"holdout", "valid"} <= set(splits):
            self.public_report()

    def _score_splits(self, splits, stack):
        stage = None
        for split in splits:
            _, ref = self.ev.checkdata(self.source, split)
            for seed in SEEDS:
                path = self.folder / f"{split}-{seed}.json"
                guard = self.folder / f"{split}-{seed}.started"
                if path.exists():
                    self.check_score(split, seed)
                else:
                    need(
                        not guard.exists()
                        and not (self.folder / f"{split}-{seed}.receipt.json").exists()
                        and not (self.folder / f"{split}-{seed}-sums.npy").exists(),
                        "该次推断已经启动且无回执，须先复核",
                    )
                    if stage is None:
                        stage = stack.enter_context(budget.evaluation_clock(self.folder))
                    stage.remaining()
                    guard.touch(exist_ok=False)
                    self.ev.score_one(self.source, seed, split, stage)
                    self.verify()
                    receipt = self.score_receipt(split, seed)
                    stage.remaining()
                    write(self.folder / f"{split}-{seed}.receipt.json", receipt)
                row = read(path)
                need(
                    (row["task_id"], row["split"], row["seed"], row["responses"], row["participants"])
                    == (self.task, split, seed, ref["responses"], ref["rows"]),
                    "计分回执不匹配",
                )
                self.verify()

    def public_report(self):
        """Append public validation and the prespecified Holdout check, never Test."""
        with (self.c.base / "six-domain-baseline-results.csv").open() as stream:
            refs = {r["split"]: r for r in csv.DictReader(stream) if r["task_id"] == self.source}
        pred = read(self.folder / "prediction.json")
        lines = [
            pred["model"],
            "",
            "## Frozen forecast and public evaluation",
            "",
            f"Fit forecast {pred['predicted_rate']:.6f} on {pred['fit_condition_count']} events "
            f"from a replay of {pred['fit_participants']} Fit participants.",
            "",
            "| Split | Participants | Responses | NLL | Chance | Frequency | Cognitive | Matched responses | Matched NLL | Gain over frequency | Gain over cognitive |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        forecasts = []
        for split in ("holdout", "valid"):
            r = refs[split]
            rows = [self.check_score(split, k) for k in SEEDS]
            need(
                all(
                    (x["participants"], x["responses"], x["cognitive_responses"])
                    == (int(r["participants"]), int(r["responses"]), int(r["cognitive_responses"]))
                    for x in rows
                ),
                "基线与模型的评分范围不一致",
            )
            if split == "holdout":
                forecasts = [x["forecast"] for x in rows]
            nll = mean(x["nll"] for x in rows)
            matched = mean(x["comparison_nll"] for x in rows)
            lines.append(
                f"| {split} | {r['participants']} | {r['responses']} | {nll:.6f} | {r['chance_nll']} | "
                f"{r['base_rate_nll']} | {r['cognitive_nll']} | {r['cognitive_responses']} | {matched:.6f} | "
                f"{float(r['base_rate_nll']) - nll:.6f} | {float(r['cognitive_nll']) - matched:.6f} |"
            )
        lines += ["", "Holdout checks use approximate 95% participant-clustered intervals.", ""]
        for k, r in enumerate(forecasts):
            if r.get("cluster_se") is None:
                lines.append(f"- Seed {k} has insufficient data for an interval.")
                continue
            margin = 1.96 * r["cluster_se"]
            lo, hi = max(0, r["observed"] - margin), min(1, r["observed"] + margin)
            verdict = "inside" if lo <= pred["predicted_rate"] <= hi else "outside"
            lines.append(
                f"- Seed {k} has {r['n']} events from {r['participants']} participants. "
                f"Observed rate {r['observed']:.5f}. The forecast falls {verdict} [{lo:.5f}, {hi:.5f}]."
            )
        (self.folder / "bundle/artifacts/report.md").write_text("\n".join(lines) + "\n")
