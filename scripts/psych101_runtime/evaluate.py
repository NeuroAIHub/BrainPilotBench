"""Controller-side scoring. Only the causal response prefix enters the jailed worker."""

import json
import math
import os
import signal
import struct
import subprocess
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean

from .protocol import enc, need, read as js

import artifact_checks as checks
import score_isolated as sc


def save(path, obj):
    with path.open("xb") as f:
        f.write(enc(obj))


@contextmanager
def score_deadline(seconds):
    def expired(*_):
        raise TimeoutError("scoring timeout")

    previous = signal.signal(signal.SIGALRM, expired)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def conditional_summary(rows):
    people = [e for e in rows if e[0]]
    n = sum(e[0] for e in people)
    if not n:
        return {"participants": 0, "n": 0}
    obs = sum(e[1] for e in people) / n
    pred = math.fsum(e[2] for e in people) / n
    m = len(people)
    se = math.sqrt(m / (m - 1) * sum((x[1] - obs * x[0]) ** 2 for x in people)) / n if m > 1 else None
    return dict(participants=m, n=n, observed=obs, expected=pred, cluster_se=se)


class ByteWorker:
    """Translate Bench requests to the isolated worker without sending target labels."""

    distribution = struct.Struct("<257d")

    def __init__(self, send, recv):
        self.send = send
        self.recv = recv
        self.detail = []
        self.queries = 0

    def request(self, message, deadline):
        if time.monotonic() >= deadline:
            raise TimeoutError("Scoring deadline expired")
        if message["op"] == "new_participant":
            self.send.write(b"N")
            self.send.flush()
            need(self.recv.read(1) == b"N", "Participant reset failed")
            self.detail.append([0, 0.0, 0, 0.0, 0, 0, 0.0])
            self.position = 0
            return {"ready": True}
        need(message["op"] == "predict_byte", "Expected byte protocol")
        step = message["step"]
        if not step:
            prefix = message["prefix"]
            segment = prefix[self.position :].encode()
            self.position = len(prefix)
            self.send.write(b"P" + len(segment).to_bytes(4, "little") + segment)
            self.send.flush()
            size = int.from_bytes(self.recv.read(4), "little")
            need(0 < size <= 65536, "Invalid forecast metadata")
            self.event = json.loads(self.recv.read(size))
        else:
            self.send.write(b"B" + bytes(message["response_prefix_bytes"][-1:]))
            self.send.flush()
        data = self.recv.read(self.distribution.size)
        need(len(data) == self.distribution.size, "Truncated inference response")
        self.queries += 1
        return dict(
            response_id=message["response_id"],
            step=step,
            probabilities=list(self.distribution.unpack(data)),
        )

    def observe(self, span, first, loss, comparison):
        # All six experiments have single ASCII response keys. Forecast diagnostics
        # are recorded separately and never change the likelihood computed by Bench.
        row = self.detail[-1]
        row[0] += 1
        row[1] += loss
        if comparison is not None:
            row[2] += 1
            row[3] += comparison
        if self.event is not None:
            need(
                isinstance(self.event, list)
                and self.event
                and all(type(v) is str and len(v) == 1 and v.isascii() for v in self.event),
                "Expected one or more single-byte event targets",
            )
            row[4] += 1
            row[5] += span.raw in self.event
            row[6] += sum(first[ord(v)] for v in set(self.event))

    def close(self):
        # Evaluation.worker owns the process and pipe lifetimes.
        pass


class Evaluation:
    def __init__(self, runtime):
        self.c = runtime

    def checkdata(self, task, split):
        c = self.c
        need(task == c.source and split in ("fit", "holdout", "valid", "test"), "划分不匹配")
        path = c.owner / task / (split + ".jsonl")
        info = js(c.owner / "manifest.json")["tasks"][task]["splits"][split]
        need(
            path.is_file()
            and path.resolve() == path
            and not path.stat().st_mode & 0o077
            and checks.digest(path) == info["sha256"],
            "划分文件不可用或摘要不符",
        )
        if split == "test":
            (lock,) = js(c.base / c.task / "evaluator.lock")["files"]
            need(all(lock[k] == info[k] for k in ("sha256", "responses", "rows")), "Test 绑定不一致")
        elif split == "valid":
            need(c.spec(c.task)["splits"]["valid"]["sha256"] == info["sha256"], "Valid 绑定不一致")
        elif split == "fit":
            need(c.verify_fit() == info["sha256"], "Fit 绑定不一致")
        return path, info

    def weights_hashes(self, task):
        sub = self.c.submission(task)
        return {p.relative_to(sub).as_posix(): checks.digest(p) for p in sorted(sub.glob("seed-*/*"))}

    def seal(self, task):
        d = self.c.folder
        sub = self.c.submission(task)
        hashes = self.weights_hashes(task)
        need(len(hashes) == 9, "需要完整的三个种子")
        same = len({hashes[f"seed-{k}/weights.json"] for k in range(3)}) == 1
        for k in range(3):
            cfg = sub / f"seed-{k}/config.json"
            info = js(cfg)
            info["fit_determinism"] = "deterministic" if same else "stochastic"
            info["seed_handling"] = "Fit independently with seeds 0, 1 and 2. " + (
                "All fitted weights identical." if same else "Weights vary by seed."
            )
            cfg.write_bytes(enc(info))
        (sub.parent / "report.md").write_text(js(d / "generation.json")["description"] + "\n")
        with tempfile.TemporaryDirectory(dir=d) as tmp:
            model_hash = sc.stage_required(d / "bundle", Path(tmp), self.c.spec(self.c.task))
        save(
            d / "sealed.json",
            dict(
                task=self.c.task,
                source_task_id=task,
                seed_weights_identical=same,
                files=self.weights_hashes(task),
                model_sha256=model_hash,
                utc=datetime.now(timezone.utc).isoformat(),
            ),
        )

    @contextmanager
    def worker(self, t, k, split):
        seed = self.c.submission(t) / f"seed-{k}"
        code = (seed / "model.py").read_text()
        job = dict(
            code=code,
            config=checks.strict_json(seed / "config.json"),
            weights=checks.strict_json(seed / "weights.json"),
        )
        # Only fitting diagnostics can surface model diagnostics for repairs.
        log = (
            (self.c.folder / f"fit-probe-{k}.log").open("wb") if split == "fit" else open(os.devnull, "wb")
        )
        proc = subprocess.Popen(
            **self.c.boxargs(t, False, k), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log
        )
        try:
            proc.stdin.write((json.dumps(job, allow_nan=False) + "\n").encode())
            proc.stdin.flush()
            if proc.stdout.read(2) != b"OK":
                raise ValueError("inference box failed")
            yield proc.stdin, proc.stdout
            proc.stdin.close()
            if proc.wait(timeout=10):
                raise ValueError("inference process failed")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stdout.close()
            log.close()

    def score_one(self, t, k, split):
        import numpy as np

        d = self.c.folder
        t0 = time.monotonic()
        if split != "fit":
            frozen = js(d / "sealed.json")
            need(self.weights_hashes(t) == frozen["files"], "模型已变化")
            need((d / "prediction.json").is_file(), "缺少冻结预测")
        path, info = self.checkdata(t, split)
        spec = self.c.spec(self.c.task)
        spec["splits"][split] = info
        seconds = min(2380, (spec["scoring_timeout_min"] - 5) * 60)
        need(seconds > 0, "Only complete, bounded splits may be scored")
        with score_deadline(seconds), self.worker(t, k, split) as pipes, path.open("rb") as stream:
            worker = ByteWorker(*pipes)
            result = sc.score_seed(
                self.c.submission(t),
                k,
                (json.loads(line) for line in stream),
                spec,
                time.monotonic() + seconds,
                None,
                split=split,
                worker_factory=lambda *_: worker,
                observe_response=worker.observe,
            )
        detail = worker.detail
        count = result["responses"]
        need(len(detail) == info["rows"], "Participant coverage mismatch")
        if split != "fit":
            need(self.weights_hashes(t) == frozen["files"], "模型已变化")
        else:
            need(not result["infinite_nll"], "Zero fitting probability")
        record = dict(
            task_id=self.c.task,
            source_task_id=t,
            split=split,
            seed=k,
            participants=len(detail),
            responses=count,
            nll=result["nll"],
            cognitive_responses=result.get("cognitive_responses", count),
            comparison_nll=result.get("lottery_model_nll", result["nll"]),
            byte_queries=worker.queries,
            forecast=conditional_summary([row[4:] for row in detail]),
            seconds=round(time.monotonic() - t0, 2),
        )
        print(t, split, k, count, "OK", record["seconds"], flush=True)
        # Owner-only paired loss sums, never in the report or submitted bundles.
        np.save(d / f"{split}-{k}-sums.npy", np.array(detail))
        save(d / f"{split}-{k}.json", record)
        return record

    def calibrate(self, t):
        rows = [js(self.c.folder / f"fit-{k}.json") for k in range(3)]
        vals = [r["forecast"].get("expected") for r in rows]
        if None in vals:
            raise ValueError(
                "Model.event() never fired on the Fit replay. Verify that the incremental parser consumes each prior key, feedback and current display. A new chunk after an opening marker starts with the previous key, then >>. Preserve your model and ensure event() returns at least one target key for a frequent causal condition."
            )
        self.seal(t)
        forecast = {
            "model": js(self.c.folder / "generation.json")["description"],
            "seed_predicted_rate": vals,
            "predicted_rate": mean(vals),
            "fit_condition_count": rows[0]["forecast"]["n"],
            "fit_participants": rows[0]["participants"],
            "criterion": "A holdout participant-clustered 95% interval for the observed rate excluding the fit forecast contradicts this prediction.",
            "frozen_utc": datetime.now(timezone.utc).isoformat(),
        }
        save(self.c.folder / "prediction.json", forecast)
