"""Development functions mounted in the research process only."""

import json
from pathlib import Path

import numpy as np


def environment(model, index, data=Path("/data")):
    def load(name):
        return np.load(data / (name + ".npy"), mmap_mode="r", allow_pickle=False)

    if index is None:

        def load_dev():
            x = load("states")
            return (
                [np.ascontiguousarray(x[:, j]) for j in range(x.shape[1])],
                json.loads((data / "model.json").read_bytes()),
                load("y"),
                load("groups"),
            )

        return dict(np=np, load_dev=load_dev, dev_score=dev_score)

    def visual(i, study="coggan"):
        if i != index or study not in ("coggan", "bracci"):
            raise ValueError("unavailable development inputs")
        meta = json.loads((data / f"model{i}.json").read_bytes())
        if meta["model"] != model:
            raise ValueError("model mismatch")
        layers = []
        for j in range(len(meta["names"])):
            key = f"-{i}-{j}"
            if study == "coggan":
                layers.append(np.concatenate([load("dev" + key), load("primary" + key)]))
            else:
                layers.append(load("transfer" + key))
        targets = {
            r: load(study + "-" + r) for r in (["V2", "V4", "IT"] if study == "coggan" else ["IT"])
        }
        return layers, meta, targets

    return dict(np=np, load_dev=visual, similarity=similarity, rsa=rsa)


def dev_score(x, y, groups, penalty=0.1):
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    assert x.ndim == 2 and len(x) == len(y) == len(groups)
    k = x @ x.T
    scores = []
    for hold in np.array_split(np.unique(groups), 6):
        test = np.isin(groups, hold)
        train = ~test
        a = k[train][:, train]
        b = k[test][:, train]
        row = a.mean(axis=0)
        mu = row.mean()
        a = a - row[:, None] - row[None, :] + mu
        b = b - b.mean(1, keepdims=True) - row[None, :] + mu
        a.flat[:: len(a) + 1] += max(1.0e-12, penalty * np.trace(a) / len(a))
        pred = np.linalg.solve(a, b.T).T @ (y[train] - y[train].mean(0))
        pred -= pred.mean(0)
        ref = y[test] - y[test].mean(0)
        r = (pred * ref).sum(0) / (np.linalg.norm(pred, axis=0) * np.linalg.norm(ref, axis=0) + 1.0e-8)
        scores.append(float(np.median(r)))
    return float(np.mean(scores))


def similarity(x):
    a = np.asarray(x, dtype=np.float64).reshape(len(x), -1)
    g = a @ a.T - np.outer(a.mean(1), a.mean(1)) * a.shape[1]
    s = np.maximum(np.diag(g), 1.0e-14) ** (-0.5)
    return g * s[:, None] * s[None, :]


def rsa(x, target):
    ij = np.triu_indices(len(x), 1)
    predicted = similarity(x)[ij]
    return float(np.mean([np.corrcoef(predicted, y[ij])[0, 1] for y in target.transpose(2, 0, 1)]))
