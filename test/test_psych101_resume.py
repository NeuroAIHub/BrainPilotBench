"""Use the installed clients with synthetic workspaces and a loopback-only mock provider."""

import csv
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import psych101_client as client, research_session as sessions
from scripts.psych101_runtime import fixture
from scripts.psych101_runtime.protocol import profile


class ResumeGuard(unittest.TestCase):
    def test_policy_reads_exact_committed_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            path = root / sessions.POLICY
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(dict(message="Keep going.")))

            def git(*args):
                return subprocess.check_output(["git", "-C", root, *args])

            git("init", "-q")
            git("add", sessions.POLICY)
            git(
                "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "test"
            )
            meta = sessions.policy(root)
            self.assertEqual(meta["message"], "Keep going.")
            self.assertEqual(meta["skill_commit"], git("rev-parse", "HEAD").decode().strip())
            path.write_text(json.dumps(dict(message="Keep going. Please submit.")))
            with self.assertRaisesRegex(ValueError, "uncommitted"):
                sessions.policy(root)

    def test_missing_or_unclosed_segment_cannot_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp).resolve()
            opts = dict(authorization="a" * 64)
            with sessions.Segment(d, d, {}, 40) as run:
                self.assertTrue(run.path.is_dir())
                with self.assertRaises(BlockingIOError), sessions.Segment(d, d, {}, 40, opts):
                    pass
            with self.assertRaises(OSError), sessions.Segment(d, d, {}, 40, opts):
                pass

    def test_wrong_message_or_missing_history(self):
        s = sessions.Segment(Path("/unused"), None, {}, 20, dict(message="Resume."))
        s.record = {}
        msg = dict(role="user", content="Resume.")
        for bad in [[msg], [msg, dict(msg, content="Resume. Save it.")]]:
            with self.assertRaises(ValueError):
                s.confirm(bad)


@unittest.skipUnless(
    os.environ.get("BPB_TEST_INTERNAL") and os.environ.get("BPB_PSYCH101_RUNTIME"),
    "needs the installed clients, data-free fixture libraries and Internal policy",
)
class ClientRoundTrip(unittest.TestCase):
    def test_client_resume(self):
        rt = Path(os.environ["BPB_PSYCH101_RUNTIME"])
        skill = Path(os.environ["BPB_TEST_INTERNAL"])
        with fixture.synthetic(rt) as temp:
            root = temp / "resources"
            with (root / "contracts/six-domain-selection.csv").open() as f:
                index = [r["task_id"] for r in csv.DictReader(f)].index(fixture.TASK)
            for arm in ("codex__gpt-6-astra", "codex__kimi-k3.1-pro", "claude-code__opus-5.5"):
                with self.subTest(arm=arm), tempfile.TemporaryDirectory() as tmp:
                    self.exercise(Path(tmp).resolve(), root, rt, index, skill, arm)

    def exercise(self, folder, root, rt, index, skill, arm):
        plan = profile(arm)
        codex = plan["harness"] == "codex"
        cli = rt / "tools/bin" / ("codex" if codex else "claude-2.1.195")
        prompt = "Synthetic research with three Fit tools only."
        args = (
            plan,
            cli,
            root,
            index,
            folder,
            prompt,
            "Use Fit tools.",
            client.translator() if codex else None,
        )
        steps = iter([0, -1, 1, 2, 3, 4])
        meta = sessions.policy(skill)

        def provider(req):
            step = next(steps)
            if step == -1:
                raise client.UpstreamError("Provider HTTP 503")
            history = req.get("input", req.get("messages"))
            if step == 1:
                self.assertIn(meta["message"], json.dumps(history))
                self.assertIn("Saved model.py", json.dumps(history))
            # A failed Claude API turn can itself appear as an assistant error.
            messages = [dict(role="assistant", content="") for _ in range(step)]
            if messages:
                messages[-1]["content"] = history
            model = req["model"]
            if "input" in req:
                t = client.translator()
                response = fixture.mock_message(dict(messages=messages, model=t.MODEL))
                return dict(t.response_from_message(response, {}, {}), model=model)
            return fixture.mock_message(dict(messages=messages, model=model))

        with patch.object(client, "provider", side_effect=AssertionError("no real requests")):
            with self.assertRaises(ValueError):
                client.launch(*args, upstream=provider)
            first = folder / "segments/0001/end.json"
            before = json.loads(first.read_bytes())
            self.assertEqual(before["outcome"], "interrupted")
            self.assertEqual(before["unreported_requests"], 1)
            self.assertTrue(before["native_sha256"])
            options = dict(meta, authorization=sessions.digest(first))
            model = folder / "workspace/model.py"
            model.write_text("tampered")
            with self.assertRaisesRegex(ValueError, "workspace changed"):
                client.launch(*args, upstream=provider, resume=options)
            model.write_text(fixture.MODEL_FILE)
            replies = client.launch(*args, upstream=provider, resume=options)
            self.assertEqual(len(replies), 5)
            self.assertEqual((folder / "workspace/report.md").read_text(), fixture.REPORT)
            second = folder / "segments/0002/end.json"
            after = json.loads(second.read_bytes())
            self.assertEqual(after["session_id"], before["session_id"])
            self.assertEqual(after["outcome"], "completed")
            self.assertTrue(after["response_received"])
            self.assertEqual(after["resume"], options)
            self.assertEqual(after["active_seconds"], before["elapsed_s"] + after["elapsed_s"])
            self.assertEqual(
                after["active_seconds"], json.loads((folder / "elapsed.json").read_bytes())["seconds"]
            )
            self.assertEqual(sessions.digest(first), options["authorization"])
            with self.assertRaises(ValueError):
                client.launch(*args, upstream=provider, resume=options)
