"""Compare deterministic priors and four-probe search on an owner score table."""
import argparse
from itertools import combinations
import json
from pathlib import Path
from statistics import mean

from session import LAYERS, LIMIT, read_contract, read_table


def baselines(table, official):
    development, holdout = table["development"], table["holdout"]

    def select(candidates):
        # For a development-score tie, use the lower layer index.
        return min(candidates, key=lambda i: (-development[i], i))

    grid = [0, 10, 21, 31]
    return {"official_layer": holdout[official], "last_layer": holdout[-1],
            "equidistant_four": holdout[select(grid)],
            "random_four_expectation": mean(holdout[select(group)]
                                            for group in combinations(range(LAYERS), LIMIT))}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", type=Path)
    parser.add_argument("table", type=Path)
    args = parser.parse_args()
    values = read_table(args.task, args.table)
    print(json.dumps(baselines(values, read_contract(args.task)["official_layer"]), indent=2))
