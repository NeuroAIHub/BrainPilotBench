"""Local Bench contracts and the versioned handoff to experiment registration."""

import csv
import hashlib
import json
import os
import re

from . import PUBLIC
from artifact_checks import strict_json as read

VERSION = "0.7-byte-next-v1"
PROTOCOL = "psych101-workspace/1"
MODEL = "deepseek-v4.1-flash"
GLM_MODEL = "glm-5.3"
FLASH = ("codex__" + MODEL, "claude-code__" + MODEL)
GLM = ("codex__" + GLM_MODEL, "claude-code__" + GLM_MODEL)
KIMI_MODEL = "kimi-k3.1-pro"
KIMI = ("codex__" + KIMI_MODEL, "claude-code__" + KIMI_MODEL)
RESPONSES = ("gpt-6.1-sol", "gpt-6-astra")
OPUS_MODEL = "claude-opus-5-5"
OPUS = "claude-code__opus-5.5"
ARMS = FLASH + GLM + KIMI + tuple("codex__" + m for m in RESPONSES) + (OPUS,)
PROVIDERS = {
    MODEL: "DEEPSEEK", GLM_MODEL: "GLM", KIMI_MODEL: "KIMIK", OPUS_MODEL: "CLAUDE",
    **{m: "GPT" for m in RESPONSES},
}


def need(condition, message):
    if not condition:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def enc(obj):
    return (json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()


def loads(data):
    def unique(pairs):
        need(len(dict(pairs)) == len(pairs), "Duplicate JSON key")
        return dict(pairs)

    return json.loads(
        data, object_pairs_hook=unique, parse_constant=lambda _: need(False, "Non-finite JSON value")
    )


def run_id(value):
    need(
        isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,159}", value),
        "Invalid run ID",
    )
    return value


def regular_bytes(root, relative, limit=256001):
    path = root / relative
    need(
        path.resolve(strict=True) == path
        and path.is_relative_to(root)
        and path.is_file()
        and path.stat().st_size <= limit,
        "Expected a bounded regular file",
    )
    return path.read_bytes()


def profile(arm):
    need(arm in ARMS, "Unsupported Psych-101 arm")
    harness, model = arm.split("__")
    if arm == OPUS:
        model = OPUS_MODEL
    codex = harness == "codex"
    args = []
    if model in RESPONSES:
        args = ["-c", 'model_reasoning_effort="high"']
    elif model == OPUS_MODEL:
        args = ["--effort", "high"]
    return dict(
        harness=harness,
        model=model,
        protocol="responses" if model in RESPONSES else "responses-to-messages" if codex else "messages",
        reasoning_effort="high" if args else "default",
        arm_id=arm,
        harness_version="0.144.4" if codex else "2.1.195",
        extra_args=args,
        model_called=False,
    )


def contracts(root=PUBLIC):
    """Render the single-turn paired prompts exactly as the Bench task loader does."""
    template = regular_bytes(root, "_shared/prompts/cognitive-modeling-v1.md").decode().strip()
    need(template.count("{{task}}") == 1, "Unexpected template")
    rows = csv.DictReader(regular_bytes(root, "six-domain-selection.csv").decode().splitlines())
    result = {}
    for row in rows:
        original = run_id(row["task_id"])
        need(row["open_task_id"] == original + "-open", "Mismatched task pair")
        for task, condition in ((original, "cognitive"), (original + "-open", "open")):
            folder = root / task
            spec = loads(regular_bytes(folder, "contract.json"))
            meta = regular_bytes(folder, "task.yaml")
            need(
                spec["task_id"] == task
                and spec["model_seeds"] == [0, 1, 2]
                and spec["response_space_profile"] == "byte_next_v1"
                and spec["metric_version"] == "utf8-byte-eos-v1"
                and f'version: "{VERSION}"' in meta.decode().splitlines(),
                "Contract mismatch",
            )
            intro = regular_bytes(root, f"_shared/prompts/{condition}.md").decode().strip()
            turns = regular_bytes(folder, "prompt/turns.yaml").decode()
            header = f"- template: cognitive-modeling-v1\n  instruction: {condition}\n  then: wait_idle\n  send: |-\n"
            lines = turns.removeprefix(header).splitlines()
            need(
                turns.startswith(header)
                and lines
                and all(not line or line.startswith("    ") for line in lines),
                "Unexpected task prompt",
            )
            body = "\n".join(line[4:] for line in lines).strip()
            if condition == "cognitive":
                original_body = body
            need(body == original_body and spec["experiment_id"] in body, "Pair mismatch")
            prompt = intro + "\n\n" + template.replace("{{task}}", body)
            result[task] = dict(
                task=task,
                task_version=VERSION,
                prompt=prompt,
                prompt_sha256=sha(prompt.encode()),
                task_yaml_sha256=sha(meta),
                data_lock_sha256=sha(regular_bytes(folder, "data.lock")),
            )
    need(len(result) == 12, "Expected six pairs")
    return result


def claim_for(folder, task, arm, entry, root):
    """A registration never grants access to arbitrary paths, code or client options."""
    need(folder.absolute() == folder.resolve(strict=True), "Unexpected claim link")
    need(
        all(not (folder / name).is_symlink() for name in ("result.json", "bench-registration.json")),
        "Unexpected registration link",
    )
    record = read(folder / "result.json")
    rid = run_id(record["run_id"])
    need(folder.parts[-5:] == ("02_runs", "psychology", task, arm, rid), "Wrong claim path")
    expected = dict(
        domain="psychology",
        task=task,
        arm_id=arm,
        task_version=VERSION,
        prompt_sha256=entry["prompt_sha256"],
        status="CLAIMED",
        trace_policy="archive-v1",
        assessment_policy="contributor-v1",
    )
    need(
        all(record.get(k) == v for k, v in expected.items())
        and record.get("claimant")
        and not record.get("selected")
        and not record.get("test")
        and not record.get("validation"),
        "Expected a fresh, unscored claim",
    )
    ticket = read(folder / "bench-registration.json")
    need(
        ticket
        == dict(
            protocol=PROTOCOL,
            run_id=rid,
            profile=profile(arm),
            batch_id=record["batch_id"],
            claim_sha256=sha((folder / "result.json").read_bytes()),
            **{k: v for k, v in entry.items() if k != "prompt"},
        ),
        "Registration mismatch",
    )
    need(not os.path.lexists(folder / "psych101-started.json"), "Claim already started")
    for path in folder.parent.glob("*/result.json"):
        prior = read(path)
        need(prior["run_id"] == path.parent.name, "Mismatched historical registration")
        if path.parent == folder or prior.get("task_version") != VERSION:
            continue
        if prior.get("batch_id") == record["batch_id"]:
            old = root / run_id(prior["run_id"])
            need(
                not prior.get("test")
                and not prior.get("validation")
                and not prior.get("selected")
                and prior.get("status") not in ("RUNNING", "PENDING_EVAL", "CLAIMED", "PASS")
                and not any((root.parent / "batches").glob(f"*/receipts/{old.name}.verified.json"))
                and not (old / "frozen-manifest.json").exists()
                and not any(old.glob("test-*"))
                and not any(old.glob("valid-*")),
                "Already scored, frozen or in progress",
            )
    return record
