"""Offline workspace and request protocol validation. No live provider or data."""

import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from scripts import psych101_run as run
from scripts import psych101_fit as clock
from scripts.psych101_client import Bridge, MODEL, TOOLS, command
from scripts.psych101_runtime.fixture import MODEL_FILE, TASK
from scripts.psych101_runtime.protocol import FLASH, GLM, GLM_MODEL, PROTOCOL, contracts, enc, profile, sha, claim_for
from scripts.psych101_runtime.workspace import write_file, read_file
from scripts.psych101_domain import Domain


class Workspace(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.task = TASK

    def test_profiles_and_cli_streams(self):
        for arm in FLASH + GLM:
            profile = run.profile(arm)
            self.assertEqual(profile["reasoning_effort"], "default")
            self.assertEqual(profile["extra_args"], [])
            with Bridge(self.root, "text", None, lambda r: None, model=profile["model"]) as b:
                with patch.dict("os.environ", {"DEEPSEEK_API_KEY": "never-forward"}):
                    args, env = command(
                        profile, Path("cli"), self.root, 2, self.root, self.root, b, "tool spec"
                    )
                if arm.startswith("codex"):
                    mcp = json.loads(
                        next(a.split("=", 1)[1] for a in args if str(a).startswith("mcp_servers.fit.args="))
                    )
                else:
                    config = json.loads(args[args.index("--mcp-config") + 1])
                    mcp = config["mcpServers"]["fit"]["args"]
                self.assertEqual(mcp[-1], repr(b.deadline))
                self.assertNotIn("never-forward", env.values())
                self.assertEqual(args[args.index("--model") + 1], profile["model"])
                self.assertNotIn("--effort", args)
                self.assertNotIn("model_reasoning_effort", " ".join(map(str, args)))
                self.assertIn("--json" if arm.startswith("codex") else "stream-json", args)
        with self.assertRaises(ValueError):
            run.profile("unsupported")

    def test_native_arms_and_tool_filtering(self):
        for model in ("gpt-6.1-sol", "gpt-6-astra"):
            plan = profile("codex__" + model)
            self.assertEqual(plan["protocol"], "responses")
            self.assertEqual(plan["extra_args"], ["-c", 'model_reasoning_effort="high"'])
            request = dict(
                model=model, reasoning=None,
                input=[dict(role="user", content="machine"), dict(role="user", content="task")],
                tools=[dict(type="function", name=t) for t in [*TOOLS, "shell"]],
            )
            reply = dict(model=model, object="response", status="completed", output=[],
                         usage=dict(input_tokens=7, output_tokens=1, input_tokens_details=dict(cached_tokens=2)))
            upstream = Mock(return_value=reply)
            with Bridge(self.root, "task", run.translator(), upstream, model=model) as bridge:
                bridge.system = "rules"
                bridge.dispatch(request)
                sent = upstream.call_args.args[0]
                self.assertEqual(sent["input"], request["input"][1:])
                self.assertEqual(sent["instructions"], "rules")
                self.assertEqual({t["name"] for t in sent["tools"]}, TOOLS)
                self.assertFalse(sent["store"])
                self.assertEqual(sent["reasoning"]["effort"], "high")
                self.assertEqual(bridge.receipts[0]["usage"]["input_tokens"], 5)
                for change in [dict(reasoning=dict(effort="low")), dict(input=[]), dict(model=MODEL)]:
                    with self.assertRaises(ValueError):
                        bridge.dispatch(dict(request, **change))
                upstream.assert_called_once()
                for change in [dict(model=MODEL), dict(output=[dict(type="function_call", name="shell")])]:
                    upstream.return_value = dict(reply, **change)
                    with self.assertRaises(ValueError):
                        bridge.dispatch(request)

    def test_opus_and_kimi_profiles(self):
        plan = profile("claude-code__opus-5.5")
        self.assertEqual(plan["model"], "claude-opus-5-5")
        self.assertEqual(plan["extra_args"], ["--effort", "high"])
        for h in ("codex", "claude-code"):
            self.assertEqual(profile(h + "__kimi-k3.1-pro")["extra_args"], [])
        for bad in ("codex__opus-5.5", "claude-code__gpt-6-astra"):
            with self.assertRaises(ValueError):
                profile(bad)

    def test_preflight_rejects_changed_model_prompt_or_tools(self):
        request = dict(
            model=MODEL,
            messages=[dict(role="user", content="exact text")],
            tools=[dict(name=t) for t in TOOLS],
        )

        def forbidden(_):
            self.fail("unverified request reached provider")

        with Bridge(self.root, "exact text", None, forbidden) as b:
            b.system = "test"
            for changes in [
                dict(model="other"),
                dict(tools=[dict(name="shell")]),
                dict(messages=[dict(role="user", content="stale")]),
            ]:
                with self.assertRaises(ValueError):
                    b.dispatch(dict(request, **changes))

    def test_glm_translation_binds_both_model_identities(self):
        translator = run.translator()
        request = dict(model=GLM_MODEL, input="synthetic")
        with self.assertRaises(translator.ProtocolError):
            translator.translate_request(request, allowed_tools=TOOLS)
        native, kinds = translator.translate_request(request, allowed_tools=TOOLS, model=GLM_MODEL)
        self.assertEqual(native["model"], GLM_MODEL)
        reply = dict(model=GLM_MODEL, type="message", content=[], stop_reason="end_turn", usage={})
        result = translator.response_from_message(reply, kinds, model=GLM_MODEL)
        self.assertEqual(result["model"], GLM_MODEL)
        with self.assertRaises(translator.ProtocolError):
            translator.response_from_message(dict(reply, model=MODEL), kinds, model=GLM_MODEL)

    def test_glm_cannot_dispatch_or_accept_flash(self):
        upstream = Mock(return_value=dict(type="message", model=MODEL, content=[]))
        req = dict(model=MODEL, messages=[dict(role="user", content="trial")],
                   tools=[dict(name=t) for t in TOOLS])
        with Bridge(self.root, "trial", None, upstream, model=GLM_MODEL) as b:
            b.system = "tools"
            with self.assertRaisesRegex(ValueError, "请求模型"):
                b.dispatch(req)
            upstream.assert_not_called()
            with self.assertRaisesRegex(ValueError, "返回模型"):
                b.dispatch(dict(req, model=GLM_MODEL))
            self.assertFalse(b.receipts)

    def test_one_raw_session_with_no_free_text_in_events(self):
        path = self.root / "trajectory.jsonl"
        path.write_text(
            '{"type":"thread.started","thread_id":"one"}\n'
            '{"type":"item.completed","item":{"type":"agent_message","text":"not-shared"}}\n'
            '{"type":"turn.completed"}\n'
        )
        event = run.archive(self.root, FLASH[0])
        self.assertEqual(event["raw_sha256"], sha(path.read_bytes()))
        self.assertEqual(
            (self.root / "archive" / (event["raw_sha256"] + ".jsonl")).read_bytes(), path.read_bytes()
        )
        self.assertNotIn("not-shared", (self.root / "trace.json").read_text())
        with path.open("a") as stream:
            stream.write('{"type":"thread.started","thread_id":"two"}\n')
        with self.assertRaises(ValueError):
            run.archive(self.root, FLASH[0])

    def test_missing_score_after_start_does_not_repeat_inference(self):
        domain = Domain.__new__(Domain)
        domain.folder = self.root
        domain.source = self.task
        domain.verify = Mock()
        domain.ev = Mock()
        domain.ev.checkdata.return_value = (None, {})
        (self.root / "frozen-manifest.json").touch()
        (self.root / "test-0.started").touch()
        with self.assertRaisesRegex(ValueError, "先复核"):
            domain.evaluate(["test"])
        domain.ev.score_one.assert_not_called()

    def test_scored_seeds_are_only_verified(self):
        domain = Domain.__new__(Domain)
        domain.folder = self.root
        domain.task = domain.source = TASK
        domain.verify = Mock()
        domain.ev = Mock()
        domain.ev.checkdata.return_value = (None, {"responses": 2, "rows": 1})
        domain.c = Mock()
        domain.c.sha = run.digest
        (self.root / "frozen-manifest.json").write_bytes(b"{}")
        for seed in range(3):
            tag = f"test-{seed}"
            row = dict(task_id=TASK, split="test", seed=seed, participants=1, responses=2, nll=0.25)
            (self.root / (tag + ".json")).write_bytes(enc(row))
            (self.root / (tag + "-sums.npy")).write_bytes(b"loss sums")
            (self.root / (tag + ".receipt.json")).write_bytes(enc(domain.score_receipt("test", seed)))
        before = {f.name: f.stat().st_mtime_ns for f in self.root.iterdir()}
        domain.evaluate(["test"])
        self.assertEqual(before, {f.name: f.stat().st_mtime_ns for f in self.root.iterdir()})
        (self.root / "test-2-sums.npy").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            domain.evaluate(["test"])
        domain.ev.score_one.assert_not_called()

    def test_evaluate_rejects_synthetic_and_text_runs_before_opening_data(self):
        from types import SimpleNamespace

        folder = self.root / "run-example"
        folder.mkdir()
        for info in ({"synthetic": True, "protocol": PROTOCOL}, {"synthetic": False}):
            (folder / "launch.json").write_bytes(enc(dict(info, run_id=folder.name)))
            with self.assertRaisesRegex(ValueError, "Synthetic"):
                run.evaluate(SimpleNamespace(out=self.root, run_id=folder.name))

    def test_real_files_and_rejected_revisions(self):
        call = clock.file_tools(self.root, time.monotonic() + 60)
        self.assertFalse(call("write_file", dict(path="model.py", content=MODEL_FILE))[1])
        self.assertFalse(call("write_file", dict(path="report.md", content="Study"))[1])
        self.assertEqual(read_file(self.root, "model.py"), MODEL_FILE)
        for code in ("", "def bad(", "pass", "Here is the code: " + MODEL_FILE):
            self.assertTrue(call("write_file", dict(path="model.py", content=code))[1])
        self.assertEqual(read_file(self.root, "model.py"), MODEL_FILE)
        self.assertTrue(
            clock.file_tools(self.root, 0)("write_file", dict(path="report.md", content="late"))[1]
        )
        self.assertEqual(read_file(self.root, "report.md"), "Study")

    def test_no_message_submission_or_code_execution(self):
        (self.root / "final.txt").write_text(MODEL_FILE)
        folder = self.root / "workspace"
        folder.mkdir(mode=0o700)
        domain = Domain.__new__(Domain)
        domain.c, domain.ev, domain.source, domain.folder = Mock(), Mock(), TASK, self.root
        with self.assertRaises(FileNotFoundError):
            domain.freeze()
        domain.c.boxargs.assert_not_called()
        write_file(folder, "model.py", "raise RuntimeError('Do not execute on controller')\n" + MODEL_FILE)
        with self.assertRaises(FileNotFoundError):
            domain.freeze()
        domain.c.boxargs.assert_not_called()

    def test_file_boundaries(self):
        other = self.root / "secret"
        other.write_text("private")
        dest = self.root / "report.md"
        for name in ("../secret", "/tmp/x", "train.py", "submission/model.py", "secret"):
            with self.assertRaises(ValueError):
                write_file(self.root, name, "x")
        for link in (os.symlink, os.link):
            link(other, dest)
            with self.assertRaises(ValueError):
                read_file(self.root, "report.md")
            with self.assertRaises(ValueError):
                write_file(self.root, "report.md", "x")
            dest.unlink()
        self.assertEqual(other.read_text(), "private")
        with self.assertRaises(ValueError):
            write_file(self.root, "report.md", "字" * 65536)

    def test_registration_and_duplicate_guard(self):
        tasks = contracts()
        self.assertEqual(len(tasks), 12)
        entry = tasks[TASK]
        arm = FLASH[0]
        path = self.root / "02_runs" / "psychology" / TASK / arm / "run-one"
        path.mkdir(parents=True)
        record = dict(
            domain="psychology",
            task=TASK,
            arm_id=arm,
            task_version=entry["task_version"],
            batch_id="sample",
            prompt_sha256=entry["prompt_sha256"],
            status="CLAIMED",
            run_id=path.name,
            claimant="person",
            trace_policy="archive-v1",
            assessment_policy="contributor-v1",
        )
        (path / "result.json").write_bytes(enc(record))
        ticket = dict(
            protocol=PROTOCOL,
            run_id=path.name,
            profile=profile(arm),
            batch_id="sample",
            claim_sha256=sha(enc(record)),
            **{k: v for k, v in entry.items() if k != "prompt"},
        )
        (path / "bench-registration.json").write_bytes(enc(ticket))
        self.assertEqual(claim_for(path, TASK, arm, entry, self.root), record)
        prior = path.parent / "run-two"
        prior.mkdir()
        (prior / "result.json").write_bytes(
            enc(dict(record, run_id=prior.name, status="REVIEW", test=[0.1]))
        )
        with self.assertRaises(ValueError):
            claim_for(path, TASK, arm, entry, self.root)
        (prior / "result.json").write_bytes(enc(dict(record, run_id=prior.name, status="REVIEW")))
        receipts = self.root / "batches" / "history" / "receipts"
        receipts.mkdir(parents=True)
        proof = receipts / (prior.name + ".verified.json")
        proof.touch()
        with self.assertRaises(ValueError):
            claim_for(path, TASK, arm, entry, self.root / "runs")
        self.assertTrue(proof.exists())
        (self.root / prior.name).mkdir()
        (self.root / prior.name / "frozen-manifest.json").touch()
        with self.assertRaises(ValueError):
            claim_for(path, TASK, arm, entry, self.root)


class SessionClock(unittest.TestCase):
    def test_one_clock_at_return_for_both_backends_including_tool_errors(self):
        outputs = []
        for prefix in ("", "[Session clock at call start: 33m 03s left]\n"):
            worker = Mock(return_value=(prefix + "result", True))
            invoke = clock.timed_worker(worker, 3700, 720)
            with patch.object(clock.time, "monotonic", side_effect=[100, 161]):
                text, failed = invoke(2, "code")
            worker.assert_called_once_with(2, "code", timeout=720)
            self.assertTrue(failed)
            self.assertIn("58m 59s left", text)
            self.assertEqual(text.count("[Session clock"), 1)
            self.assertTrue(text.endswith("\nresult"))
            outputs.append(text)
        self.assertEqual(*outputs)

    def test_tool_timeout_is_clipped_and_expired_budget_does_not_launch(self):
        worker = Mock(return_value=("ok", False))
        invoke = clock.timed_worker(worker, 800.5, 720)
        with patch.object(clock.time, "monotonic", side_effect=[200.25, 200.5, 801]):
            text, failed = invoke(1, "code")
            self.assertFalse(failed)
            self.assertIn("10m 00s left", text)
            self.assertIn("Save model.py and report.md", text)
            self.assertTrue(invoke(1, "late")[1])
        worker.assert_called_once_with(1, "code", timeout=600.25)
        self.assertNotIn("Save model.py", clock.clock_line(601))

    def test_expired_request_has_no_provider_call(self):
        upstream = Mock()
        with tempfile.TemporaryDirectory() as tmp, Bridge(Path(tmp), "study", None, upstream) as bridge:
            bridge.system = "tools"
            bridge.deadline = 0
            with self.assertRaises(TimeoutError):
                bridge.dispatch(
                    dict(
                        model=MODEL,
                        messages=[dict(role="user", content="study")],
                        tools=[dict(name=t) for t in TOOLS],
                    )
                )
            upstream.assert_not_called()
            self.assertFalse((Path(tmp) / "requests.jsonl").exists())

    def test_provider_socket_uses_remaining_budget(self):
        from scripts.psych101_client import provider

        with (
            patch.dict("os.environ", DEEPSEEK_API_URL="https://example.invalid", DEEPSEEK_API_KEY="dummy"),
            patch("scripts.provider_transport.http.client.HTTPSConnection") as client,
            patch.object(clock.time, "monotonic", side_effect=[99, 99, 99, 601, 601, 601, 700, 700]),
        ):
            response = client.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b"{}"
            provider({}, 700)
            self.assertEqual(client.call_args.kwargs["timeout"], 12)
            client.return_value.sock.settimeout.assert_called_with(540)
            provider({}, 700)
            client.return_value.sock.settimeout.assert_called_with(99)
            with self.assertRaises(TimeoutError):
                provider({}, 700)
            self.assertEqual(client.call_count, 2)
