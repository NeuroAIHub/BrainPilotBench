"""Deterministic, data-free exercise of the two real CLI clients and the Bench scorer."""

from contextlib import contextmanager
import csv
import json
import math
import os
from pathlib import Path
import shutil
import tempfile

from . import PUBLIC
from .protocol import RESPONSES, enc, need, read, sha

TASK = "psych101-badham2017deficits-exp1"
MODEL_FILE = """def fit(path, seed):
    with open(path) as data:
        assert data.readline()
    return {"seed": seed}, 0

class Model:
    def __init__(self, config, weights):
        assert config["seed"] == weights["seed"]

    def predict_next(self, prefix, response_prefix_bytes):
        p = [0.0] * 257
        if response_prefix_bytes:
            p[256] = 1.0
        else:
            p[65] = p[66] = 0.5
        return p

    def event(self):
        return ["A"]
"""
REPORT = "Uniform choice. Predict A at every response with probability one half."


def mock_provider(request):
    if request["model"] not in RESPONSES:
        return mock_message(request)
    from scripts.psych101_client import translator

    steps = [m for m in request["input"] if m.get("type") == "function_call_output"]
    messages = [dict(role="assistant", content=m["output"]) for m in steps]
    msg = mock_message(dict(model=translator().MODEL, messages=messages))
    return dict(translator().response_from_message(msg, {}, {}), model=request["model"])


def mock_message(request):
    count = sum(m["role"] == "assistant" for m in request["messages"])
    calls = [
        ("write_file", dict(path="model.py", content=MODEL_FILE)),
        ("python", dict(code="assert load_model().fit(FIT_PATH, 2)[0]['seed'] == 2; print(2718)")),
        ("read_file", dict(path="model.py")),
        ("write_file", dict(path="report.md", content=REPORT)),
    ]
    if count:
        response = json.dumps(request["messages"][-1])
        expected = ("Saved model.py", "2718", "def fit", "Saved report.md")[count - 1]
        need(
            expected in response and "[Session clock:" in response,
            "Missing workspace tool receipt: " + expected,
        )
    if count < len(calls):
        name, args = calls[count]
        part = dict(type="tool_use", id=f"call_{count}", name="mcp__fit__" + name, input=args)
    else:
        # This intentionally could not be parsed as Python.
        part = dict(type="text", text="Files saved. **Done** ± 1.\n```python\nraise AssertionError\n```")
    return dict(
        type="message",
        id=f"msg_fixture_{count}",
        model=request["model"],
        role="assistant",
        content=[part],
        stop_reason="tool_use" if count < len(calls) else "end_turn",
        stop_sequence=None,
        usage=dict(input_tokens=12, output_tokens=8),
    )


@contextmanager
def synthetic(runtime):
    """Copy only the installed data-free inference libraries. Never open any real split."""
    lib = runtime / "resources/predict-box"
    need(
        lib.resolve() == lib and {p.name for p in lib.iterdir()} == {"site", "stdlib"},
        "Expected isolated library installation",
    )
    with tempfile.TemporaryDirectory(dir=runtime) as tmp:
        root = Path(tmp) / "resources"
        root.mkdir()
        splits = root / "example"
        (splits / TASK).mkdir(parents=True)
        meta = {}
        for split in ("fit", "holdout", "valid"):
            row = dict(experiment="example", participant=split, text="First <<A>>. Second <<B>>.")
            data = (json.dumps(row) + "\n").encode()
            (splits / TASK / (split + ".jsonl")).write_bytes(data)
            meta[split] = dict(sha256=sha(data), rows=1, responses=2)
        (splits / "manifest.json").write_bytes(enc(dict(tasks={TASK: dict(splits=meta)})))
        config = dict(
            format="psych101-runtime/1", splits=str(splits), files={}, fit={TASK: meta["fit"]["sha256"]}
        )
        (root / "runtime.json").write_bytes(enc(config))
        public = root / "public" / TASK
        public.mkdir(parents=True)
        (public / "fit.json").write_bytes(
            enc(
                dict(
                    task_id=TASK,
                    split="fit",
                    participants=1,
                    responses=2,
                    chance_nll=math.log(2),
                    base_rate_nll=0.7,
                    cognitive_nll=0.7,
                    cognitive_responses=2,
                )
            )
        )
        contracts = root / "contracts"
        contracts.mkdir()
        shutil.copyfile(PUBLIC / "six-domain-selection.csv", contracts / "six-domain-selection.csv")
        for name in (TASK, TASK + "-open"):
            dest = contracts / name
            dest.mkdir()
            spec = read(PUBLIC / name / "contract.json")
            spec["splits"]["valid"] = meta["valid"]
            (dest / "contract.json").write_bytes(enc(spec))
        (contracts / "six-domain-baseline-results.csv").write_text(
            "task_id,split,participants,responses,cognitive_responses,chance_nll,base_rate_nll,cognitive_nll\n"
            + "".join(f"{TASK},{s},1,2,2,0.69,0.70,0.70\n" for s in ("holdout", "valid"))
        )
        with (contracts / "six-domain-selection.csv").open() as stream:
            index = [row["task_id"] for row in csv.DictReader(stream)].index(TASK)
        fit_box = root / f"fit-box-{index}"
        for box in (root / "predict-box", fit_box):
            shutil.copytree(lib, box, copy_function=os.link)
        fit_box.chmod(0o755)
        fit = fit_box / "fit.jsonl"
        shutil.copyfile(splits / TASK / "fit.jsonl", fit)
        fit.chmod(0o444)
        fit_box.chmod(0o555)
        yield Path(tmp)
