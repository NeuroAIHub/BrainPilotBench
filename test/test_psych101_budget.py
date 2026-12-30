"""Active-time checks for the managed runner, without a provider, splits or model execution."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts.psych101_client import Bridge, MODEL, TOOLS
from scripts.psych101_domain import Domain, write
from scripts.psych101_runtime import budget
from scripts.psych101_runtime.fixture import MODEL_FILE, TASK
from scripts.psych101_runtime.protocol import enc, read
from artifact_checks import digest


class ActiveTime(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.now = 10000.0
        clock = patch.object(budget.time, "monotonic", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def freeze_clock(self, research, fit):
        write(self.folder / "elapsed.json", {"seconds": research})
        stage = budget.Stage("fit", budget.FIT_SECONDS, budget.research_seconds(self.folder))
        self.now += fit
        budget.record_fit(self.folder, {}, research, stage)
        write(self.folder / "frozen-manifest.json", {})

    def test_limits_and_research_cutoff(self):
        self.assertEqual(
            budget.limits(),
            dict(
                research_seconds=3600,
                fit_seconds=4500,
                evaluation_seconds=3600,
                total_active_seconds=10800,
                cumulative_token_limit=None,
            ),
        )
        write(self.folder / "elapsed.json", {"seconds": 3600.01})
        with self.assertRaisesRegex(TimeoutError, "research"):
            budget.research_seconds(self.folder)

    def test_long_pair_wait_uses_no_budget_but_total_caps_evaluation(self):
        self.freeze_clock(3600, 4499.5)
        self.now += 10 * 86400
        with budget.evaluation_clock(self.folder) as stage:
            self.assertEqual(stage.remaining(), 2700.5)
            self.now += 2000
        self.now += 86400
        with self.assertRaisesRegex(TimeoutError, "evaluation"):
            with budget.evaluation_clock(self.folder) as stage:
                self.assertEqual(stage.remaining(), 700.5)
                self.now += 701
        self.assertEqual(read(self.folder / "active-time.json")["status"], "stopped")
        with self.assertRaises(TimeoutError), budget.evaluation_clock(self.folder):
            self.fail("A new process must not reset the active time allowance")

    def test_evaluation_stage_cap_and_failed_attempts(self):
        self.freeze_clock(10, 10)
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            with budget.evaluation_clock(self.folder) as stage:
                self.assertEqual(stage.remaining(), 3600)
                self.now += 3400
                raise RuntimeError("interrupted")
        with budget.evaluation_clock(self.folder) as stage:
            self.assertEqual(stage.remaining(), 200)
            self.now += 1
        self.assertEqual(read(self.folder / "active-time.json")["evaluation_seconds"], 3401)

    def test_invalid_or_interrupted_clock_cannot_be_reused(self):
        self.freeze_clock(10, 10)
        path = self.folder / "active-time.json"
        original = read(path)
        for changes in [
            {"manifest": "wrong"},
            {"status": "evaluating"},
            {"fit_seconds": 4501},
            {"research_seconds": 0},
            {"evaluation_seconds": -1},
        ]:
            path.write_bytes(enc(dict(original, **changes)))
            with (
                self.subTest(changes=changes),
                self.assertRaises(ValueError),
                budget.evaluation_clock(self.folder),
            ):
                self.fail("Unverified time record")

    def domain(self):
        d = Domain.__new__(Domain)
        d.folder = self.folder
        d.task = d.source = TASK
        d.c = Mock()
        d.c.sha = digest
        d.ev = Mock()
        d.verify = Mock()
        d.public_report = Mock()
        return d

    def test_fit_replay_and_training_share_deadline_across_seeds(self):
        d = self.domain()
        d.fit_sha = "fit"
        d.c.boxargs.return_value = {}
        d.c.submission.return_value = self.folder / "models"
        d.c.checks.numeric_elements.return_value = 1
        d.spec = {"max_parameters": 100000, "max_saved_numeric_state": 1000000}
        write(self.folder / "elapsed.json", {"seconds": 60})
        workspace = self.folder / "workspace"
        workspace.mkdir(mode=0o700)
        (workspace / "model.py").write_text(MODEL_FILE)
        (workspace / "report.md").write_text("Example")

        def replay(task, seed, split, stage):
            self.assertEqual(split, "fit")
            self.now += 2245

        d.ev.score_one.side_effect = replay
        with patch("scripts.psych101_domain.subprocess.run") as train:
            train.return_value.stdout = b"[{},1]"
            train.return_value.returncode = 0
            with self.assertRaisesRegex(TimeoutError, "fit"):
                d.freeze()
        self.assertEqual([c.kwargs["timeout"] for c in train.call_args_list], [720, 720, 10])
        d.ev.calibrate.assert_not_called()
        self.assertFalse((self.folder / "frozen-manifest.json").exists())

    def test_three_splits_share_one_clock_and_late_score_has_no_receipt(self):
        self.freeze_clock(3600, 4400)
        d = self.domain()
        d.ev.checkdata.return_value = (None, {"rows": 1, "responses": 2})

        def score(task, seed, split, stage):
            self.now += 340
            row = dict(task_id=task, split=split, seed=seed, participants=1, responses=2)
            write(self.folder / f"{split}-{seed}.json", row)
            (self.folder / f"{split}-{seed}-sums.npy").write_bytes(b"sums")

        d.ev.score_one.side_effect = score
        d.evaluate(["holdout"])
        self.now += 86400
        with self.assertRaises(TimeoutError):
            d.evaluate(["holdout", "valid", "test"])
        self.assertEqual(d.ev.score_one.call_count, 9)
        self.assertEqual(len(list(self.folder.glob("*.receipt.json"))), 8)
        self.assertFalse((self.folder / "test-2.receipt.json").exists())
        d.public_report.assert_not_called()

    def test_fractional_worker_alarm_is_not_rounded_to_zero(self):
        stage = budget.Stage("fit", 100, 0)
        with patch.object(budget.signal, "setitimer") as timer:
            with stage.enforce():
                with stage.score_deadline(10) as deadline:
                    self.assertEqual(deadline, self.now + 10)
                    self.now += 9
                self.now += 90.875
                with stage.score_deadline(2380) as deadline:
                    self.assertEqual(deadline - self.now, 0.125)
            self.assertEqual([c.args[1] for c in timer.call_args_list], [100, 10, 91, 0])

    def test_expired_stage_interrupts_blocking_work_and_restores_handler(self):
        prior = budget.signal.getsignal(budget.signal.SIGALRM)
        stage = budget.Stage("fit", 0.02, 0)
        with self.assertRaisesRegex(TimeoutError, "fit"), stage.enforce():
            budget.time.sleep(1)
        self.assertEqual(budget.signal.getsignal(budget.signal.SIGALRM), prior)
        self.assertEqual(budget.signal.getitimer(budget.signal.ITIMER_REAL)[0], 0)

    def test_token_usage_is_recorded_without_stopping_the_session(self):
        reply = dict(
            model=MODEL, type="message", content=[], usage=dict(input_tokens=90000, output_tokens=32000)
        )
        upstream = Mock(return_value=reply)
        request = dict(
            model=MODEL, messages=[dict(role="user", content="study")], tools=[dict(name=t) for t in TOOLS]
        )
        with Bridge(self.folder, "study", None, upstream) as bridge:
            bridge.system = "tools"
            for _ in range(10):
                bridge.dispatch(request)
        logged = (self.folder / "responses.jsonl").read_text().splitlines()
        self.assertEqual(sum(json.loads(row)["usage"]["output_tokens"] for row in logged), 320000)
