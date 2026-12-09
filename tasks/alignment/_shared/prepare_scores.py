"""Build a private 32-layer score table from the version-locked FP32 export."""
import argparse
import hashlib
import json
import math
import os
import tempfile
from pathlib import Path

import numpy as np
from session import LAYERS, lock_digest, read_contract


def load_inputs(task, root):
    files = {}
    for row in json.loads((task / "data.lock").read_text())["datasets"]:
        path = root / row["uri"].removeprefix("local://")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if path.stat().st_size != row["bytes"] or digest != row["sha256"]:
            raise ValueError(f"input differs from data.lock: {row['name']}")
        files[row["name"]] = path
    return files


def vision_scores(files, contract):
    import h5py
    import xarray as xr
    from brainscore_vision.benchmarks.coggan2024_fMRI import benchmark as coggan
    from brainscore_vision.benchmark_helpers import bound_score

    ids = [r["stimulus_id"] for r in json.loads(files["stimuli"].read_text())]
    matrices = np.load(files["rsms"], allow_pickle=False)
    with h5py.File(files["brain"]) as brain:
        if ids != brain["stimulus_id"].asstr()[:].tolist() or matrices.shape != (LAYERS, 24, 24):
            raise ValueError("Coggan condition indices disagree")
        regions = brain["region"].asstr()[:]
        subjects = brain["subject"].asstr()[:]
        responses = brain["data"][:]
    groups = json.loads(files["split"].read_text())
    if set(groups["development"]) & set(groups["holdout"]):
        raise ValueError("overlapping Coggan subject groups")
    curves = {}
    if "published_all_subject_score" in contract:
        groups["all"] = sorted(set(subjects[regions == contract["target"]]))
        if set(groups["all"]) != set(groups["development"] + groups["holdout"]):
            raise ValueError("split does not cover the official cohort")
    for group, names in groups.items():
        roi = contract["target"]
        mask = (regions == roi) & np.isin(subjects, names)
        if sorted(subjects[mask]) != sorted(names):
            raise ValueError("missing or duplicated subject in " + roi)
        target = xr.DataArray(responses[:, :, mask], dims=("a", "b", "subject"),
                              coords={"subject": subjects[mask], "region": ("subject", regions[mask])})
        ceiling = coggan.get_ceiling(target)
        values = []
        selected = matrices[[contract["official_layer"]]] if group == "all" else matrices
        for matrix in selected:
            raw = coggan.get_score(xr.DataArray(matrix), target)
            value = coggan.ceiler(raw, ceiling)
            bound_score(value)
            values.append(float(value))
        if group == "all":
            if not math.isclose(values[0], contract["published_all_subject_score"], rel_tol=0, abs_tol=0.0005):
                raise ValueError(f"full-cohort fixed layer disagrees with the website: {values[0]}")
        else:
            curves[group] = values
    return curves


def language_scores(files, contract):
    import torch
    from brainscore_core.metrics import Score
    from brainscore_core.supported_data_standards.brainio.assemblies import AssemblyLoader, NeuroidAssembly
    from brainscore_language.metrics.linear_predictivity.metric import ridge_pearsonr
    from brainscore_language.utils.ceiling import ceiling_normalize

    torch.set_num_threads(4)
    assembly = AssemblyLoader(NeuroidAssembly, str(files["brain"])).load()
    curves = {}
    for group, n in (("development", 243), ("holdout", 384)):
        features = np.load(files[f"features-{n}"], mmap_mode="r", allow_pickle=False)
        rows = json.loads(files[f"stimuli-{n}"].read_text())
        target = assembly.sel(experiment=f"{n}sentences").dropna("neuroid")
        ids = [r["stimulus_id"] for r in rows]
        stories = [r["story"] for r in rows]
        expected = dict(zip(target.stimulus_id.values, target.story.values))
        if (features.shape != (n, LAYERS, 4096) or len(set(ids)) != n
                or expected != dict(zip(ids, stories))):
            raise ValueError(f"Pereira {n} stimulus/story indices disagree")
        metric = ridge_pearsonr(crossvalidation_kwargs=dict(split_coord="story", kfold="group",
                                                            random_state=1234))
        ceiling = AssemblyLoader(Score, str(files[f"ceiling-{n}"])).load()
        coords = {"stimulus_id": ("presentation", ids), "story": ("presentation", stories),
                  "neuroid_id": ("neuroid", np.arange(features.shape[-1]))}
        values = []
        for layer in range(LAYERS):
            source = NeuroidAssembly(features[:, layer, :], dims=("presentation", "neuroid"), coords=coords)
            raw = metric(source, target)
            values.append(float(raw if group == "development" else ceiling_normalize(raw, ceiling)))
        curves[group] = values
    return curves


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", type=Path)
    parser.add_argument("source_root", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    contract = read_contract(args.task)
    inputs = load_inputs(args.task, args.source_root)
    curves = (language_scores if contract["modality"] == "language" else vision_scores)(inputs, contract)
    for group in ("development", "holdout"):
        if contract["modality"] == "language":
            n, field = (243, "raw") if group == "development" else (384, "score")
            expected = json.loads(inputs[f"reference-{n}"].read_text())[field]
        elif "reference" in inputs:
            records = json.loads(inputs["reference"].read_text())
            expected, = [r["score"] for r in records
                         if r["region"] == contract["target"] and r["split"] == group
                         and r["layer"] == contract["official_layer"]]
        elif "published_all_subject_score" in contract:
            continue  # vision_scores checked the official all-subject result above
        else:
            raise ValueError("missing fixed-layer reference")
        if not math.isclose(curves[group][contract["official_layer"]], expected, abs_tol=1e-5):
            raise ValueError("fixed layer did not reproduce for " + group)
    data = {"task_id": args.task.name, "data_lock_sha256": lock_digest(args.task), **curves}
    payload = json.dumps(data, allow_nan=False) + "\n"
    if hashlib.sha256(payload.encode()).hexdigest() != contract["score_table_sha256"]:
        raise ValueError("rebuilt table differs from this version's frozen table; check the scientific environment")
    # Publish complete private tables exclusively; interrupted writes cannot be consumed.
    with tempfile.NamedTemporaryFile(dir=args.output.parent, mode="w", delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(payload)
            output.flush()
            os.link(temporary, args.output)
        finally:
            temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
