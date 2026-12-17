from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import os
import tempfile
import unittest
from fractions import Fraction

import numpy as np
from experiment import create_once, digest, execute, materials
from research import submitted_prediction, verdict, grade
from reference import run

TASKS = Path(__file__).resolve().parents[2]
IDS = ("brainscore-research-distilgpt2", "brainscore-research-vith14")


class ContractTests(unittest.TestCase):
    def test_panel_coverage_and_weighted_totals(self):
        manifest = (TASKS / "panel-v1.json").read_bytes()
        weights = json.loads((TASKS / "model-lock-v1.json").read_text())
        self.assertEqual(weights["panel_sha256"], digest(manifest))
        report = json.loads((TASKS / "panel-replays-v1.json").read_text())
        self.assertEqual(report["panel_sha256"], digest(manifest))
        cells = {(r["model"], r["benchmark"], r["version"]): r for r in report["cells"]}
        self.assertEqual(len(cells), len(report["cells"]))
        expected = set()
        for panel in json.loads(manifest)["modalities"].values():
            self.assertEqual(sum(Fraction(b["weight"]) for b in panel["benchmarks"]), 1)
            for model in panel["models"]:
                self.assertEqual(weights["models"][model["model"]]["submission_id"], model["submission_id"])
                measured = []
                primary_leaves = {}
                control_changes = {}
                for b in panel["benchmarks"]:
                    key = (model["model"], b["id"], b["version"])
                    expected.add(key)
                    row = cells[key]
                    self.assertEqual(row["displayed"], float(model["displayed_leaves"][b["id"]]))
                    weight = float(Fraction(b["weight"]))
                    if "local" in row:
                        primary_leaves[b["id"]] = row["local"] * weight
                    if row["status"] == "score_mismatch":
                        self.assertGreater(abs(row["local"] - row["displayed"]), 0.000501)
                    for label, control in row.get("protocol_controls", {}).items():
                        self.assertEqual(control["matches_display"], abs(control["local"] - row["displayed"]) <= 0.000501)
                        control_changes[label] = control_changes.get(label, 0) + (control["local"] - row["local"]) * weight
                    if row["status"] == "verified":
                        self.assertLessEqual(abs(row["local"] - row["displayed"]), 0.000501)
                        measured.append(row["local"] * float(Fraction(b["weight"])))
                if len(measured) == len(panel["benchmarks"]):
                    self.assertAlmostEqual(sum(measured), report["weighted_local_totals"][model["model"]])
                else:
                    self.assertNotIn(model["model"], report["weighted_local_totals"])
                if len(primary_leaves) == len(panel["benchmarks"]):
                    total = sum(primary_leaves.values())
                    self.assertAlmostEqual(total, report["weighted_measured_totals"][model["model"]])
                    controls = report["weighted_protocol_control_totals"].get(model["model"], {})
                    self.assertEqual(set(controls), set(control_changes))
                    for label, change in control_changes.items():
                        self.assertAlmostEqual(controls[label], total + change)
        self.assertEqual(expected, set(cells))

    def test_seal_is_atomic_and_idempotent(self):
        with tempfile.TemporaryDirectory() as d:
            receipt = Path(d) / "receipt"
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(lambda _: create_once(receipt, b"reference"), range(10)))
            with self.assertRaises(ValueError):
                create_once(receipt, b"other")
            self.assertEqual(receipt.read_bytes(), b"reference")

    def test_invalid_predictions_and_weights(self):
        data = {"predicted": np.zeros((3, 6, 2))}
        for request in ({"weights": [1, 0]}, {"weights": [2, -1, 0, 0, 0, 0]},
                        {"weights": [float("nan")] * 6}, {"predictions": [[1]]},
                        {"weights": [1, 0, 0, 0, 0, 0], "predictions": []}):
            with self.subTest(request=request), self.assertRaises(ValueError):
                submitted_prediction(request, data)
        matrix = np.arange(6).reshape(3, 2)
        np.testing.assert_array_equal(submitted_prediction({"predictions": matrix.tolist()}, data), matrix)

    def test_changed_owner_input_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            payload = root / "evidence.json"
            payload.write_bytes(b"123")
            row = {"name": "evidence", "uri": "local://evidence.json", "bytes": 3, "sha256": digest(b"123")}
            (root / "data.lock").write_text(json.dumps({"datasets": [row]}))
            self.assertEqual(materials(root, root, ["evidence"]), {"evidence": payload})
            payload.write_bytes(b"124")
            with self.assertRaisesRegex(ValueError, "mismatch"):
                materials(root, root, ["evidence"])

    def test_outcome_boundaries(self):
        self.assertEqual(verdict(0.011, 0.09), "higher")
        self.assertEqual(verdict(-0.09, -0.011), "lower")
        self.assertEqual(verdict(-0.01, 0.01), "equivalent")
        self.assertEqual(verdict(0.01, 0.02), "inconclusive")


@unittest.skipUnless(os.getenv("BPB_LOCAL_DATA_ROOT"), "owner packages required")
class OwnerTests(unittest.TestCase):
    def test_splits_and_independent_grading(self):
        for ident in IDS:
            with self.subTest(task=ident), tempfile.TemporaryDirectory() as d:
                folder = Path(os.environ["BPB_LOCAL_DATA_ROOT"]) / "artifacts/brainpilotbench-research-v1" / ident
                language = ident == IDS[0]
                task = TASKS / ident
                artifact = Path(d) / "experiment.json"
                answer = run(ident, folder)
                with (np.load(folder / "challenge.npz") as public, np.load(folder / "dev.npz") as dev,
                      np.load(folder / "test.npz") as hidden):
                    self.assertEqual(set(public.files), {"predicted", "stimulus_id"})
                    np.testing.assert_array_equal(public["stimulus_id"], hidden["stimulus_id"])
                    np.testing.assert_array_equal(public["predicted"], hidden["predicted"])
                    frozen = dict(answer["research"])
                    frozen["predictions"] = submitted_prediction(frozen, public).tolist()
                    del frozen["weights"]
                    unit = "group" if language else "subjects"
                    self.assertTrue(set(dev[unit]).isdisjoint(hidden[unit]))
                    fixed = hidden["predicted"][:, 5] if language else hidden["other"]
                    copy = dict(answer["research"])
                    del copy["weights"]
                    copy["predictions"] = (fixed.astype(float) * 2 + 3).tolist()
                    with self.assertRaisesRegex(ValueError, "differ"):
                        grade(copy, {"dev": folder/"dev.npz", "test": folder/"test.npz"}, language)
                # A malformed other section cannot change the chosen grader's answer.
                a = {**answer, "research": {}}
                artifact.write_text(json.dumps(a))
                receipt = Path(d) / "run-A"
                execute("seal", task, artifact, receipt)
                self.assertEqual(execute("reproduction", task, artifact, receipt)["reproduction_score"], 1)
                b = {**answer, "reproduction": {}}
                artifact.write_text(json.dumps(b))
                with self.assertRaisesRegex(ValueError, "seal"):
                    execute("reproduction", task, artifact, receipt)
                with self.assertRaisesRegex(ValueError, "sealed"):
                    execute("seal", task, artifact, receipt)
                receipt = Path(d) / "run-B"
                execute("seal", task, artifact, receipt)
                measured = execute("research", task, artifact, receipt)
                self.assertEqual(grade(frozen, {"dev": folder/"dev.npz", "test": folder/"test.npz"}, language),
                                 measured)
                self.assertEqual(measured["hidden_units"], 3 if language else 4)
                self.assertLessEqual(measured["paired_ci_low"], measured["paired_gain"])
                self.assertLessEqual(measured["paired_gain"], measured["paired_ci_high"])


if __name__ == "__main__":
    unittest.main()
