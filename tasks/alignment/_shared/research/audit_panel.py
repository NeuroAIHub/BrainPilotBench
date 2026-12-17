"""Audit published leaf scores against the local archive. Leave unmatched cells pending."""
import argparse
import json
import math
from fractions import Fraction
from pathlib import Path
from prepare_pilots import PANEL, IDS, read, sha
from metrics import leaf_summary


def protocol_controls(owner, folder, measurement, display, panel):
    records = {}
    for protocol, filename in (("cpu", "cpu-control/baseline.json"), ("futrell_2023", "historical/control.json")):
        path = folder / filename
        if not path.exists():
            continue
        control = read(path)
        if any(control[k] != measurement[k] for k in ("model", "benchmark", "version", "submission_id", "checkpoint")):
            raise ValueError(f"control belongs to a different experiment: {path}")
        if protocol == "cpu":
            if (control["device"] != "cpu" or control["upstream"] != measurement["upstream"]
                    or control["sources"] != measurement["sources"] or not control["observations"]):
                raise ValueError(f"invalid CPU control: {path}")
        else:
            if (control["replay_revision"] != panel["distilgpt2_futrell_release_revision"]
                    or control["source_sha256"] != measurement["source_sha256"]
                    or control["words"] != sum(g["stimuli"] for g in measurement["observations"])
                    or sha(path.parent / "predictions.npz") != control["predictions_sha256"]):
                raise ValueError(f"invalid historical control: {path}")
        value = control["score"]
        if not math.isfinite(value):
            raise ValueError(f"nonfinite control: {path}")
        records[protocol] = {"local": value, "matches_display": abs(value - display) <= 0.000501,
                             "source": str(path.relative_to(owner)), "source_sha256": sha(path)}
        if protocol == "cpu" and (folder / "hook-check.json").is_file():
            probe_path = folder / "hook-check.json"
            probe = read(probe_path)
            if probe["model"] != control["model"] or probe["checkpoint_sha256"] != control["checkpoint"]["sha256"]:
                raise ValueError(f"hook probe belongs to a different checkpoint: {probe_path}")
            records[protocol]["hook_check"] = {"source": str(probe_path.relative_to(owner)), "sha256": sha(probe_path),
                                               "layer": probe["layer"], "cpu": probe["cpu"], "cuda": probe["cuda"],
                                               "snapshot_cross_device_max_abs": probe["snapshot_cross_device_max_abs"]}
    return records


def audit(owner):
    panel = read(PANEL)
    panel_hash = sha(PANEL)
    weights = read(PANEL.with_name("model-lock-v1.json"))
    if weights["panel_sha256"] != panel_hash:
        raise ValueError("weight lock belongs to a different comparison panel")
    rows = []
    totals = {}
    all_totals = {}
    control_totals = {}
    for domain, config in panel["modalities"].items():
        published = owner / "artifacts/brainpilotbench-research-v1" / IDS[domain] / "evidence.json"
        local, _ = leaf_summary(read(published))
        for model in config["models"]:
            name = model["model"]
            scores = {}
            measured_leaves = {}
            alternatives = {}
            for bench in config["benchmarks"]:
                key = bench["id"]
                shown = float(model["displayed_leaves"][key])
                row = dict(model=name, benchmark=key, version=bench["version"], displayed=shown)
                if name in local:
                    path = published
                    measured = local[name][key]
                elif name in ("opt-6.7b", "mistral-7b"):
                    if key.startswith("Pereira2018."):
                        size = key.split(".")[1][:3]
                        path = owner / f"artifacts/fp32/{name}-pereira{size}/score-layer-31.json"
                    else:
                        path = owner / "artifacts/activation-run-20261202" / name / key / "baseline.json"
                    data = read(path)
                    if (data["model"], data["benchmark"]) != (name, key):
                        raise ValueError("wrong fixed-reference measurement")
                    measured = data["score"]
                else:
                    path = owner / "artifacts/panel-replay-v1" / name / key / "baseline.json"
                    if not path.exists():
                        rows.append(dict(**row, status="awaiting_local_replay"))
                        continue
                    data = read(path)
                    if (data["model"], data["submission_id"], data["benchmark"], data["version"]) != (
                            name, model["submission_id"], key, bench["version"]):
                        raise ValueError(f"wrong submission or benchmark version in {path}")
                    checkpoint = weights["models"][name]
                    if "files_sha256" in checkpoint:
                        expected = {"sha256": next(v for k,v in checkpoint["files_sha256"].items() if k.endswith(".safetensors"))}
                    else:
                        algorithm = "sha256" if "sha256" in checkpoint else "sha1"
                        expected = {algorithm:checkpoint[algorithm]}
                    if (data["checkpoint"] != expected or data["upstream"] != panel["upstream"][domain]
                            or data["panel_sha256"] != panel_hash or not data["observations"]):
                        raise ValueError(f"inconsistent replay evidence in {path}")
                    for group in data["observations"]:
                        if not group["stimuli"] or not group["shape"]:
                            raise ValueError(f"missing presentations in {path}")
                        if "file" in group and sha(path.parent / group["file"]) != group["sha256"]:
                            raise ValueError(f"changed activation file in {path}")
                    measured = data["score"]
                    controls = protocol_controls(owner, path.parent, data, shown, panel)
                    if controls:
                        row["protocol_controls"] = controls
                    for protocol, control in controls.items():
                        alternatives.setdefault(protocol, {})[key] = control["local"]
                if not math.isfinite(measured):
                    raise ValueError(f"nonfinite measurement in {path}")
                matches = abs(measured - shown) <= 0.000501
                measured_leaves[key] = measured
                rows.append(dict(**row, status="verified" if matches else "score_mismatch", local=measured, source=str(path.relative_to(owner)),
                                 source_sha256=sha(path)))
                if matches:
                    scores[key] = measured
            def total(leaves):
                return sum(leaves[b["id"]] * float(Fraction(b["weight"])) for b in config["benchmarks"])
            if len(measured_leaves) == len(config["benchmarks"]):
                all_totals[name] = total(measured_leaves)
                if alternatives:
                    control_totals[name] = {label: total({**measured_leaves, **changes})
                                            for label, changes in alternatives.items()}
            if len(scores) == len(config["benchmarks"]):
                totals[name] = total(scores)
    return {"panel_sha256": panel_hash, "weighted_local_totals": totals, "weighted_measured_totals": all_totals,
            "weighted_protocol_control_totals": control_totals, "cells": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("owner", type=Path)
    args = parser.parse_args()
    print(json.dumps(audit(args.owner), indent=2, allow_nan=False))
