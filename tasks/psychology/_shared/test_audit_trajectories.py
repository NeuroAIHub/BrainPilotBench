"""Synthetic overlap checks, independent of the gated dataset."""
import csv
import unittest

import audit_trajectories as audit
import behavior_baselines as b


class Overlap(unittest.TestCase):
    def test_key_remapping_preserves_feedback_and_counts_rows_once(self):
        task = audit.Audit({"task_id": "test", "experiment_id": b.WULFF})

        def row(keys, points=2):
            a, other, stop = keys
            return (f"lotteries by pressing {a} or {other}. stop sampling by pressing {stop}.\n"
                    f"You press <<{a}>> and observe {points} points. You press <<{other}>>.")

        task.add("fit", "a", row("CLK"))
        task.add("fit", "b", row("CLK"))
        task.add("holdout", "c", row("XZN"))
        task.add("valid", "d", row("CLK", 1))
        task.add("test", "e", row("YTB"))
        parts = (*audit.PUBLIC, "test")
        result = task.summary(parts)
        self.assertEqual(result["participant_extra"], 0)
        self.assertEqual(result["text_extra"], 1)
        self.assertEqual(result["test_in_public_text"], 0)
        self.assertEqual(result["test_in_public_canonical_text"], 1)
        self.assertEqual(result["test_in_public_canonical_responses"], 2)
        pairs = {(p["left"], p["right"]): p for p in task.pairs(parts)}
        self.assertEqual(pairs["fit", "test"]["canonical_text"], 1)
        self.assertEqual(pairs["fit", "valid"]["canonical_text"], 0)
        self.assertEqual(pairs["fit", "valid"]["actions"], 1)

    def test_letters_in_nback_are_stimuli(self):
        exp = "enkavi2019adaptivenback/exp1.csv"
        intro = "N trials ago, press X, otherwise press K. You see the letter X. <<X>>"
        first, _ = audit.signatures(exp, "a", intro)
        other, _ = audit.signatures(exp, "b", intro.replace("X", "J"))
        self.assertEqual(first["actions"], other["actions"])
        self.assertNotEqual(first["canonical_text"], other["canonical_text"])

    def test_subway_route_ignores_keys_and_round_boundaries_stop_comparisons(self):
        start = "The new starting station is 1 and the goal station is 2.\n"
        here = ("Your station: 1. Neighboring stations: circle on the north, 2 on the east, "
                "circle on the south, and 9 on the west. You press <<V>>.\n")
        goal = ("Your station: 2. Neighboring stations: circle on the north, circle on the east, "
                "3 on the south, and 1 on the west. You press <<O>>.\n")
        text = start + here + goal + start + here
        mapping = {"V": "east", "O": "end"}
        a = audit.navigation(text, mapping)
        other = audit.navigation(text.replace("<<V>>", "<<O>>"), mapping)
        self.assertEqual(a[:2], other[:2])
        self.assertEqual(a[2:], (1, 1))
        self.assertEqual(other[2:], (1, 0))

    def test_two_step_audit_preserves_transitions_and_last_reward_across_key_assignments(self):
        first = ("You are presented with two spaceships called Q and A. You press <<A>>. "
                 "You end up on the blue planet. You see a blue alien named X and a blue alien named W. "
                 "You press <<X>>. You find treasure.")
        second = first.replace("blue", "red").replace("X", "J").replace("W", "P")
        text = first + "\n" + second
        a, _ = audit.signatures(b.TWO_STEP, "a", text)
        renamed, _ = audit.signatures(b.TWO_STEP, "b", text.replace("Q", "D").replace("J", "T"))
        changed, _ = audit.signatures(b.TWO_STEP, "c", first + "\n" + second.replace("treasure", "junk"))
        self.assertEqual(a["trials"], audit.fingerprint([(1, 0, 0, 1), (1, 1, 2, 1)]))
        self.assertEqual(a["trials"], renamed["trials"])
        self.assertEqual(a["actions"], changed["actions"])
        self.assertNotEqual(a["trials"], changed["trials"])

    def test_mdp_panel_is_largest_passing_public_candidate(self):
        root = audit.INDEX.parent
        with (root / "mdp-public.csv").open() as f:
            inventory = list(csv.DictReader(f))
        with (root / "six-domain-selection.csv").open() as f:
            panel = list(csv.DictReader(f))
        selection = next(t for t in panel if t["task_type"] == audit.MDP)
        with (root / "six-domain-baseline-results.csv").open() as f:
            scores = list(csv.DictReader(f))
        self.assertEqual({(r["task_id"], r["split"]) for r in scores},
                         {(r["task_id"], part) for r in panel for part in ("valid", "holdout")})
        self.assertEqual(len(set(t["task_id"] for t in inventory)), int(selection["candidate_tasks"]))
        tasks = {t["task_id"]: t["splits"] for t in audit.load_index(audit.INDEX)["tasks"]}
        for row in inventory:
            self.assertEqual(int(row["public_responses"]),
                             sum(v["responses"] for v in tasks[row["task_id"]].values()))
        eligible = [t for t in inventory if not any(int(v or 0) for k, v in t.items() if k.endswith("_extra"))]
        self.assertEqual(len(eligible), 14)
        top = audit.mdp_candidate(inventory)
        self.assertEqual(top["task_id"], "psych101-zorowitz2023data-exp1")
        self.assertEqual(top["trials_extra"], "0")
        self.assertEqual(top["task_id"], selection["task_id"])
        self.assertEqual(top["public_responses"], selection["total_responses"])


if __name__ == "__main__":
    unittest.main()
