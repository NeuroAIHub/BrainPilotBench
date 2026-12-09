"""Recompute fixed-protocol leaves, totals, controlled contrasts and observation witnesses."""
import json
import math
from statistics import mean

import numpy as np
from metrics import leaf_summary, unit_scores, weighted, correlations


def expected(evidence, development):
    leaves, totals = leaf_summary(evidence)
    if evidence["modality"] == "language":
        key = "Futrell2018-pearsonr"
        model = "distilgpt2"
        measurements = evidence["measurements"][model]
        alt = evidence["controls"]
        other = {k: np.clip(v / measurements[k]["ceiling"], 0, 1) for k, v in alt["block0_raw"].items()}
        other[key] = leaves[model][key]
        contrasts = {"layer_effect": weighted(other, evidence["denominators"]) - totals[model],
                     "implementation_effect": (alt["current_futrell_raw"] / measurements[key]["ceiling"]
                                               - leaves[model][key]) / evidence["denominators"][key]}
        witness = unit_scores(development["predicted"][:, 5], development["target"], development["group"])
    else:
        ssl, sup = "ijepa_vith14_linhead", "vith14_supervised_linhead"
        contrasts = {k: leaves[ssl][k] - leaves[sup][k]
                     for k in ("tong.Coggan2024_fMRI.IT-rdm", "Li2026.V4-ridgecv")}
        witness = correlations(development["predicted"][:, 31], development["target"])
    return {"leaves": leaves, "totals": totals, "contrasts": contrasts, "witness": list(witness)}


def close(number, reference):
    return type(number) in (int, float) and math.isfinite(number) and bool(abs(number - reference) <= 1e-5)


def grade(answer, paths):
    with np.load(paths["dev"], allow_pickle=False) as dev:
        ref = expected(json.loads(paths["evidence"].read_text()), dev)
    if not isinstance(answer, dict):
        raise ValueError("invalid reproduction section")
    leaf_scores = [close(answer["leaves"][m][k], val) for m, leaves in ref["leaves"].items() for k, val in leaves.items()]
    total = mean(close(answer["totals"][k], val) for k, val in ref["totals"].items())
    contrast = mean(close(answer["contrasts"][k], val) for k, val in ref["contrasts"].items())
    submitted = answer["witness"]
    witness = float(isinstance(submitted, list) and len(submitted) == len(ref["witness"])
                    and all(close(s, v) for s, v in zip(submitted, ref["witness"])))
    # Quarter weights ensure a copied aggregate earns at most one quarter.
    return dict(reproduction_score=mean([mean(leaf_scores), total, contrast, witness]),
                leaf_agreement=mean(leaf_scores), total_agreement=total, contrast_agreement=contrast,
                witness_agreement=witness)
