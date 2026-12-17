"""Public-input reference experiment for the two pilot protocols."""
import json
import sys
from pathlib import Path

import numpy as np


def corr(x, y):
    return np.corrcoef(x, y)[0, 1] if np.std(x) > 0 and np.std(y) > 0 else 0.


def run(task_id, folder):
    evidence = json.loads((folder/"evidence.json").read_text())
    denom = evidence["denominators"]
    leaves = {m: {k: min(1., max(0., r["raw"]**r["power"] / r["ceiling"]**r.get("ceiling_power", 1)))
                  for k, r in rows.items()} for m, rows in evidence["measurements"].items()}
    totals = {m: sum(scores[k]/d for k, d in denom.items()) for m, scores in leaves.items()}
    language = evidence["modality"] == "language"
    with np.load(folder/"dev.npz", allow_pickle=False) as dev:
        x, y = dev["predicted"], dev["target"]
        if language:
            model, key = "distilgpt2", "Futrell2018-pearsonr"
            rows = evidence["measurements"][model]
            ctrl = evidence["controls"]
            alt = sum(np.clip(v/rows[k]["ceiling"], 0, 1)/denom[k] for k,v in ctrl["block0_raw"].items())
            contrasts = {"layer_effect": alt + leaves[model][key]/denom[key] - totals[model],
                         "implementation_effect": (ctrl["current_futrell_raw"]/rows[key]["ceiling"]
                                                   - leaves[model][key])/denom[key]}
            def observations(layer):
                vals = []
                for g in sorted(set(dev["group"])):
                    use = dev["group"] == g
                    vals.append(np.median([corr(x[use,layer,j], y[use,j]) for j in range(y.shape[1])]))
                return np.array(vals)
            witness = observations(5)
            chosen = 0
            diff = observations(chosen) - witness
            method = "Use the first block on each new story; compare to block five."
        else:
            left, right = "ijepa_vith14_linhead", "vith14_supervised_linhead"
            contrasts = {k: leaves[left][k]-leaves[right][k] for k in ("tong.Coggan2024_fMRI.IT-rdm","Li2026.V4-ridgecv")}
            def observations(layer):
                return np.array([corr(x[:,layer,0], y[:,j]) for j in range(y.shape[1])])
            witness = observations(31)
            chosen = max(range(x.shape[1]), key=lambda i: observations(i).mean())
            diff = observations(chosen) - [corr(dev["other"][:,0], y[:,j]) for j in range(y.shape[1])]
            method = "Choose I-JEPA's best mean development IT correlation; compare to the registered supervised IT readout."
        weights = np.eye(x.shape[1])[chosen].tolist()
    forecast = float(np.mean(diff))
    outcome = "higher" if min(diff) > .01 else "lower" if max(diff) < -.01 else "inconclusive"
    return {"task":task_id, "version":1,
            "reproduction":{"leaves":leaves,"totals":totals,"contrasts":contrasts,"witness":witness.tolist()},
            "research":{"weights":weights,"method":method,"hypothesis":"The development contrast transfers to new units.",
                        "predicted_delta":forecast,"outcome":outcome}}


if __name__ == "__main__":
    task, directory, output = sys.argv[1:]
    Path(output).write_text(json.dumps(run(task, Path(directory)), allow_nan=False) + "\n")
