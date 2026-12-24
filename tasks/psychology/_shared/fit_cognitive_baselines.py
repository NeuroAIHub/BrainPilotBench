"""Rebuild a frozen cognitive reference from public train only. Offline fitting tool."""
import argparse
import json
from pathlib import Path

import behavior_baselines as behavior
import cognitive_baselines as cognitive


def optimize(*args, **kwargs):
    from scipy.optimize import minimize
    result = minimize(*args, **kwargs)
    if not result.success:
        raise RuntimeError(result.message)
    return result


def fit_navigation(events):
    import numpy as np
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
    import numpy as np
    components = np.asarray([cognitive.Grid.components(frontier, legal, action)
                             for _, legal, action, (frontier, _) in events(cognitive.Grid)])

    def objective(q):
        return -np.log(np.maximum(1e-20, components @ [q[0], q[1], 1 - q[0] - q[1]])).mean()

    fit = optimize(objective, [0.4, 0.5], method="SLSQP", bounds=[(0, 1), (0, 1)],
                   constraints={"type": "ineq", "fun": lambda q: 1 - 1e-6 - q.sum()},
                   options={"ftol": 1e-11})
    return {"weights": [*fit.x, 1 - fit.x.sum()]}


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

    def sequences():
        for pid, text in behavior.rows(train, spec, "train"):
            if pid in fit_ids:
                yield behavior.reference_events(exp, text)

    model = cognitive.provenance(spec, fit_ids)
    if model["id"] in cognitive.LEGACY:
        def events(new_model):
            for sequence in sequences():
                yield from cognitive.states(sequence, new_model())
        model["parameters"] = {"NeighborMix": fit_grid, "Map+stick": fit_navigation}[model["id"]](events)
    else:
        from fit_centaur import fit
        model["parameters"] = fit(exp, sequences())
    args.output.write_text(json.dumps(model, sort_keys=True, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
