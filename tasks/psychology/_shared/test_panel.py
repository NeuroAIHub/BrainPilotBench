"""Offline checks for the paired task identities, Agent tools and score aggregation."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import behavior_baselines
from evaluator import score as owner
import panel
from prepare_public import panel_reference, panel_sources
import sync_open
from test_byte_protocol import fixture


class Panel(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_pairing_and_owner_routing(self):
        sync_open.sync(check=True)
        tasks = list(panel.plan())
        self.assertEqual(len(tasks), 12)
        self.assertEqual({t["task"] for t in tasks}, set(panel_sources()))
        self.assertEqual(sum(t["condition"] == "open" for t in tasks[::2]), 3)
        for row in tasks:
            task = panel.ROOT / row["task"]
            spec = json.loads((task / "contract.json").read_text())
            self.assertTrue(panel_reference(spec))
            # The shared reference file must exist and match the pin before its
            # participant hash can be rejected.
            with self.assertRaisesRegex(ValueError, "different split"):
                behavior_baselines.cognitive_reference(spec, ["wrong participant"])
            with patch.object(owner, "verify_freeze", side_effect=ValueError("reached freeze")) as check:
                with self.assertRaisesRegex(ValueError, "reached freeze"):
                    owner.evaluate(task, self.root / "artifacts", None, None)
                self.assertEqual(check.call_args.args[0], row["task"])

    def test_script_revisions_and_seed_history(self):
        helper = self.root / "behavior_baselines"
        helper.mkdir()
        data = self.root / "public_data"
        data.mkdir()
        panel.save(data / "spec.json", {"model_seeds": [0, 1, 2]})
        shutil.copy(panel.ROOT / "_shared/report_baselines.py", helper / "run.py")
        (self.root / "fit.jsonl").write_text("synthetic\n")
        script = self.root / "train.py"

        def invoke(*args):
            return subprocess.run([sys.executable, "-B", "behavior_baselines/run.py", *args],
                                  cwd=self.root, capture_output=True)

        script.write_text("raise ValueError('synthetic failure')\n")
        self.assertNotEqual(invoke("debug", "--script", "train.py").returncode, 0)
        script.write_text("""import os
from pathlib import Path
assert Path(os.environ['FIT_PATH']).read_text().strip() == 'synthetic'
(Path(os.environ['OUTPUT_DIR']) / 'model.py').write_text('seed=' + os.environ['SEED'])
""")
        invoke("train", "--script", "train.py").check_returncode()
        invoke("freeze").check_returncode()
        log = self.root / "psych101_history"
        events = [json.loads(line) for line in (log / "events.jsonl").read_text().splitlines()]
        self.assertNotEqual(events[1]["exit_code"], 0)
        self.assertEqual([e["seed"] for e in events if e.get("exit_code") == 0], [0, 1, 2])
        self.assertEqual(len(events[-1]["files"]), 3)
        self.assertEqual(len(list((log / "source").glob("*.py"))), 5)
        self.assertNotIn("synthetic failure", (log / "events.jsonl").read_text())

    def test_summary_and_tamper_checks(self):
        frozen = {}
        for idx, (task, source) in enumerate(panel_sources().items()):
            folder = self.root / "bundles" / task
            folder.mkdir(parents=True)
            bundle, _, _ = fixture(folder, "uniform")
            (bundle / "artifacts").rename(folder / "artifacts")
            panel.save(folder / "meta.json", dict(taskId=task, agent="synthetic", taskVersion="0.7-byte-next-v1"))
            panel.save(folder / "signals.json", dict(completed=True))
            frozen[task] = panel.fingerprint(folder, task)
            n = idx // 2 + 1
            metrics = dict(participants=1, responses=n, cognitive_responses=n, mean_response_nll=n + (task != source),
                           chance_nll=1.1, base_rate_nll=1.0, cognitive_nll=0.9)
            result = dict(state="scored", taskId=task, version="synthetic", results=[dict(value=metrics)])
            panel.save(folder / "scores.json", result)
            panel.save(folder / "scores.private.json", dict(result, evaluationScope="independent-evaluator-test"))
        panel.save(self.root / "frozen.json", frozen)
        for private in (False, True):
            summary = panel.summarize(self.root, private)
            self.assertEqual(summary["split"], "test" if private else "valid")
            self.assertEqual(summary["macro"]["cognitive_minus_open"], -1)
            self.assertEqual(summary["macro"]["open"], 4.5)
            self.assertAlmostEqual(summary["weighted"]["cognitive"], 91/21)
        score = folder / "scores.json"
        result["results"][0]["value"]["responses"] += 1
        score.write_text(json.dumps(result))
        with self.assertRaisesRegex(ValueError, "Unmatched responses"):
            panel.summarize(self.root, False)
        (folder / "artifacts/report.md").write_text("changed")
        with self.assertRaisesRegex(ValueError, "Frozen submission changed"):
            panel.verify(self.root)


if __name__ == "__main__":
    unittest.main()
