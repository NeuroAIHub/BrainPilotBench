"""Build agent materials and owner truth from checksum-bound experiment records."""
import argparse
import hashlib
import json
import shutil
import tempfile
from pathlib import Path

import h5py
import numpy as np
from metrics import leaf_summary

ROOT = Path(__file__).resolve().parents[2]
PANEL = ROOT / "panel-v1.json"
MODELS = ["ijepa_vith14_linhead", "vith14_supervised_linhead"]
IDS = {"language": "brainscore-research-distilgpt2", "vision": "brainscore-research-vith14"}


def read(path):
    return json.loads(path.read_bytes())


def write(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def vision_arrays(owner, dest):
    fp = owner / "artifacts/fp32"
    with h5py.File(owner / ".cache/benchmark-data/assy_tong_Coggan2024_fMRI.nc") as f:
        mask = f["region"].asstr()[:] == "IT"
        ids = f["stimulus_id"].asstr()[:].tolist()
        subjects = f["subject"].asstr()[:][mask]
        pairs = np.triu_indices(len(ids), 1)
        target = f["data"][:][:, :, mask][pairs]
    split = read(fp / "vision-subject-split.json")
    if set(split["development"]) & set(split["holdout"]) or set(subjects) != set(sum(split.values(), [])):
        raise ValueError("invalid subject split")
    matrices = []
    for model in MODELS:
        folder = fp / (model + "-coggan24")
        if [r["stimulus_id"] for r in read(folder / "stimuli.json")] != ids:
            raise ValueError("vision stimulus order mismatch")
        matrices.append(np.load(folder / "rsm.npy")[:, pairs[0], pairs[1]].T)
    for name, group in (("dev", split["development"]), ("test", split["holdout"])):
        # One RSM prediction per image pair; comparisons share this prediction across subjects.
        y = target[:, [list(subjects).index(s) for s in group]]
        np.savez_compressed(dest / (name + ".npz"), predicted=matrices[0][:, :, None],
                            other=matrices[1][:, 31, None], target=y, subjects=group,
                            stimulus_id=[f"{ids[a]}|{ids[b]}" for a, b in zip(*pairs)])


def prepare(owner, experiment, blank, domain, out):
    panel = read(PANEL)["modalities"][domain]
    models = ["distilgpt2"] if domain == "language" else MODELS
    dest = out / IDS[domain]
    dest.mkdir(parents=True, exist_ok=True)
    denominators = {b["id"]: int(b["weight"].split("/")[1]) for b in panel["benchmarks"]}
    evidence = dict(modality=domain, denominators=denominators, measurements={})
    sources = {}
    def record(p):
        sources[str(p)] = sha(p)
        return read(p)
    if domain == "language":
        readings = record(experiment / "evaluator/blind-run-01/measurements.json")
        ceilings = record(experiment / "inputs/ceilings.json")
        old = record(experiment / "evaluator/historical/result.json")
        if old["revision"] != read(PANEL)["distilgpt2_futrell_release_revision"]:
            raise ValueError("unexpected Futrell revision")
        for role in ["dev", "test"]:
            shutil.copyfile(blank / (role + ".npz"), dest / (role + ".npz"))
        key = "Futrell2018-pearsonr"
        evidence["measurements"][models[0]] = {
            k: dict(raw=old["raw"] if k == key else v["transformer.h.5"]["raw"],
                    ceiling=ceilings[k], power=1) for k, v in readings.items()}
        evidence["controls"] = {"current_futrell_raw": readings[key]["behavior"]["raw"],
                                "block0_raw": {k: readings[k]["transformer.h.0"]["raw"] for k in readings if k != key}}
        probe_files = [experiment / "inputs/data/assy_Blank2014_fROI.nc",
                       *sorted((experiment / "inputs/distilgpt2").glob("*"))]
        sources.update({str(p): sha(p) for p in probe_files if p.is_file()})
    else:
        vision_arrays(owner, dest)
        fp = owner / "artifacts/fp32"
        for model in models:
            folder = fp / (model + "-coggan24")
            for p in [folder/"rsm.npy", folder/"stimuli.json", fp/"vision-subject-split.json",
                      owner/".cache/benchmark-data/assy_tong_Coggan2024_fMRI.nc"]:
                sources[str(p)] = sha(p)
            coggan = record(folder / "scores.json")
            rows = {}
            for key in denominators:
                if key.startswith("tong.Coggan"):
                    roi = key.split(".")[-1].split("-")[0]
                    row, = [r for r in coggan if r["region"] == roi and r["split"] == "all"]
                else:
                    row = record(owner / "artifacts/activation-run-20261202" / model / key / "baseline.json")
                    if (row["benchmark"], row["model"]) != (key, model):
                        raise ValueError("benchmark/model mismatch")
                power = 2 if key.startswith(("tong.Coggan", "Li2026")) else 1
                rows[key] = dict(raw=row["raw"], ceiling=row["ceiling"], power=power,
                                 ceiling_power=2 if key.startswith("tong.Coggan") else 1)
            evidence["measurements"][model] = rows
    leaves, _ = leaf_summary(evidence)
    for model, leaf in leaves.items():
        expected, = [m for m in panel["models"] if m["model"] == model]
        for k, v in leaf.items():
            if abs(v - float(expected["displayed_leaves"][k])) > 0.000501:
                raise ValueError(f"{model} {k}: {v} differs from frozen website value")
    write(dest / "evidence.json", evidence)
    with np.load(dest / "test.npz", allow_pickle=False) as arrays:
        # Public challenge presents only model predictions/features and input IDs.
        np.savez_compressed(dest / "challenge.npz", **{k: arrays[k] for k in ("predicted", "stimulus_id")})
    # These source IDs are the original release paths, even when replayed on a different host.
    stable = {}
    for name, digest in sources.items():
        path = Path(name)
        base, prefix = (experiment, "/root/bpb-test") if domain == "language" else (owner, "/root/brainscore-activation-prep")
        stable[str(Path(prefix) / path.relative_to(base))] = digest
    write(dest / "provenance.json", {"panel_sha256": sha(PANEL), "sources": stable})


def verify(folder):
    entries = read(ROOT / folder.name / "data.lock")["datasets"]
    for row in entries:
        path = folder / Path(row["uri"]).name
        if path.stat().st_size != row["bytes"] or sha(path) != row["sha256"]:
            raise ValueError(f"release checksum mismatch: {path}")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for arg in ["owner", "experiment", "blank", "output"]:
        p.add_argument(arg, type=Path)
    a = p.parse_args()
    a.output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=a.output) as scratch:
        for domain, ident in IDS.items():
            prepare(a.owner, a.experiment, a.blank, domain, Path(scratch))
            verify(Path(scratch) / ident)
        for ident in IDS.values():
            dest = a.output / ident
            if not dest.exists():
                try:
                    (Path(scratch) / ident).rename(dest)
                except OSError:
                    if not dest.is_dir():
                        raise
            verify(dest)
            print(dest)
