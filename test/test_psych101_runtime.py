"""Synthetic controls for the versioned runner, without a real mount or paid model."""

import math
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


from scripts import psych101_run as run
from scripts.psych101_client import TOOLS
from scripts import psych101_storage as storage
from scripts.psych101_runtime import runtime
import score_isolated as scoring
from behavior_baselines import events as lottery_events, WULFF
from scripts.psych101_runtime.evaluate import conditional_summary


class Storage(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.team = Path(temp.name).resolve()
        self.site = self.team / "04_collab/handoffs"
        self.site.mkdir(parents=True, mode=0o700)
        (self.site / "FORMAT").write_text("brainbench/team-handoff/1\n")
        self.home = self.site / f"owner-{os.getuid()}"
        self.claim = self.team / "02_runs/psychology/example/arm/run-id"

    @patch("scripts.psych101_storage.subprocess.check_output", return_value="ceph\n")
    def test_all_formal_outputs_use_the_same_owner_directory(self, _):
        dest, team = storage.resolve_output("run", None, self.claim, None)
        self.assertEqual(team, self.team)
        self.assertEqual(dest, self.home / "psychology/runs")
        for d in [dest, dest.parent, self.home]:
            self.assertEqual(d.stat().st_mode & 0o077, 0)
        for phase in ("evaluate", "draft"):
            self.assertEqual(storage.resolve_output(phase, None, None, team), (dest, team))
        with self.assertRaises(ValueError):
            storage.resolve_output("run", self.team / "other", self.claim, team)
        with self.assertRaises(ValueError):
            storage.resolve_output("run", None, self.claim, self.site)
        self.assertEqual(
            storage.resolve_output("smoke", self.team / "demo", None, None), (self.team / "demo", None)
        )

    @patch("scripts.psych101_storage.subprocess.check_output", return_value="overlay\n")
    def test_no_silent_fallback_to_root_disk(self, _):
        with self.assertRaisesRegex(ValueError, "CephFS"):
            storage.resolve_output("run", None, self.claim, None)
        self.assertFalse(self.home.exists())

    @patch("scripts.psych101_storage.subprocess.check_output", return_value="ceph\n")
    def test_no_shared_private_directory_or_link(self, _):
        self.home.mkdir()
        self.home.chmod(0o750)
        with self.assertRaises(ValueError):
            storage.controlled_runs(self.team)
        self.home.rmdir()
        self.home.symlink_to(self.team)
        with self.assertRaises(ValueError):
            storage.controlled_runs(self.team)

    @patch("scripts.psych101_storage.subprocess.check_output", return_value="ceph\n")
    def test_archive_reads_back_only_a_complete_trace(self, _):
        root = storage.controlled_runs(self.team)
        a = root / "complete"
        a.mkdir()
        (a / "trajectory.jsonl").write_text(
            '{"type":"thread.started","thread_id":"one"}\n'
            '{"type":"item.completed","item":{"type":"agent_message","text":"fixture"}}\n'
            '{"type":"turn.completed"}\n'
        )
        event = run.archive(a, run.FLASH[0], self.team)
        self.assertEqual(run.digest(a / "trajectory.jsonl"), event["raw_sha256"])
        archived = storage.trace_area(self.team) / (event["raw_sha256"] + ".jsonl")
        self.assertEqual(archived.read_bytes(), (a / "trajectory.jsonl").read_bytes())
        self.assertFalse(archived.stat().st_mode & 0o077)
        b = root / "damaged"
        b.mkdir()
        (b / "trajectory.jsonl").write_bytes(b'{"type":')
        with self.assertRaises(ValueError):
            run.archive(b, run.FLASH[0], self.team)
        self.assertEqual(list(archived.parent.iterdir()), [archived])


class Runtime(unittest.TestCase):
    def test_translator_is_bundled_and_limited_to_workspace_tools(self):
        module = run.translator()
        self.assertEqual(Path(module.__file__).resolve(), runtime.CODE.parent / "flash_messages.py")
        for name in ("shell", "submit", "run_python"):
            with self.subTest(name=name), self.assertRaises(module.ProtocolError):
                module.translate_request(
                    dict(model=run.MODEL, tools=[{"type": "function", "name": name}]),
                    allowed_tools=TOOLS,
                )

    def test_code_and_no_local_sandbox_in_module_search(self):
        files = runtime.source_hashes()
        self.assertIn("scripts/flash_messages.py", files)
        for f in ("box.py", "workspace.py", "evaluate.py", "fit_mcp.py"):
            self.assertIn("scripts/psych101_runtime/" + f, files)
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp).resolve()
            (d / "box.py").write_text("raise SystemExit(1)")
            with self.assertRaises(ValueError):
                runtime.box(d, "fit", 65013)
            d.chmod(0o555)
            try:
                cmd = runtime.box(d, "fit", 65013)
                self.assertIn(str(runtime.CODE / "box.py"), cmd["args"])
                self.assertNotIn(str(d / "box.py"), cmd["args"])
                self.assertTrue(cmd["close_fds"])
                self.assertNotIn("DEEPSEEK_API_KEY", cmd["env"])
            finally:
                d.chmod(0o700)

    def test_byte_contract_and_conditional_forecast(self):
        self.assertEqual(len(scoring.checked_byte_distribution([1 / 257] * 257)), 257)
        for dist in ([0.5, 0.5], [0.0] * 257, [float("nan")] * 257):
            with self.assertRaises(ValueError):
                scoring.checked_byte_distribution(dist)
        result = conditional_summary([(3, 1, 1.2), (1, 1, 0.8), (0, 0, 0)])
        self.assertEqual((result["n"], result["participants"], result["observed"]), (4, 2, 0.5))
        self.assertAlmostEqual(result["expected"], 0.5)

    def test_wulff_legal_lottery_comparison_excludes_stop_only(self):
        trial = (
            "lotteries by pressing X or Y, stop sampling by pressing Z. "
            "You press <<Y>>. You press <<Z>> to stop sampling and then press <<X>>."
        )
        events = list(lottery_events(WULFF, trial))
        p = [0.0] * 257
        p[ord("X")], p[ord("Y")], p[ord("Z")] = 0.2, 0.3, 0.5
        self.assertAlmostEqual(scoring.lottery_loss(events[0], p, 0, 1), -math.log(0.6))
        self.assertIsNone(scoring.lottery_loss(events[1], p, 0, 1))
        self.assertEqual(scoring.lottery_loss(events[2], p, 0, 1), 1)
