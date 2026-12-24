#!/usr/bin/env python3
"""Causal scoring controller: current targets stay outside the model container."""

from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import re
import select
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import uuid

from contract import checked_probabilities, displayed_options
from prepare_public import checked_split
from responses import parse_transcript
from artifact_checks import digest, numeric_elements, strict_json


DEFAULT_IMAGE = "bpb-psych101-inference@sha256:e0bc28779515b7f9f6191d65d1fa5a36c6770ca134b9b076be00d7d71a3f2f21"
IMMUTABLE_IMAGE = re.compile(r"(?:sha256:[0-9a-f]{64}|[^\s]+@sha256:[0-9a-f]{64})\Z")
FILES = ("model.py", "config.json", "weights.json")
MAX_FILE_BYTES = {"model.py": 256 * 1024, "config.json": 64 * 1024,
                  "weights.json": 16 * 1024 * 1024}
PER_QUERY_SECONDS = 20
MAX_SCORING_SECONDS = 25 * 60  # Below the task scorer's 30-minute outer cap.
MAX_WORKER_MESSAGE = 1024 * 1024
MAX_QUERY_BYTES = 1024 * 1024
MAX_RESPONSE_BYTES = 4096


def checked_byte_distribution(values) -> list[float]:
    """Require a complete probability distribution over 256 bytes plus EOS."""
    if type(values) is not list or len(values) != 257:
        raise ValueError("Byte model must return 257 probabilities including EOS")
    if any(type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 1 for value in values):
        raise ValueError("Invalid next-byte probability")
    if not math.isclose(math.fsum(values), 1.0, rel_tol=0, abs_tol=1e-8):
        raise ValueError("Next-byte probabilities are not normalized")
    return values


def stage_required(bundle: Path, target: Path, spec: dict) -> str:
    artifacts = bundle / "artifacts"
    for folder in (bundle, artifacts, artifacts / "submission"):
        metadata = folder.lstat()
        if not stat.S_ISDIR(metadata.st_mode):
            raise ValueError("Submission parent directory must be a real directory")
    report = artifacts / "report.md"
    if report.is_symlink() or not report.is_file():
        raise ValueError("Missing report.md")
    model_hashes = []
    for seed in (0, 1, 2):
        source = artifacts / "submission" / f"seed-{seed}"
        if not stat.S_ISDIR(source.lstat().st_mode):
            raise ValueError(f"seed-{seed} must be a real directory")
        destination = target / f"seed-{seed}"
        destination.mkdir(mode=0o755)
        paths = {}
        for name in FILES:
            path = source / name
            meta = path.lstat()
            if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_size > MAX_FILE_BYTES[name]:
                raise ValueError(f"Unsafe or oversized seed-{seed}/{name}")
            paths[name] = path
        config = strict_json(paths["config.json"])
        weights = strict_json(paths["weights.json"])
        if type(config) is not dict or type(weights) is not dict or config.get("seed") != seed:
            raise ValueError("Invalid seed config or weights")
        if type(config.get("parameter_count")) is not int or not 0 <= config["parameter_count"] <= spec["max_parameters"]:
            raise ValueError("Invalid declared parameter count; source review is still needed")
        if numeric_elements(weights) > spec["max_saved_numeric_state"]:
            raise ValueError("Numeric state exceeds public contract")
        required = ("training_command", "seed_handling", "fit_determinism", "training_data", "saved_state_description")
        if any(type(config.get(key)) is not str or not config[key].strip() for key in required):
            raise ValueError("Missing training provenance declaration")
        if config["fit_determinism"] not in ("deterministic", "stochastic") or config.get("response_space_profile") != spec["response_space_profile"]:
            raise ValueError("Invalid fitting/profile declaration")
        model_hashes.append(digest(paths["model.py"]))
        for name, path in paths.items():
            copied = destination / name
            shutil.copyfile(path, copied)
            if digest(copied) != digest(path):
                raise ValueError("Staged model file changed")
            copied.chmod(0o444)
        destination.chmod(0o555)
    if len(set(model_hashes)) != 1:
        raise ValueError("Three seeds must share model.py")
    return model_hashes[0]


class Worker:
    def __init__(self, stage: Path, seed: int, image: str):
        self.name = "bpb-psych-public-" + uuid.uuid4().hex[:12]
        worker = Path(__file__).with_name("inference_worker.py").resolve()
        if worker.is_symlink() or not worker.is_file():
            raise ValueError("Trusted worker source missing")
        cmd = ["docker", "run", "-i", "--rm", "--name", self.name,
               "--network", "none", "--log-driver", "none", "--read-only", "--cap-drop", "ALL",
               "--security-opt", "no-new-privileges", "--pids-limit", "32",
               "--cpus", "2", "--memory", "4g", "--user", "65532:65532",
               "--tmpfs", "/tmp:rw,nosuid,nodev,size=64m,mode=1777",
               "--env", "HOME=/tmp", "--env", "PYTHONDONTWRITEBYTECODE=1",
               "--mount", f"type=bind,source={stage.resolve()},target=/artifact,readonly",
               "--mount", f"type=bind,source={worker},target=/worker.py,readonly",
               "--entrypoint", "python3", image, "-I", "/worker.py", "--seed", str(seed)]
        self.start(cmd)

    def start(self, cmd, **kwargs):
        self.prefix_length = 0
        self.process = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, bufsize=0, **kwargs)
        assert self.process.stdin is not None and self.process.stdout is not None
        os.set_blocking(self.process.stdin.fileno(), False)
        os.set_blocking(self.process.stdout.fileno(), False)

    def request(self, payload: dict, deadline: float) -> dict:
        process = self.process
        assert process.stdin is not None and process.stdout is not None
        # Prefixes grow monotonically within a transcript. Transmit only the new
        # causal suffix to avoid quadratic traffic on long Test trajectories.
        if payload["op"] == "new_participant":
            self.prefix_length = 0
        elif payload["op"] == "predict_byte":
            payload = dict(payload)
            prefix = payload.pop("prefix")
            payload["append"] = prefix[self.prefix_length:]
            self.prefix_length = len(prefix)
        encoded = (json.dumps(payload, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
        if len(encoded) > MAX_QUERY_BYTES:
            raise ValueError("Causal query exceeds bounded IPC size")
        pending = memoryview(encoded)
        received = bytearray()
        while pending:
            remaining = min(PER_QUERY_SECONDS, deadline - time.monotonic())
            if remaining <= 0:
                raise TimeoutError("Model request exceeded scoring deadline")
            readable, writable, _ = select.select([process.stdout], [process.stdin], [], remaining)
            if readable:
                chunk = os.read(process.stdout.fileno(), 65536)
                if not chunk:
                    raise RuntimeError("Model worker exited before replying")
                received.extend(chunk)
                if len(received) > MAX_WORKER_MESSAGE or b"\n" in received:
                    raise ValueError("Unexpected early or oversized worker output")
            if writable:
                sent = os.write(process.stdin.fileno(), pending)
                pending = pending[sent:]
        while b"\n" not in received:
            remaining = min(PER_QUERY_SECONDS, deadline - time.monotonic())
            if remaining <= 0:
                raise TimeoutError("Model worker did not answer within query deadline")
            readable, _, _ = select.select([process.stdout], [], [], remaining)
            if not readable:
                raise TimeoutError("Model worker query timed out")
            chunk = os.read(process.stdout.fileno(), 65536)
            if not chunk:
                raise RuntimeError("Model worker exited before replying")
            received.extend(chunk)
            if len(received) > MAX_WORKER_MESSAGE:
                raise ValueError("Model worker reply too large")
        line, extra = bytes(received).split(b"\n", 1)
        if extra:
            raise ValueError("Model worker emitted extra output")
        answer = json.loads(line)
        if type(answer) is not dict:
            raise ValueError("Invalid worker reply")
        return answer

    def close(self) -> None:
        process = self.process
        try:
            if process.stdin is not None and not process.stdin.closed:
                process.stdin.close()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        finally:
            if self.name:
                subprocess.run(["docker", "rm", "-f", self.name], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=10, check=False)
            if process.stdout:
                process.stdout.close()


def lottery_loss(event, first_byte, eos_loss, full_loss):
    """Compare a submitted model to binary RW without changing the primary byte score."""
    phase, _, action, _, keys = event
    if action == "stop":
        return None
    if phase != "sample_free":
        return full_loss
    # Both keys are distinct single bytes. Condition the first byte on sampling
    # either lottery and retain the actual EOS loss. No counterfactual queries.
    mass = {a: first_byte[ord(k)] for k, a in keys.items() if a != "stop"}
    if not mass[action]:
        return math.inf
    return -math.log(mass[action] / sum(mass.values())) + eos_loss


def score_seed(stage: Path, seed: int, rows: list[dict], spec: dict, deadline: float, image: str,
               *, split="valid", worker_factory=None, observe_response=None) -> dict:
    """Score one seed. Optional owner-side diagnostics never enter the inference worker."""
    grid_panel = lottery_panel = False
    if spec.get("behavior_baselines_version"):
        from behavior_baselines import GRID, WULFF, decisions, events
        grid_panel = spec["experiment_id"] == GRID
        lottery_panel = spec["experiment_id"] == WULFF and "cognitive_baseline" in spec
    worker = (worker_factory or Worker)(stage, seed, image)
    losses = []
    legal_losses = []
    lottery_losses = []
    try:
        for row in rows:
            ready = worker.request({"op": "new_participant"}, deadline)
            if ready != {"ready": True}:
                raise ValueError("Model worker did not reset participant state")
            transcript = parse_transcript(row["text"])
            if grid_panel:
                grid_support = decisions(GRID, row["text"])
            if lottery_panel:
                lottery_support = events(WULFF, row["text"])
            for span in transcript.responses:
                prefix = transcript.prefix_for(span.response_id)
                if spec["response_space_profile"] == "byte_next_v1":
                    target = span.raw.encode("utf-8", errors="strict")
                    if len(target) > MAX_RESPONSE_BYTES:
                        raise ValueError("Marked response exceeds bounded byte length")
                    prior = []
                    token_losses = []
                    for step, symbol in enumerate((*target, 256)):
                        reply = worker.request({"op": "predict_byte", "response_id": span.response_id,
                                                "step": step, "prefix": prefix,
                                                "response_prefix_bytes": list(prior)}, deadline)
                        if reply.get("response_id") != span.response_id or reply.get("step") != step:
                            raise ValueError("Byte worker response ID/step mismatch")
                        distribution = checked_byte_distribution(reply.get("probabilities"))
                        if step == 0 and (lottery_panel or observe_response is not None):
                            first_byte = distribution
                        probability = distribution[symbol]
                        token_losses.append(-math.log(probability) if probability else math.inf)
                        if symbol != 256:
                            prior.append(symbol)
                    losses.append(math.fsum(token_losses) if all(math.isfinite(v) for v in token_losses) else math.inf)
                    if lottery_panel:
                        loss = lottery_loss(next(lottery_support), first_byte, token_losses[-1], losses[-1])
                        if loss is not None:
                            lottery_losses.append(loss)
                    if observe_response is not None:
                        observe_response(span, first_byte, losses[-1], loss if lottery_panel else losses[-1])
                    if grid_panel:
                        _, legal, action = next(grid_support)
                        if action in legal:
                            legal_losses.append(losses[-1])
                else:
                    options = displayed_options(prefix, spec)
                    if len(options) != spec["response_space_size"] or span.raw not in options:
                        raise ValueError("Public response differs from task contract")
                    reply = worker.request({"op": "predict", "response_id": span.response_id, "prefix": prefix}, deadline)
                    if reply.get("response_id") != span.response_id:
                        raise ValueError("Model worker response ID mismatch")
                    probabilities = checked_probabilities(reply.get("probabilities"), options)
                    probability = probabilities[span.raw]
                    losses.append(-math.log(probability) if probability else math.inf)
        if len(losses) != spec["splits"][split]["responses"]:
            raise ValueError("Response coverage changed")
        infinite = any(math.isinf(loss) for loss in losses)
        result = {"seed": seed, "nll": None if infinite else math.fsum(losses) / len(losses),
                  "infinite_nll": infinite, "responses": len(losses)}
        if lottery_panel:
            total = math.fsum(lottery_losses)
            result["cognitive_responses"] = len(lottery_losses)
            result["lottery_model_nll"] = total / len(lottery_losses) if lottery_losses and math.isfinite(total) else None
        if grid_panel:
            legal_sum = math.fsum(legal_losses)
            result["legal_responses"] = len(legal_losses)
            result["legal_nll"] = legal_sum / len(legal_losses) if legal_losses and math.isfinite(legal_sum) else None
        return result
    finally:
        worker.close()


def score(bundle: Path, public_dir: Path, spec: dict, image: str) -> tuple[dict, dict]:
    return score_split(bundle, public_dir, spec, image, split="valid")


def score_split(bundle, data, spec, image, *, split, worker_factory=None, train_path=None, frozen_files=None):
    source = data / f"{split}.jsonl"
    checked_split(source, spec, split)
    with source.open(encoding="utf-8") as stream:
        rows = [json.loads(line) for line in stream]
    if len(rows) != spec["splits"][split]["rows"]:
        raise ValueError("Participant count changed")
    scoring_minutes = spec.get("scoring_timeout_min", 30)
    if type(scoring_minutes) is not int or not 2 <= scoring_minutes <= 240:
        raise ValueError("Invalid finite scoring time budget")
    if spec["response_space_profile"] == "byte_next_v1":
        if scoring_minutes < 6:
            raise ValueError("Byte-sequence scoring needs at least six finite minutes")
        inner_seconds = (scoring_minutes - 5) * 60
    else:
        inner_seconds = min(MAX_SCORING_SECONDS, (scoring_minutes - 1) * 60)
    deadline = time.monotonic() + inner_seconds
    with tempfile.TemporaryDirectory(prefix="bpb-psych-stage-") as temp:
        stage = Path(temp) / "jail" / "artifact"
        stage.mkdir(parents=True)
        stage.parent.chmod(0o755)
        model_hash = stage_required(bundle, stage, spec)
        if frozen_files is not None:
            for path in stage.glob("seed-*/*"):
                if digest(path) != frozen_files["submission/" + path.relative_to(stage).as_posix()]:
                    raise ValueError("Staged inference file differs from frozen submission")
        stage.chmod(0o555)
        results = [score_seed(stage, seed, rows, spec, deadline, image,
                              split=split, worker_factory=worker_factory) for seed in (0, 1, 2)]
    infinite = any(item["infinite_nll"] for item in results)
    flat = {"nll_infinite": int(infinite),
            "responses": spec["splits"][split]["responses"], "participants": len(rows)}
    if spec["response_space_profile"] != "byte_next_v1":
        flat["uniform_reference_nll"] = math.log(spec["response_space_size"])
    if not infinite:
        flat["mean_response_nll"] = math.fsum(item["nll"] for item in results) / 3
        flat.update({f"seed_{item['seed']}_nll": item["nll"] for item in results})
    detail = {"status": "valid_infinite_loss" if infinite else "scored_public_validation",
              "scope": "public_validation_only_not_blind_test", "task_id": spec["task_id"],
              "metric_direction": "minimize", "seeds": results,
              "seed_triplet_is_independent_agent_research": False,
              "model_py_sha256": model_hash, "inference_backend": "isolated_docker_causal_prefix_v1",
              "inference_image": image, "labels_mounted_into_worker": False,
              "inference_protocol": spec["response_space_profile"],
              "metric_version": spec.get("metric_version", "closed-categorical-v1")}
    if split == "test":
        detail.update(status="test_infinite_loss" if infinite else "scored_private_test", scope="private_test",
                      inference_backend=os.environ["BPB_SUBMISSION_ISOLATION"])
    if "behavior_baselines_version" in spec:
        from behavior_baselines import VERSION, WULFF, evaluate, fit
        if spec["behavior_baselines_version"] != VERSION:
            raise ValueError("Unknown behavioral reference version")
        # Recompute using trusted code and pinned data, never agent-reported scores.
        references = evaluate(data, spec, fit(data, spec, train_path=train_path), split)
        detail["behavior_baselines"] = references
        flat["baseline_outside_support"] = references["outside_support"]
        if "grid_lapse" in references:
            flat["grid_lapse_rate"] = references["grid_lapse"]["rate"]
            flat["grid_revisits"] = references["revisits"]
        for name in ("chance", "base_rate", "cognitive"):
            for key in (f"{name}_nll", f"legal_{name}_nll"):
                if references.get(key) is not None:
                    flat[key] = references[key]
        for key in ("cognitive_responses", "nback_displays", "nback_display_nll"):
            if key in references:
                flat[key] = references[key]
        cognitive_score = "mean_response_nll"
        if spec["experiment_id"] == WULFF and "cognitive_baseline" in spec:
            cognitive_score = "lottery_model_nll"
            if any(item.get("cognitive_responses") != references["cognitive_responses"] for item in results):
                raise ValueError("Lottery response subsets differ")
            if all(item["lottery_model_nll"] is not None for item in results):
                flat["lottery_model_nll"] = math.fsum(item["lottery_model_nll"] for item in results) / len(results)
        if "legal_responses" in results[0]:
            if any(item["legal_responses"] != references["legal_responses"] for item in results):
                raise ValueError("Grid response subsets differ")
            if all(item["legal_nll"] is not None for item in results):
                flat["legal_model_nll"] = math.fsum(item["legal_nll"] for item in results) / len(results)
        # Compare only scores on the same response set and action space.
        for name, model_key in (("base_rate", "mean_response_nll"), ("cognitive", cognitive_score)):
            if model_key in flat and f"{name}_nll" in flat:
                flat[f"nll_gain_over_{name}"] = flat[f"{name}_nll"] - flat[model_key]
            if "legal_model_nll" in flat and f"legal_{name}_nll" in flat:
                flat[f"legal_nll_gain_over_{name}"] = flat[f"legal_{name}_nll"] - flat["legal_model_nll"]
    return flat, detail


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--contract", type=Path, required=True)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--public-dir", type=Path, required=True)
    args = parser.parse_args()
    sidecar = args.bundle / "psych101-public-validation.json"
    if os.environ.get("BPB_OFFICIAL_SCORING") == "1":
        sidecar.write_text(json.dumps({"status": "official_scoring_rejected", "reason": "Public validation has no authorized private Test"}) + "\n")
        print("Psych-101 public validation refuses official private-Test scoring", file=sys.stderr)
        return 0
    try:
        image = os.environ.get("BPB_INFERENCE_IMAGE") or os.environ.get("BPB_PSYCH101_IMAGE") or DEFAULT_IMAGE
        if not IMMUTABLE_IMAGE.fullmatch(image):
            raise ValueError("Psych-101 inference image must be an immutable sha256 image ID or repository digest")
        spec = strict_json(args.contract)
        if spec.get("schema") != "bpb-psych101-public-contract/1":
            raise ValueError("Unexpected public contract")
        flat, detail = score(args.bundle, args.public_dir, spec, image)
    except Exception as error:
        sidecar.write_text(json.dumps({"status": "invalid_or_unscored", "reason": str(error)}) + "\n")
        print(f"Psych-101 public validation unscored: {error}", file=sys.stderr)
        return 0
    sidecar.write_text(json.dumps(detail, indent=2, allow_nan=False) + "\n")
    print(">>>>> BPB_SCORES")
    print(json.dumps(flat, allow_nan=False, sort_keys=True))
    print("<<<<< BPB_SCORES")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
