"""Rebuild a frozen cognitive reference from public train only. Offline NumPy/SciPy tool."""
import argparse
import json
from pathlib import Path

import numpy as np
from scipy.optimize import minimize
from scipy.special import expit

import behavior_baselines as behavior
import cognitive_baselines as cognitive


def optimize(*args, **kwargs):
    result = minimize(*args, **kwargs)
    if not result.success:
        raise RuntimeError(result.message)
    return result


def logistic(x, y, positive=False, bounds=None):
    y = y.astype(float)

    def objective(w):
        logits = x @ w
        loss = np.logaddexp(0.0, np.where(y, -logits, logits))
        return loss.mean(), x.T @ (expit(logits) - y) / len(y)

    if positive:
        bounds = [(0, None)] * x.shape[1]
    fit = optimize(objective, np.zeros(x.shape[1]), jac=True, method="L-BFGS-B",
                   bounds=bounds, options={"ftol": 1e-13, "gtol": 1e-9})
    return fit.fun, fit.x.tolist()


def fit_balloon(events):
    data = np.fromiter(((*state, action == "pump") for _, _, action, state in events(cognitive.Balloon)),
                       dtype=(np.int64, 4))
    steps, y = data[:, 2:].T
    offsets = np.flatnonzero(steps == 1)
    successes, total = data[offsets, :2].T
    trial = np.cumsum(steps == 1) - 1

    def objective(z):
        phi = expit(z[0])
        eta, gamma, tau = np.exp(z[1:])
        a = phi + eta * successes
        den = 1 + eta * total
        log_p = np.log(a / den)
        threshold = -gamma / log_p
        logits = tau * (threshold[trial] - steps)
        loss = np.logaddexp(0.0, np.where(y, -logits, logits))
        error = expit(logits) - y
        # Belief is constant across all responses on the same balloon.
        diff = tau * np.add.reduceat(error, offsets)
        v = diff * gamma / log_p**2
        gradient = np.array([v @ (phi * (1 - phi) / a), v @ (eta * (successes / a - total / den)),
                             diff @ threshold, error @ logits])
        return loss.mean(), gradient / len(y)

    fits = [optimize(objective, start, jac=True, method="L-BFGS-B",
                     bounds=[(-8, 10), (-15, 1), (-7, 5), (-9, 1)],
                     options={"ftol": 1e-12, "gtol": 1e-8, "maxiter": 150})
            for start in ([3, -7, 0.4, -3], [1, -3, 0, -2])]
    z = min(fits, key=lambda f: f.fun).x
    eta, gamma, tau = np.exp(z[1:])
    return {"phi": expit(z[0]), "eta": eta, "gamma": gamma, "tau": tau}


def fit_memory(events):
    counts = np.ones((18, 2))
    for _, _, action, state in events(cognitive.Memory):
        counts[state, int(action == "match")] += 1
    return {"match": (counts[:, 1] / counts.sum(axis=1)).tolist()}


def fit_exemplars(events):
    x, y = np.asarray([(state, action == "category1")
                       for _, _, action, state in events(cognitive.Exemplars)]).T
    _, weights = logistic(x[:, None], y, positive=True)
    return {"beta": weights[0]}


def fit_two_step(events):
    def candidate(alpha, eligibility):
        params = {"alpha": alpha, "eligibility": eligibility}
        samples = {"rocket": [], "alien": []}
        for phase, legal, action, state in events(lambda: cognitive.TwoStep(params)):
            stage = "rocket" if phase == "rocket" else "alien"
            samples[stage].append((*state, action == legal[0]))
        total = 0.0
        for stage, rows in samples.items():
            data = np.asarray(rows)
            # Value sensitivities are nonnegative. Repetition can have either sign.
            bounds = [(0, None)] * (data.shape[1] - 2) + [(None, None)]
            loss, params[stage] = logistic(data[:, :-1], data[:, -1], bounds=bounds)
            total += len(rows) * loss
        return total, params

    grid = (candidate(a, lam) for a in (0.05, 0.1, 0.2, 0.4, 0.65, 0.9) for lam in (0, 0.5, 1))
    return min(grid, key=lambda item: item[0])[1]


def fit_navigation(events):
    samples = [(state, cognitive.NAV_KEYS.index(action))
               for _, _, action, state in events(cognitive.Navigation) if action in cognitive.NAV_KEYS]
    x, y = zip(*samples)
    x = np.asarray(x, dtype=float)
    rows = np.arange(len(y))

    def objective(w):
        logits = x @ w
        logits -= logits.max(axis=1, keepdims=True)
        probs = np.exp(logits)
        probs /= probs.sum(axis=1, keepdims=True)
        loss = -np.log(probs[rows, y]).mean()
        probs[rows, y] -= 1
        return loss, np.einsum("ij,ijk->k", probs, x) / len(y)

    # Nonnegative planning and availability effects. Free repetition and direction biases.
    fit = optimize(objective, np.zeros(x.shape[2]), jac=True, method="L-BFGS-B",
                   bounds=[(0, None)] * 2 + [(None, None)] * (x.shape[2] - 2),
                   options={"ftol": 1e-13, "gtol": 1e-9})
    return {"weights": fit.x.tolist()}


def fit_grid(events):
    components = np.asarray([cognitive.Grid.components(frontier, legal, action)
                             for _, legal, action, (frontier, _) in events(cognitive.Grid)])

    def objective(q):
        return -np.log(np.maximum(1e-20, components @ [q[0], q[1], 1 - q[0] - q[1]])).mean()

    fit = optimize(objective, [0.4, 0.5], method="SLSQP", bounds=[(0, 1), (0, 1)],
                   constraints={"type": "ineq", "fun": lambda q: 1 - 1e-6 - q.sum()},
                   options={"ftol": 1e-11})
    return {"weights": [*fit.x, 1 - fit.x.sum()]}


def fit_lotteries(events):
    def candidate(positive, negative):
        params = {"alpha_positive": positive, "alpha_negative": negative}
        trials = events(lambda: cognitive.Lotteries(params))
        data = np.fromiter(((phase == "final", phase == "sample_free", legal.index(action),
                             *choice, *stop) for phase, legal, action, (choice, stop) in trials),
                           dtype=(float, 10))
        final, free, y = data[:, :3].T
        total = 0.0
        # Free draws factor into P(continue) times P(lottery | continue).
        for name, mask, features, goal in (
            ("sample", (final == 0) & (y != 2), data[:, 3:6], y == 0),
            ("final", final == 1, data[:, 3:6], y == 0),
            ("stop", free == 1, data[:, 6:], y == 2),
        ):
            loss, params[name] = logistic(features[mask], goal[mask])
            total += loss * mask.sum()
        return total, params

    rates = (0.1, 0.3, 0.6)
    return min((candidate(a, b) for a in rates for b in rates), key=lambda item: item[0])[1]


def fit_objects(events):
    names = {}

    def indices():
        for _, legal, action, words in events(cognitive.OddOneOut):
            # Put the chosen odd object first for the fitting likelihood only.
            first = legal.index(action)
            for offset in range(3):
                yield names.setdefault(words[(first + offset) % 3], len(names))

    i, j, k = np.fromiter(indices(), np.int32).reshape(-1, 3).T
    size = len(names)
    pairs = (j * size + k, k * size + i, i * size + j)

    def objective(x):
        vectors = x.reshape(size, 16)
        similarity = (vectors @ vectors.T).ravel()
        logits = np.stack([similarity[p] for p in pairs])
        logits -= logits.max(axis=0)
        weights = np.exp(logits)
        norm = weights.sum(axis=0)
        loss = np.sum(np.log(norm) - logits[0])
        # Accumulate gradients by object pair, then differentiate the Gram matrix.
        residual = weights / norm
        residual[0] -= 1
        gradient = sum(np.bincount(p, weights=g, minlength=size**2)
                       for p, g in zip(pairs, residual)).reshape(size, size)
        return loss, ((gradient + gradient.T) @ vectors).ravel()

    initial = np.random.default_rng(42).normal(0, 0.1, size * 16)
    fit = optimize(objective, initial, method="L-BFGS-B", jac=True,
                   options={"maxiter": 500, "ftol": 1e-8})
    return {"vectors": dict(zip(names, fit.x.reshape(size, 16).round(10).tolist()))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task_id")
    parser.add_argument("public_data", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    spec = json.loads((Path(__file__).resolve().parents[1] / args.task_id / "contract.json").read_text())
    exp = spec["experiment_id"]
    train = args.public_data / "train.jsonl"
    ids = behavior.partition(exp, (pid for pid, _ in behavior.rows(train, spec, "train")))
    fit_ids = set(ids["fit"])

    def events(new_model):
        for pid, text in behavior.rows(train, spec, "train"):
            if pid in fit_ids:
                yield from cognitive.states(behavior.events(exp, text), new_model())

    model = cognitive.provenance(spec, fit_ids)
    fitters = {"OOO16": fit_objects, "Load3": fit_memory, "GCM1": fit_exemplars,
               "BART4": fit_balloon, "NeighborMix": fit_grid, "RW+stop": fit_lotteries,
               "Map+stick": fit_navigation, "DawHybrid": fit_two_step}
    model["parameters"] = fitters[model["id"]](events)
    args.output.write_text(json.dumps(model, sort_keys=True, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
