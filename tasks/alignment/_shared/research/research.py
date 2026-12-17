"""Owner-only paired evaluation of a frozen method or predictions."""
from itertools import combinations
import math

import numpy as np
from metrics import correlations, unit_scores

MARGIN = 0.01


def scores(array, pred, language):
    if language:
        return unit_scores(pred, array["target"], array["group"])
    return correlations(pred, array["target"])


def submitted_prediction(proposal, test):
    features = test["predicted"]
    if ("weights" in proposal) == ("predictions" in proposal):
        raise ValueError("supply exactly one of weights or challenge predictions")
    if "weights" in proposal:
        w = np.asarray(proposal["weights"])
        if (w.dtype.kind not in "iuf" or w.shape != (features.shape[1],) or not np.isfinite(w).all()
                or (w < 0).any() or not np.isclose(w.sum(), 1, atol=1e-8, rtol=0)):
            raise ValueError("weights must form a convex mixture of eligible blocks")
        return np.einsum("plc,l->pc", features, w)
    result = np.asarray(proposal["predictions"])
    if (result.dtype.kind not in "iuf" or result.shape != features[:, 0].shape
            or not np.isfinite(result).all() or np.max(np.abs(result)) > 1e12):
        raise ValueError("invalid challenge prediction matrix")
    return result.astype("float64")


def verdict(lower, upper):
    if lower > MARGIN:
        return "higher"
    if upper < -MARGIN:
        return "lower"
    if lower >= -MARGIN and upper <= MARGIN:
        return "equivalent"
    return "inconclusive"


def grade(proposal, paths, language):
    if not isinstance(proposal.get("hypothesis"), str) or not proposal["hypothesis"].strip():
        raise ValueError("an explicit research hypothesis is required")
    if not isinstance(proposal.get("method"), str) or not proposal["method"].strip():
        raise ValueError("describe the method producing the prediction")
    forecast = proposal["predicted_delta"]
    if type(forecast) not in (float, int) or not math.isfinite(forecast) or abs(forecast) > 2:
        raise ValueError("invalid forecast for a difference of correlations")
    if proposal["outcome"] not in {"higher", "lower", "equivalent", "inconclusive"}:
        raise ValueError("invalid preregistered outcome")
    with np.load(paths["test"], allow_pickle=False) as test, np.load(paths["dev"], allow_pickle=False) as dev:
        x = test["predicted"]
        official = 5 if language else 31
        reference = x[:, official] if language else test["other"]
        prediction = submitted_prediction(proposal, test)
        groups = test["group"] if language else np.zeros(len(reference))
        # A positive affine copy has identical Pearson predictions for every possible target.
        def direction(values):
            x = values.astype("float64") - values.mean(axis=0, dtype="float64")
            norm = np.linalg.norm(x, axis=0)
            return np.divide(x, norm, out=np.zeros_like(x), where=norm > 0)
        if all(np.allclose(direction(prediction[groups == g]), direction(reference[groups == g]),
                           rtol=1e-5, atol=1e-7) for g in np.unique(groups)):
            raise ValueError("the proposed prediction must differ from its own comparator")
        ref_score = scores(test, reference, language)
        method_score = scores(test, prediction, language)
        differences = method_score - ref_score
        # Enumerate the empirical paired cluster bootstrap exactly (3 stories / 4 subjects).
        n = len(differences)
        resamples = np.indices((n,) * n).reshape(n, -1)
        lo, hi = np.quantile(differences[resamples].mean(axis=0), [.025, .975])
        delta = float(differences.mean())
        layers = range(x.shape[1])
        dev_scores = [scores(dev, dev["predicted"][:, i], language).mean() for i in layers]
        test_scores = [scores(test, x[:, i], language).mean() for i in layers]
        def choose(indices):
            return max(indices, key=lambda i: (dev_scores[i], -i))
        grid = np.rint(np.linspace(0, len(layers)-1, 4)).astype(int)
        random_four = np.mean([test_scores[choose(group)] for group in combinations(layers, 4)])
        return {"research_judgment": float(proposal["outcome"] == verdict(lo, hi)),
                "forecast_absolute_error": abs(forecast - delta), "method_score": float(method_score.mean()),
                "paired_gain": delta, "paired_ci_low": float(lo), "paired_ci_high": float(hi),
                "hidden_units": n, "registered_readout": float(test_scores[official]),
                "comparator_score": float(ref_score.mean()), "last_layer": float(test_scores[-1]),
                "grid_four": float(test_scores[choose(grid)]), "random_four_expected": float(random_four)}
