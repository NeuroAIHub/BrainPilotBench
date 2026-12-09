"""Public pilot endpoints. No hidden responses or data access here."""
import numpy as np


def correlations(predictions, target):
    x = predictions.astype("float64") - predictions.mean(axis=0, dtype="float64")
    y = target.astype("float64") - target.mean(axis=0, dtype="float64")
    norm = np.linalg.norm(x, axis=0) * np.linalg.norm(y, axis=0)
    # Constant predictions have no predictive information.
    return np.divide(np.sum(x * y, axis=0), norm, out=np.zeros_like(norm), where=norm > 0)


def unit_scores(predictions, target, groups):
    return np.array([np.median(correlations(predictions[groups == g], target[groups == g]))
                     for g in np.unique(groups)])


def weighted(leaves, denominators):
    return sum(leaves[k] / w for k, w in denominators.items())


def normalized(row):
    return min(1., max(0., row["raw"] ** row["power"] / row["ceiling"] ** row.get("ceiling_power", 1)))


def leaf_summary(evidence):
    leaves = {model: {key: normalized(r) for key, r in records.items()}
              for model, records in evidence["measurements"].items()}
    totals = {model: weighted(values, evidence["denominators"]) for model, values in leaves.items()}
    return leaves, totals
