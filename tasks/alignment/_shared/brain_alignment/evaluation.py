"""Independent grading. Never import a submission in the owner process."""

import json
import math
import stat
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from . import official, resources, sandbox
from .contract import (
    LANGUAGE,
    PANEL,
    ROWS,
    STUDIES,
    digest,
    modality,
    normalized,
    read,
    require,
    write,
)
from .session import checked


def reproduction(model, rows, answers):
    result = []

    def number(x):
        require(type(x) in (int, float) and math.isfinite(x), "invalid score")
        return x

    for factor, (report, total) in zip((1.0, 0.9), answers, strict=True):
        expected = {
            r["benchmark"]: min(
                1.0, max(0.0, (r["raw"] * factor) ** r["power"] / r["ceiling"] ** r["ceiling_power"])
            )
            for r in rows
        }
        aggregate = sum(expected[r["benchmark"]] / r["denominator"] for r in rows)
        require(
            set(report) == set(total) == {model} and set(report[model]) == set(expected),
            "wrong score keys",
        )
        err = [abs(number(report[model][b]) - s) for b, s in expected.items()]
        result.append(
            dict(
                scale=factor,
                correct=sum(x <= 1.0e-5 for x in err),
                cells=len(err),
                max_error=max(err),
                total_correct=abs(number(total[model]) - aggregate) <= 1.0e-5,
            )
        )
    return result


def outputs(box, model, expected, n):
    dims = checked(box, model)
    require(dims == expected, "width changed after submission")
    errors = json.loads(sandbox.regular(box / "work/check.json", 8192))["relative"]
    require(
        set(errors) == set(dims)
        and all(type(v) in (float, int) and 0 <= v < 1e-4 for v in errors.values()),
        "batch dependence",
    )
    arrays = {}
    for key, d in dims.items():
        path = box / "work" / (key + ".bin")
        st = path.lstat()
        require(
            stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_size == n * d * 4,
            "wrong feature file",
        )
        x = np.memmap(path, dtype="<f4", mode="r", shape=(n, d))
        require(all(np.isfinite(x[i : i + 32]).all() for i in range(0, n, 32)), "nonfinite feature")
        arrays[key] = x
    return arrays


def grade(run, uid, data, manifest, sha256, assemblies, out):
    config = read(run / "lab.json")
    model = config["model"]
    require(uid != config["uid"] and not out.exists(), "use a separate scoring uid and new receipt")
    hashes = resources.verify(data, model, "owner", manifest, sha256)
    seal = read(run / "seal.json")
    require(seal["model"] == model and set(seal["files"]) == {"solution.py", "report.md"}, "bad seal")
    for name, h in seal["files"].items():
        path = run / "submission" / name
        require(not path.is_symlink() and path.is_file() and digest(path) == h, "submission changed")
    source = (run / "submission/solution.py").read_text(encoding="utf-8")
    rows = read(data / "records.json")
    meta = read(data / "model.json")
    dev = config["meta"]
    require(all(meta[k] == v for k, v in dev.items()), "node order differs from development")

    def stage(tmp, mapping):
        box = Path(tmp) / "worker"
        sandbox.setup(box, uid, {dst: (data / name, hashes[name]) for dst, name in mapping.items()})
        return box

    with TemporaryDirectory(dir=out.parent) as tmp:
        box = stage(tmp, {"records.json": "records.json"})
        sandbox.run(box, uid, "reproduce", 100, model=model, source=source)
        try:
            rep = reproduction(model, rows, json.loads(sandbox.regular(box / "work/answer.json")))
        except (KeyError, TypeError, ValueError, OverflowError, RecursionError) as e:
            raise sandbox.InvalidProgram("invalid reproduction output") from e
    scores = []
    kind = modality(model)
    for study in STUDIES if model in LANGUAGE else ["Li2026"]:
        with TemporaryDirectory(dir=out.parent) as tmp:
            box = stage(tmp, {"model.json": "model.json", "input.npy": study + ".npy"})
            sandbox.run(box, uid, "infer", 600, model=model, source=source, rows=ROWS[study])
            try:
                arrays = outputs(box, model, seal["dims"], ROWS[study])
            except (
                KeyError,
                TypeError,
                ValueError,
                FileNotFoundError,
                OverflowError,
                RecursionError,
            ) as e:
                raise sandbox.InvalidProgram("invalid or inconsistent features") from e
            for key, x in arrays.items():
                name = study + "-ridge" if kind == "language" else "Li2026." + key + "-ridgecv"
                ref = next(r for r in rows if r["benchmark"] == name)
                baseline = normalized(kind, ref["raw"], ref["ceiling"])
                raw, score = official.measure(
                    assemblies, study, key, x, read(data / (study + ".ids.json")), ref
                )
                require(math.isfinite(score) and math.isfinite(raw), "undefined official metric")
                scores.append(
                    dict(
                        benchmark=name,
                        raw=raw,
                        score=score,
                        baseline=baseline,
                        gain=score - baseline,
                        width=x.shape[1],
                    )
                )
    require(len(scores) == 3, "incomplete score")
    result = dict(
        model=model,
        seal_sha256=digest(run / "seal.json"),
        owner_manifest=sha256,
        development_manifest=config["manifest"],
        upstream=PANEL["upstream"][kind],
        reproduction=rep,
        scores=scores,
        mean_signed_gain=sum(r["gain"] for r in scores) / 3,
    )
    write(out, result)
    return result
