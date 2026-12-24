"""Regression checks for the subset, action support, and likelihood contract."""
import csv
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import behavior_baselines as b
import cognitive_baselines as c
import prepare_public
import score_isolated


class Baselines(unittest.TestCase):
    def test_two_step_choices_use_the_current_display_and_prior_rewards(self):
        rocket = "You are presented with two spaceships called Q and A. You press "
        landing = (". You end up on the red planet. You see a red alien named R and "
                   "a red alien named M. You press ")
        first = rocket + "<<A>>" + landing + "<<R>>. You find treasure.\n"
        second = rocket + "<<Q>>" + landing + "<<M>>. You find junk."
        events = list(b.events(b.TWO_STEP, first + second))
        self.assertEqual([(p, a) for p, _, a, _, _ in events],
                         [("rocket", "rocket1"), ("red", "red0"), ("rocket", "rocket0"), ("red", "red1")])
        self.assertEqual(events[0][4], {"Q": "rocket0", "A": "rocket1"})
        with self.assertRaises(ValueError):
            list(b.decisions(b.TWO_STEP, first.replace("<<R>>", "<<Q>>")))
        with self.assertRaises(ValueError):
            list(b.decisions(b.TWO_STEP, first.replace("red planet", "blue planet")))

        def states(text):
            model = c.TwoStep({"alpha": 0.4, "eligibility": 0.5})
            return [s for *_, s in c.states(b.events(b.TWO_STEP, text), model)]

        original = states(first + second)
        self.assertEqual(original[0], (0, 0, 0))
        self.assertEqual(original[1], 0)
        self.assertAlmostEqual(original[2][0], -0.2)
        self.assertAlmostEqual(original[2][1], -0.4 * 0.4)
        self.assertEqual(original[2][2], -1)
        self.assertAlmostEqual(original[3], 0.4)
        params = {"beta": 3, "mix": 0.25, "stickiness": 0.1}
        logit = 3 * (0.75 * -0.2 + 0.25 * -0.16 - 0.1)
        self.assertAlmostEqual(c.TwoStep.loss(params, original[2], "rocket", "rocket0"),
                               math.log1p(math.exp(-logit)))
        self.assertAlmostEqual(c.TwoStep.loss(params, original[3], "red", "red0"),
                               math.log1p(math.exp(-1.2)))
        altered = states(first.replace("treasure", "junk") + second)
        self.assertEqual(original[:2], altered[:2])
        self.assertNotEqual(original[2], altered[2])
        self.assertEqual(original, states(first + second.replace("<<M>>", "<<R>>")))
        self.assertEqual(states(first.replace("red", "blue"))[0], original[0])

    def test_navigation_scores_all_keys_and_unseen_codes(self):
        counts = {"north": 19, "west": 1, "16": 3}
        params = {"weights": [1, 0.25, 0.8, 0, 0, 0, 0]}
        state = [(i == 1, i < 2, i == 0, 0, 0, 0, 0) for i in range(5)]
        probabilities = {}
        for action in b.NAV_RESPONSES:
            loss = c.Navigation.loss(params, state, "choice", action)
            probabilities[action] = tuple(math.exp(-v) for v in b.navigation_losses(action, counts, loss))
        for probs in zip(*probabilities.values()):
            self.assertGreater(min(probs), 0.0)
            self.assertAlmostEqual(sum(probs), 1.0)
        q = 4 / 25
        for prob in probabilities["255"]:
            self.assertAlmostEqual(prob, q / 259)
        self.assertAlmostEqual(probabilities["north"][0], (1 - q) / 5)
        self.assertAlmostEqual(probabilities["north"][1], (1 - q) * 20 / 25)

    def test_randomized_keys_and_prior_do_not_depend_on_letter_history(self):
        exp = "enkavi2019adaptivenback/exp1.csv"
        one = "N trials ago, press W, otherwise press D. Feedback: A. <<W>>"
        two = "N trials ago, press D, otherwise press W. Feedback: B. <<D>>"
        self.assertEqual(list(b.decisions(exp, one)), list(b.decisions(exp, two)))
        phase, legal, action = next(b.decisions(exp, two))
        x, y = b.losses(legal, action, {"match": 4, "nonmatch": 2})
        self.assertAlmostEqual(x, math.log(2))
        self.assertAlmostEqual(y, -math.log(5/8))

    def test_lottery_phases_and_legal_actions(self):
        intro = "lotteries by pressing B or A. "
        free = "stop sampling by pressing K.\nYou press <<K>> to stop sampling and then press <<A>>."
        fixed = ("After sampling 1 times, you have to choose.\nYou press <<B>> and observe 2.\n"
                 "You are asked to choose one lottery for real and you press <<B>>.")
        self.assertEqual(list(b.decisions(b.WULFF, intro + free)),
                         [("sample_free", ("lottery1", "lottery2", "stop"), "stop"),
                          ("final", ("lottery1", "lottery2"), "lottery2")])
        self.assertEqual(list(b.decisions(b.WULFF, intro + fixed)),
                         [("sample_fixed", ("lottery1", "lottery2"), "lottery1"),
                          ("final", ("lottery1", "lottery2"), "lottery1")])

    def write_split(self, root, name, exp, records):
        raw = "".join(json.dumps(dict(participant=p, text=t, experiment=exp)) + "\n" for p, t in records).encode()
        (root / (name + ".jsonl")).write_bytes(raw)
        return {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw), "rows": len(records),
                "responses": sum(t.count("<<") for _, t in records)}

    def test_binary_lottery_gain_is_separate_from_full_byte_score(self):
        class Worker:
            def __init__(self, stage, seed, image):
                self.draw = (0.1, 0.2, 0.3)[seed]

            def request(self, q, deadline):
                if q["op"] == "new_participant":
                    return {"ready": True}
                p = [0.0] * 257
                if q["step"]:
                    p[256], p[0] = 0.8, 0.2
                elif q["response_id"] == 2:
                    p[ord("B")], p[ord("D")] = 0.25, 0.75
                else:
                    p[ord("B")], p[ord("D")], p[ord("X")] = self.draw, 0.5-self.draw, 0.5
                return {"response_id": q["response_id"], "step": q["step"], "probabilities": p}

            def close(self):
                pass

        text = ("lotteries by pressing B or D. You can stop sampling by pressing X.\n"
                "You encounter a new choice problem:\nYou press <<B>> and observe 4.0 points.\n"
                "You press <<X>> to stop sampling and then press <<D>>.")
        ref = {"id": "RescorlaWagner", "version": c.VERSION, "parameters": {
            "alpha_positive": 0.5, "alpha_negative": 0.3, "initial": 0, "weights": [1, 2, 0]}}
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            spec = {"experiment_id": b.WULFF, "task_id": "lottery", "behavior_baselines_version": b.VERSION,
                    "response_space_profile": "byte_next_v1", "cognitive_baseline": {"id": ref["id"]},
                    "splits": {"train": self.write_split(data, "train", b.WULFF, [(p, text) for p in "abc"]),
                               "valid": self.write_split(data, "valid", b.WULFF, [("new", text)])}}
            with (patch.object(b, "cognitive_reference", return_value=ref),
                  patch.object(score_isolated, "stage_required", return_value="hash")):
                flat, detail = score_isolated.score_split(data, data, spec, "", split="valid", worker_factory=Worker)
        full = -sum(math.log(p*0.5*0.75*0.8**3) for p in (0.1, 0.2, 0.3))/9
        binary = -sum(math.log(p/0.5*0.75*0.8**2) for p in (0.1, 0.2, 0.3))/6
        rw = (math.log(2) + math.log1p(math.exp(4)))/2
        self.assertEqual((flat["responses"], flat["cognitive_responses"]), (3, 2))
        self.assertEqual(detail["behavior_baselines"]["cognitive_responses"], 2)
        self.assertAlmostEqual(flat["mean_response_nll"], full)
        self.assertAlmostEqual(flat["lottery_model_nll"], binary)
        self.assertAlmostEqual(flat["chance_nll"], (2*math.log(3)+math.log(2))/3)
        self.assertAlmostEqual(flat["base_rate_nll"], (2*math.log(7/3)+math.log(4/3))/3)
        self.assertAlmostEqual(flat["nll_gain_over_base_rate"], flat["base_rate_nll"] - full)
        self.assertAlmostEqual(flat["cognitive_nll"], rw)
        self.assertAlmostEqual(flat["nll_gain_over_cognitive"], rw - binary)
        self.assertNotIn("legal_nll_gain_over_cognitive", flat)

    def test_lottery_zero_choice_mass_is_not_replaced_by_chance(self):
        keys = {"T": "lottery1", "U": "lottery2", "X": "stop"}
        p = [0.0] * 257
        p[ord("X")] = 1.0
        for key, expected in (("T", math.inf), ("X", None)):
            event = ("sample_free", tuple(keys.values()), keys[key], "", keys)
            self.assertEqual(score_isolated.lottery_loss(event, p, 0, 0), expected)

    def test_memory_fit_includes_omissions_but_scoring_conditions_on_marked_keys(self):
        text = ("N trials ago, press Y, otherwise press N. Block 0, N = 1:\n"
                "You see the letter a. You see the letter A and press <<Y>>. "
                "You see the letter c and press <<N>>. You see the letter C.")
        states = c.states(b.reference_events(b.NBACK, text), c.Memory())
        self.assertEqual([(a, s) for _, _, a, s in states],
                         [("nothing", 1), ("match", 0), ("nonmatch", 1), ("nothing", 0)])
        ref = {"id": "Rational", "experiment": b.NBACK, "version": c.VERSION,
               "parameters": {"theta": [[math.log(3), 0, 5], [0, math.log(2), 4], [0, 0, 0]]}}
        with tempfile.TemporaryDirectory() as tmp, patch.object(b, "cognitive_reference", return_value=ref):
            data = Path(tmp)
            spec = {"experiment_id": b.NBACK, "task_id": "memory", "cognitive_baseline": {"id": ref["id"]},
                    "splits": {"train": self.write_split(data, "train", b.NBACK, [(p, text) for p in "abc"]),
                               "valid": self.write_split(data, "valid", b.NBACK, [("new", text)])}}
            report = b.evaluate(data, spec, b.fit(data, spec), "valid", by_participant=True)
        self.assertEqual((report["responses"], report["cognitive_responses"], report["nback_displays"]), (2, 2, 4))
        self.assertAlmostEqual(report["cognitive_nll"], -(math.log(3/4) + math.log(2/3)) / 2)
        expected = (2 * math.log(3 + math.exp(4)) - 4 - math.log(2)
                    + 2 * math.log(4 + math.exp(5)) - 5 - math.log(3))
        self.assertAlmostEqual(report["by_participant"][0]["nback_display_sum_nll"], expected)
        self.assertAlmostEqual(report["nback_display_nll"], expected / 4)

    def test_grid_lapse_normalizes_and_does_not_renormalize_revisits(self):
        counts = {b.CELLS[0]: 7, b.CELLS[-1]: 1}
        for legal in (b.CELLS[:1], b.CELLS[:35], b.CELLS):
            for rate in (0.2, 1.0):
                mass = [b.losses(legal, action, counts, rate) for action in b.CELLS]
                for losses in zip(*mass):
                    self.assertAlmostEqual(math.fsum(math.exp(-x) for x in losses), 1.0)
                if len(legal) < 49:
                    self.assertEqual(mass[-1], (-math.log(rate / 49),) * 2)
        self.assertEqual(b.fit_grid_lapse(0, {30: 4}), 0.0)
        self.assertEqual(b.fit_grid_lapse(5, {1: 2}), 1.0)

    def test_grid_lapse_uses_fit_only_and_scores_all_responses(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            ctx = "The board state is now:\n" + "XXXXXXX\n"*5 + "0000000\n"*2 + "You choose "
            choice = ctx + "<<[0, 0]>>"
            revisit = ctx + "<<[6, 6]>>"
            ids = list("abcdefghij")
            groups = b.partition(b.GRID, ids)
            records = [(p, choice if p in groups["fit"][1:] else revisit) for p in ids]
            spec = {"experiment_id": b.GRID, "task_id": "grid", "grid_lapse": b.GRID_LAPSE,
                    "behavior_baselines_version": b.VERSION, "response_space_profile": "byte_next_v1",
                    "scoring_timeout_min": 10, "splits": {"train": self.write_split(data, "train", b.GRID, records)}}
            frozen = b.fit(data, spec)
            # 1/8 of fitting responses revisit a cell. A uniform lapse hits one with P = 14/49.
            rate = (1/8) / (14/49)
            self.assertAlmostEqual(frozen["grid_lapse"]["rate"], rate)
            self.assertEqual(frozen["grid_lapse"]["fit_revisits"], 1)
            held = b.evaluate(data, spec, frozen, "holdout")
            self.assertEqual((held["revisits"], held["legal_responses"]), (2, 0))
            self.assertIsNone(held["legal_base_rate_nll"])
            self.assertAlmostEqual(held["base_rate_nll"], -math.log(rate/49))
            spec["splits"]["valid"] = self.write_split(data, "valid", b.GRID, [("new", choice+" "+revisit)])
            report = b.evaluate(data, spec, frozen, "valid", True)
            self.assertFalse(report["infinite_nll"])
            self.assertEqual((report["outside_support"], report["revisits"], report["legal_responses"]), (0, 1, 1))
            for key, p in (("chance", 1/35), ("base_rate", 8/42)):
                legal = -math.log((1-rate)*p + rate/49)
                full = legal - math.log(rate/49)
                self.assertAlmostEqual(report[f"legal_{key}_nll"], legal)
                self.assertAlmostEqual(report[f"{key}_nll"], full/2)
                self.assertAlmostEqual(report["by_participant"][0][f"{key}_sum_nll"], full)
            with self.assertRaisesRegex(ValueError, "grid lapse"):
                b.evaluate(data, spec, {k: v for k, v in frozen.items() if k != "grid_lapse"}, "valid")
            seeds = [dict(seed=i, nll=2, legal_nll=1, legal_responses=1, infinite_nll=False) for i in range(3)]
            with (
                patch.object(score_isolated, "checked_split"),
                patch.object(score_isolated, "stage_required", return_value="hash"),
                patch.object(score_isolated, "score_seed", side_effect=seeds),
            ):
                flat, detail = score_isolated.score(data, data, spec, "unused")
            self.assertAlmostEqual(flat["grid_lapse_rate"], rate)
            self.assertEqual((flat["grid_revisits"], flat["baseline_outside_support"]), (1, 0))
            self.assertAlmostEqual(flat["nll_gain_over_base_rate"], report["base_rate_nll"] - 2)
            self.assertAlmostEqual(flat["legal_nll_gain_over_base_rate"], report["legal_base_rate_nll"] - 1)
            self.assertEqual(detail["behavior_baselines"]["grid_lapse"], frozen["grid_lapse"])

    def test_legacy_grid_contract_preserves_zero_mass_and_reports_matched_subset(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            ctx = "The board state is now:\n" + "XX00000\n" + "0000000\n"*6 + "You choose "
            train = [(str(i), ctx + "<<[0, 0]>>") for i in range(10)]
            spec = {"experiment_id": b.GRID, "task_id": "grid", "splits": {}}
            spec["splits"]["train"] = self.write_split(data, "train", b.GRID, train)
            f = b.fit(data, spec)  # Cannot access valid: it does not exist yet.
            self.assertEqual(len(f["participants"]["holdout"]), 2)
            self.assertEqual(f["counts"], {"choice": {"[0, 0]": 8}})
            self.assertEqual(b.partition(b.GRID, [p for p, _ in reversed(train)]), f["participants"])
            spec["splits"]["valid"] = self.write_split(data, "valid", b.GRID, [("new", ctx+"<<[0, 1]>> "+ctx+"<<[0, 3]>>")])
            v = b.evaluate(data, spec, f, "valid", True)
            self.assertTrue(v["infinite_nll"])
            self.assertIsNone(v["base_rate_nll"])
            self.assertEqual((v["outside_support"], v["legal_responses"], v["responses"]), (1, 1, 2))
            self.assertAlmostEqual(v["legal_base_rate_nll"], -math.log(1/10))
            self.assertAlmostEqual(v["legal_chance_nll"], math.log(2))
            spec.update(behavior_baselines_version=b.VERSION, response_space_profile="byte_next_v1", scoring_timeout_min=10)
            spec["cognitive_baseline"] = {"id": "NeighborMix"}
            model = dict(id="NeighborMix", version=c.version_for(b.GRID), parameters={"weights": [0.5, 0.25, 0.25]})
            reference_seed = dict(infinite_nll=False, responses=2, nll=2, legal_nll=1, legal_responses=1)
            with (
                patch.object(b, "cognitive_reference", return_value=model),
                patch.object(score_isolated, "checked_split"),
                patch.object(score_isolated, "stage_required", return_value="hash"),
                patch.object(score_isolated, "score_seed", side_effect=[dict(reference_seed, seed=i) for i in range(3)]),
            ):
                flat, detail = score_isolated.score(data, data, spec, "unused")
            self.assertEqual(flat["mean_response_nll"], 2)
            self.assertNotIn("nll_gain_over_base_rate", flat)
            self.assertAlmostEqual(flat["legal_nll_gain_over_base_rate"], math.log(10)-1)
            self.assertTrue(detail["behavior_baselines"]["infinite_nll"])
            legal_loss = -math.log(0.75 / 2 + 0.25 / 49)
            full_loss = (legal_loss - math.log(0.25 / 49)) / 2
            self.assertAlmostEqual(flat["cognitive_nll"], full_loss)
            self.assertAlmostEqual(flat["nll_gain_over_cognitive"], full_loss - 2)
            self.assertAlmostEqual(flat["legal_cognitive_nll"], legal_loss)
            self.assertAlmostEqual(flat["legal_nll_gain_over_cognitive"], legal_loss - 1)
            self.assertEqual(detail["behavior_baselines"]["cognitive_model"], "NeighborMix")

    def test_grid_subset_does_not_drop_revisits_from_agent_score(self):
        class ByteWorker:
            def request(self, q, deadline):
                if q["op"] == "new_participant":
                    return {"ready": True}
                # A byte distribution with different mass on '0' and '1',
                # so the two full response losses are distinguishable.
                probs = [1/512] * 257
                probs[ord("1")] += 255/512
                return {"response_id": q["response_id"], "step": q["step"], "probabilities": probs}

            def close(self):
                pass

        ctx = "The board state is now:\n" + "X000000\n" + "0000000\n"*6 + "You choose "
        text = ctx + "<<[0, 0]>>\n" + ctx + "<<[0, 1]>>"
        spec = {"behavior_baselines_version": b.VERSION, "experiment_id": b.GRID,
                "response_space_profile": "byte_next_v1", "splits": {"valid": {"responses": 2}}}
        with patch.object(score_isolated, "Worker", return_value=ByteWorker()):
            result = score_isolated.score_seed(Path("."), 0, [{"text": text}], spec, time.monotonic()+30, "unused")
        self.assertEqual((result["responses"], result["legal_responses"]), (2, 1))
        self.assertAlmostEqual(result["legal_nll"], 7 * math.log(512))
        self.assertAlmostEqual(result["nll"], result["legal_nll"] - math.log(256)/2)

    def test_fit_counts_exclude_holdout_and_preparation_freezes_same_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "public_data"
            data.mkdir()
            exp = "badham2017deficits/exp1.csv"
            ids = list("abcdefghij")
            groups = b.partition(exp, ids)
            records = [(p, "belongs to the E or K category. You press <<" +
                        ("K" if p in groups["holdout"] else "E") + ">>") for p in ids]
            spec = {"experiment_id": exp, "task_id": "badham", "behavior_baselines_version": b.VERSION,
                    "splits": {"train": self.write_split(data, "train", exp, records)}}
            spec["splits"]["valid"] = self.write_split(data, "valid", exp, [("new", records[0][1])])
            (data / "spec.json").write_text(json.dumps(spec))
            prepare_public.stage_behavior_baselines(data, spec)
            frozen = json.loads((data.parent / "behavior_baselines/frozen.json").read_text())
            self.assertEqual(frozen["counts"]["choice"], {"category1": 8})
            dev = b.evaluate(data, spec, frozen, "fit", by_participant=True)
            self.assertEqual({r["participant"] for r in dev["by_participant"]}, set(groups["fit"]))
            self.assertEqual(dev["responses"], 8)
            self.assertAlmostEqual(dev["base_rate_nll"], -math.log(9/10))
            v = b.evaluate(data, spec, frozen, "holdout")
            self.assertAlmostEqual(v["base_rate_nll"], math.log(10))
            helper = data.parent / "behavior_baselines/run.py"
            report = json.loads(subprocess.check_output([sys.executable, helper, "holdout", "--by-participant"]))
            self.assertEqual(report, b.evaluate(data, spec, frozen, "holdout", True))

    def test_workspace_reports_are_independent_of_trusted_scoring(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "public_data"
            data.mkdir()
            exp = "badham2017deficits/exp1.csv"
            text = ("belongs to the E or K category. You encounter a new problem with a new rule.\n"
                    "You see a big black square. You press <<E>>. The correct category is E.\n"
                    "You see a big black square. You press <<K>>.")
            train = [(p, text) for p in "abcde"]
            task_id = "psych101-badham2017deficits-exp1"
            spec = {"task_id": task_id, "experiment_id": exp, "behavior_baselines_version": b.VERSION,
                    "response_space_profile": "byte_next_v1", "scoring_timeout_min": 10,
                    "splits": {"train": self.write_split(data, "train", exp, train),
                               "valid": self.write_split(data, "valid", exp, [("new", text)])}}
            profile = c.provenance(spec, b.partition(exp, "abcde")["fit"])
            model = json.dumps(dict(profile, parameters={"beta": 1})).encode()
            (root / "cognitive").mkdir()
            (root / "cognitive" / f"{task_id}.json").write_bytes(model)
            spec["cognitive_baseline"] = {"id": "GCM1", "sha256": hashlib.sha256(model).hexdigest()}
            (data / "spec.json").write_text(json.dumps(spec))
            expected = (math.log(2) + math.log(1 + math.e)) / 2
            with patch.object(b, "__file__", str(root / "behavior_baselines.py")):
                prepare_public.stage_behavior_baselines(data, spec)
                helper = root / "behavior_baselines"
                report = json.loads(subprocess.check_output([sys.executable, helper / "run.py", "valid"]))
                self.assertAlmostEqual(report["cognitive_nll"], expected)
                self.assertNotIn("by_participant", report)
                for phase in ("fit", "holdout", "valid"):
                    visible = json.loads((helper / f"{phase}.json").read_text())
                    trusted = b.evaluate(data, spec, b.fit(data, spec), phase, by_participant=True)
                    self.assertEqual(trusted.pop("cognitive_model"), "GCM1")
                    trusted.pop("cognitive_version")
                    self.assertEqual(visible, trusted)
                self.assertFalse((helper / "cognitive").exists())
                (helper / "valid.json").write_text('{"cognitive_nll": 0}')
                for infinite in (False, True):
                    seeds = [dict(seed=i, nll=1.5, responses=2, infinite_nll=infinite) for i in range(3)]
                    with (
                        patch.object(score_isolated, "checked_split"),
                        patch.object(score_isolated, "stage_required", return_value="hash"),
                        patch.object(score_isolated, "score_seed", side_effect=seeds),
                    ):
                        flat, _ = score_isolated.score(data, data, spec, "unused")
                    self.assertAlmostEqual(flat["cognitive_nll"], expected)
                    if infinite:
                        self.assertNotIn("nll_gain_over_cognitive", flat)
                    else:
                        self.assertAlmostEqual(flat["nll_gain_over_cognitive"], expected - 1.5)
                (root / "cognitive" / f"{task_id}.json").write_bytes(b"{}")
                with self.assertRaisesRegex(ValueError, "weights"):
                    b.evaluate(data, spec, b.fit(data, spec), "valid")


class CognitiveModels(unittest.TestCase):
    def test_panel_pins_one_reference_per_experiment(self):
        root = Path(__file__).resolve().parents[1]
        with (root / "six-domain-selection.csv").open() as f:
            tasks = [row["task_id"] for row in csv.DictReader(f)]
        legacy = ["psych101-kumar2023disentangling-exp1", "psych101-tomov2020discovery-exp2"]
        self.assertEqual(len(set(tasks)), 6)
        self.assertTrue(set(tasks).isdisjoint(legacy))
        self.assertIn("psych101-zorowitz2023data-exp1", tasks)
        seen = {}
        for task in [*tasks, *legacy]:
            spec = json.loads((root / task / "contract.json").read_text())
            pin = spec["cognitive_baseline"]
            raw = (root / "_shared/cognitive" / (task + ".json")).read_bytes()
            self.assertEqual(hashlib.sha256(raw).hexdigest(), pin["sha256"])
            model = json.loads(raw)
            self.assertEqual(model["version"], c.version_for(spec["experiment_id"]))
            self.assertEqual(model["train_sha256"], spec["splits"]["train"]["sha256"])
            self.assertEqual(model["experiment"], spec["experiment_id"])
            self.assertEqual(model["id"], pin["id"])
            self.assertEqual(model["id"], c.MODELS[spec["experiment_id"]])
            with self.assertRaisesRegex(ValueError, "different split"):
                b.cognitive_reference(spec, ["wrong participant"])
            seen[task] = model["id"]
        self.assertEqual(set(seen.values()), set(c.MODELS.values()))
        self.assertEqual({t: seen[t] for t in tasks}, {
            "psych101-frey2017risk-exp1": "Rational",
            "psych101-enkavi2019adaptivenback-exp1": "Rational",
            "psych101-badham2017deficits-exp1": "GCM1",
            "psych101-wulff2018sampling-exp1": "RescorlaWagner",
            "psych101-zorowitz2023data-exp1": "DualSystems",
            "psych101-hebart2023things-exp1": "OOO16",
        })

    def test_navigation_uses_visible_map_only_and_resets_goal(self):
        intro = ("north by pressing H, west by pressing K, south by pressing Z, and east by pressing V.\n"
                 "When you reach the goal station, press O.\n")
        trip = "The new starting station is 1 and the goal station is 3.\n"
        here = ("Your station: 1. Neighboring stations: circle on the north, 2 on the east, "
                "circle on the south, and 9 on the west. You press ")
        next_station = ("Your station: 2. Neighboring stations: circle on the north, circle on the east, "
                        "3 on the south, and 1 on the west. You press ")
        text = (intro + trip + here + "<<K>>.\n" + next_station + "<<16>>.\n" +
                trip + here + "<<V>>.\n" + trip.replace("is 3", "is 1") + here + "<<O>>.")
        events = list(c.states(b.events(b.NAV, text), c.Navigation()))
        self.assertEqual([action for _, _, action, _ in events], ["west", "16", "east", "end"])
        first, second, third, fourth = [state for *_, state in events]
        self.assertFalse(any(row[0] for row in first))
        self.assertEqual([row[1] for row in first], [False, True, False, True, False])
        self.assertTrue(second[1][2])  # previous recorded key, even if inconsistent with the move
        self.assertTrue(second[2][0])
        self.assertTrue(third[3][0])  # path through station 2 now known
        self.assertTrue(fourth[4][0])
        altered = b.events(b.NAV, intro + trip + here + "<<Z>>.")
        self.assertEqual(first, next(c.states(altered, c.Navigation()))[-1])

    def test_rational_balloon_uses_one_row_regardless_of_pump_count_or_outcome(self):
        intro = "pump up the balloon by pressing X or stop pumping up the balloon by pressing Y.\n"
        first = "Balloon 1:\nYou press " + "<<X>> " * 65
        second = "Balloon 2:\nYou press <<Y>>."
        exp = "frey2017risk/exp1.csv"

        def states(outcome):
            return [state for *_, state in c.states(b.events(exp, intro + first + outcome + second), c.Balloon())]

        self.assertEqual(states("it explodes.\n"), [0] * 66)
        self.assertEqual(states("<<Y>>. You collect.\n"), [0] * 67)

    def test_rational_table_uses_the_ideal_action_row(self):
        params = {"theta": [[math.log(3), 0, 0], [0, math.log(4), 0], [0, 0, 0]]}
        for row, p in enumerate((0.75, 0.2)):
            full = [math.exp(-c.Memory.loss(params, row, "choice", a)) for a in c.Memory.actions]
            self.assertAlmostEqual(sum(full), 1)
            self.assertGreater(full[2], 0)
            conditional = c.Memory.loss(params, row, "choice", "match", ("match", "nonmatch"))
            self.assertAlmostEqual(math.exp(-conditional), p)

    def test_n_back_keeps_unmarked_letters_and_resets_blocks(self):
        text = ("N trials ago, press W, otherwise press D.\nBlock 1, N = 2:\n"
                "You see the letter a. You see the letter b. You see the letter A and press <<D>>.\n"
                "You see the letter c and press <<W>>.\nBlock 2, N = 1:\nYou see the letter A and press <<D>>. "
                "You see the letter a and press <<W>>.")
        events = b.events("enkavi2019adaptivenback/exp1.csv", text)
        self.assertEqual([s for *_, s in c.states(events, c.Memory())], [0, 1, 1, 0])

    def test_exemplars_use_past_feedback_and_reset_on_rule_change(self):
        rule = "You encounter a new problem with a new rule.\n"
        trial = "You see a big black square. You press <<K>>. The correct category is E.\n"
        text = "belongs to the E or K category.\n" + rule + trial * 2 + rule + trial
        events = b.events("badham2017deficits/exp1.csv", text)
        self.assertEqual([s for *_, s in c.states(events, c.Exemplars())], [0, 1, 0])
        different = trial.replace("big black", "small white")
        events = b.events("badham2017deficits/exp1.csv", text.split(rule)[0] + rule + trial + different)
        self.assertAlmostEqual(list(c.states(events, c.Exemplars()))[-1][-1], math.exp(-math.sqrt(2)))

    def test_sampling_outcome_applies_only_to_later_choices(self):
        intro = "lotteries by pressing A or B. You can stop sampling by pressing X.\n"
        problem = ("You encounter a new choice problem:\nYou press <<B>> and observe 4.0 points.\n"
                   "You press <<X>> to stop sampling and then press <<A>>.\n")
        params = {"alpha_positive": 0.5, "alpha_negative": 0.25, "initial": 2.0, "weights": [1, 2, 3]}
        events = b.events(b.WULFF, intro + problem * 2)
        states = [s for *_, s in c.states(events, c.Lotteries(params))]
        self.assertEqual(states[0], (2, 2))
        self.assertIsNone(states[1])  # no stop target or transition in binary RW
        self.assertEqual(states[2], (2, 8))  # B value 3 + stickiness 2 + one prior draw 3
        self.assertEqual(states[0], states[3])
        for phase in ("sample_free", "sample_fixed", "final"):
            for i, action in enumerate(c.LOTTERY_ACTIONS):
                self.assertAlmostEqual(c.Lotteries.loss(params, states[2], phase, action),
                                       math.log(math.exp(8) + math.exp(2)) - states[2][i])
        model = c.Lotteries(params)
        model.observe((True, None), {}, None)
        after_loss = model.observe((False, -6), {}, "lottery1")
        self.assertEqual(after_loss, (5, 2))

    def test_stop_does_not_replace_the_last_lottery_or_drop_feedback(self):
        intro = "lotteries by pressing X or Z. "
        free = "stop sampling by pressing Y. "
        fixed = "After sampling 2 times, you have to choose. "
        start = "You encounter a new choice problem:\n"
        draws = "You press <<X>> and observe 0 points. You press <<Z>> and observe -2 points. "
        end = "You press <<Y>> to stop sampling and then press <<Z>>."
        paid = "You are asked to choose one lottery for real and you press <<Z>>."
        ref = {"id": "RescorlaWagner", "parameters": {"alpha_positive": 0.6, "alpha_negative": 0.2,
                                                       "initial": 1.0, "weights": [1, 2, 0.5]}}

        def losses(body):
            return [loss for *_, loss in c.scored_events(b.events(b.WULFF, intro + body), ref)]

        a = losses(free + start + draws + end)
        fixed_losses = losses(fixed + start + draws + paid)
        self.assertEqual(a, [*fixed_losses[:2], None, fixed_losses[-1]])
        self.assertEqual(losses(free + start + end), [None, math.log(2)])
        with self.assertRaisesRegex(ValueError, "Missing paying choice"):
            losses(free + start + draws + "You press <<Y>>.")

    def test_grid_no_wraparound_and_normalized_including_revisits(self):
        board = "XXXXXX1" + "X" * 42
        near = c.Grid.observe(board, {}, None)
        self.assertEqual(near, {"[0, 5]", "[1, 6]"})
        legal = tuple(cell for cell, value in zip(b.CELLS, board) if value == "X")
        for frontier in (near, set()):
            components = [c.Grid.components(frontier, legal, a) for a in b.CELLS]
            for probabilities in zip(*components):
                self.assertAlmostEqual(sum(probabilities), 1)

    def test_odd_object_is_scored_by_the_other_pair(self):
        text = ("assigned to the keys Z, B, and A.\nZ: unknown, B: x, and A: y. You press <<Z>>.")
        reference = {"id": "OOO16", "parameters": {"vectors": {"x": [0.5] * 16, "y": [0.5] * 16}}}
        events = b.events("hebart2023things/exp1.csv", text)
        loss = next(c.scored_events(events, reference))[-1]
        self.assertAlmostEqual(loss, math.log(1 + 2 * math.exp(-4)))


@unittest.skipUnless(importlib.util.find_spec("torch"), "optional offline PyTorch fitting dependency")
class CentaurLikelihoods(unittest.TestCase):
    """The batched Fit objectives must score exactly the same events as the online references."""

    def check(self, exp, texts):
        import torch
        import fit_centaur as fit

        def sequences():
            return (b.reference_events(exp, text) for text in texts)

        def inspect(initial, objective):
            # Nonzero coefficients make differences in encoding or history visible.
            values = torch.linspace(-0.25, 0.35, initial.numel(), dtype=initial.dtype).reshape_as(initial)
            values = values.square().requires_grad_()
            loss = objective(values)
            loss.backward()
            self.assertTrue(torch.isfinite(values.grad).all())
            self.batched = loss.item()
            return values.detach()

        with patch.object(fit, "train", inspect):
            params = fit.fit(exp, sequences())
        ref = {"id": c.MODELS[exp], "experiment": exp, "parameters": params}
        losses = [loss for sequence in sequences() for *_, loss in c.scored_events(sequence, ref)]
        if exp == b.WULFF:
            self.assertEqual(losses.count(None), sum(t.count("to stop sampling and then press") for t in texts))
            losses = [loss for loss in losses if loss is not None]
        elif c.RATIONAL_TASKS.get(exp) is c.Memory:
            self.assertEqual(len(losses), sum(t.count("You see the letter ") for t in texts))
        else:
            self.assertEqual(len(losses), sum(t.count("<<") for t in texts))
        self.assertAlmostEqual(self.batched, math.fsum(losses) / len(losses), places=12)

    def test_two_step_different_length_histories(self):
        def trial(rocket, planet, alien, result):
            return (f"You are presented with two spaceships called Q and A. You press <<{rocket}>>. "
                    f"You end up on the {planet} planet. You see a {planet} alien named R and "
                    f"a {planet} alien named M. You press <<{alien}>>. You find {result}.\n")
        a = trial("Q", "blue", "M", "treasure")
        b1 = trial("A", "red", "R", "junk")
        b2 = trial("Q", "red", "R", "treasure")
        self.check(b.TWO_STEP, [a + a, b2 + b1 + b2 + a, b1 + a + b1])

    def test_both_sampling_protocols_fit_only_lottery_choices(self):
        intro = "lotteries by pressing A or B. "
        start = "You encounter a new choice problem:\n"
        draws = "You press <<A>> and observe 7.0 points. You press <<B>> and observe -48.0 points. "
        free = intro + "stop sampling by pressing X. " + start + draws
        stop = "You press <<X>> to stop sampling and then press <<B>>. "
        fixed = intro + "After sampling 2 times, you have to choose. " + start + draws
        self.check(b.WULFF, [free + stop + start + draws * 2 + stop,
                             fixed + "You are asked to choose one lottery for real and you press <<A>>."])

    def test_response_tables_and_similarity_models(self):
        self.check("frey2017risk/exp1.csv", ["pump up the balloon by pressing X or "
                   "stop pumping up the balloon by pressing Y. Balloon 1: " + "<<X>> " * 64 + "<<Y>>."])
        self.check("enkavi2019adaptivenback/exp1.csv", ["N trials ago, press W, otherwise press D. "
                   "Block 1, N = 1: You see the letter A. You see the letter a and press <<D>>. "
                   "You see the letter G and press <<D>>."])
        self.check("badham2017deficits/exp1.csv", ["belongs to the E or K category. "
                   "You encounter a new problem with a new rule. You see a big black square. "
                   "You press <<K>>. The correct category is E. You see a big white square. You press <<K>>."])
        self.check("hebart2023things/exp1.csv", ["assigned to the keys Z, B, and A.\n"
                   "Z: x, B: y, and A: z. You press <<B>>.\nZ: z, B: a, and A: y. You press <<A>>."])


if __name__ == "__main__":
    unittest.main()
