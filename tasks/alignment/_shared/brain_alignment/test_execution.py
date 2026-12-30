"""Exercise the public runner in isolation using only synthetic activations and a fake Messages service."""

import io
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from . import broker, grading, official, release, runner, wire
from scripts import research_session as rs
from . import test_runtime as fixture


def temporary_settings(root, model, harness):
    exchange = root / "exchange"
    runtime = root / "runtime"
    for d in (exchange, runtime):
        d.mkdir(mode=0o700)
    key = root / "operator.key"
    key.write_bytes(os.urandom(32))
    key.chmod(0o600)
    return SimpleNamespace(
        model=model,
        harness=harness,
        exchange=exchange,
        runtime=runtime,
        key_file=key,
        retries=1,
        dev_sha256="a" * 64,
        owner_sha256="b" * 64,
    )


def local(a):
    out = io.StringIO()
    with redirect_stdout(out):
        release.local(a)
    a.run_id = out.getvalue().strip()
    return wire.registration(a.exchange, a.run_id, wire.key_bytes(a.key_file), release.metadata())


class Files(unittest.TestCase):
    def test_export_and_local_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            a = temporary_settings(root, "alexnet", "codex")
            folder, ticket = local(a)
            release.export(root / "bundle")
            info = wire.load(root / "bundle/release.json")
            self.assertEqual(len(info["tasks"]), 12)
            self.assertIsNone(info["limits"]["calls"])
            self.assertIsNone(info["limits"]["token_budget"])
            self.assertEqual(info["limits"]["seconds"], 2700)
            self.assertEqual(len(info["profiles"]), 9)
            for k, v in {
                "release_sha256": "0" * 64,
                "prompt": "other",
                "target": "gpt2",
                "task": "fixed-layer",
                "profile": {},
                "development_manifest": "x",
                "attempts": [],
            }.items():
                with self.subTest(field=k), self.assertRaises(ValueError):
                    wire.verify(dict(ticket, **{k: v}), info, a.run_id)
            with self.assertRaises(ValueError):
                wire.verify(ticket, info, "run-111111111111")
            file = folder / "registration.json"
            doc = wire.load(file)
            doc["body"]["owner_manifest"] = "e" * 64
            wire.put(file, doc, replace=True)
            with self.assertRaises(ValueError):
                runner.start(a)
            self.assertFalse((folder / a.run_id).exists())

    def test_spent_registration_and_unknown_grade(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = temporary_settings(Path(tmp).resolve(), "distilgpt2", "codex")
            folder, ticket = local(a)
            marker = folder / a.run_id
            marker.mkdir(mode=0o700)
            with self.assertRaises(ValueError):
                runner.start(a)
            binding = wire.binding(ticket, ticket["attempts"][0])
            key = wire.key_bytes(a.key_file)
            self.assertEqual(grading.begin(marker, binding, key), 1)
            with self.assertRaises(ValueError):
                grading.begin(marker, binding, key)

    def test_version_and_policy_tampering(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = temporary_settings(Path(tmp).resolve(), "alexnet", "codex")
            folder, ticket = local(a)
            with (
                patch.object(
                    release, "metadata", return_value=dict(release.metadata(), runtime_sha256="0" * 64)
                ),
                patch.object(runner, "metadata", release.metadata),
            ):
                with self.assertRaisesRegex(ValueError, "release"):
                    runner.start(a)
            with self.assertRaises(ValueError):
                wire.receive(folder / "registration.json", "registration", os.urandom(32))
            with (
                patch.object(runner.subprocess, "check_output", return_value="codex-cli 0.0.0"),
                self.assertRaisesRegex(ValueError, "version"),
            ):
                runner.verify_version("codex", ticket["profile"])
            self.assertEqual(list(a.runtime.iterdir()), [])

    def test_exit_precedence(self):
        self.assertEqual(runner.decision(True, "completed"), "SEALED")
        self.assertEqual(runner.decision(True, "upstream"), "INTERRUPTED")
        self.assertEqual(runner.decision(True, "deadline"), "DEADLINE")
        self.assertEqual(runner.decision(True, "local"), "INFRA")
        self.assertEqual(runner.decision(False, "completed", True), "INVALID")
        self.assertEqual(runner.decision(False, "completed"), "STOPPED")
        self.assertEqual(runner.decision(False, "local"), "INFRA")
        self.assertEqual(runner.decision(False, "deadline"), "DEADLINE")
        self.assertEqual(runner.decision(False, "upstream"), "INTERRUPTED")


def simulate(a, case):
    """Only this test module substitutes the provider. Real launcher, broker and isolated lab."""
    continuing = getattr(a, "action", None) == "resume"
    if case == "interruption":
        sequence = iter([1, 2] if continuing else [0, -1])
    elif case == "late" and continuing:
        sequence = iter([2])
    else:
        sequence = iter([0, 1, 2])

    def fake_service(request, **options):
        n = next(sequence)
        if n == -1:
            broker.check_status(503)
        if n == 2 and case == "late" and not continuing:
            broker.check_status(503)
        native = request["model"] in broker.RESPONSES_MODELS
        if native:
            request = dict(request, messages=request["input"])
        if continuing and ((n == 1 and case == "interruption") or case == "late"):
            # The previous tool return precedes the sole continuation message.
            request = dict(request, messages=[dict(content=request["messages"])])
        msg = broker.fake(n, request, "" if a.harness == "codex" else "mcp__lab__")
        if n == 1:
            block = msg["content"][0]
            block["input"]["source"] = fixture.SOURCE
            if case == "stop":
                # A last message containing source is still not a submission.
                msg.update(content=[dict(type="text", text=fixture.SOURCE)], stop_reason="end_turn")
            if case == "invalid":
                block["input"]["source"] = fixture.SOURCE.replace(
                    "return layers[ref]", "return layers[ref]+len(layers[ref])"
                )
        if native:
            response = broker.tr.response_from_message(dict(msg, model=broker.MODEL), {}, {})
            return dict(response, model=request["model"])
        return msg

    with (
        patch.object(broker, "upstream", fake_service),
        patch.object(broker, "credentials"),
        patch.object(
            broker.http.client.HTTPSConnection,
            "connect",
            side_effect=AssertionError("no external service"),
        ),
    ):
        return runner.start(a)


@unittest.skipUnless(
    all(os.environ.get(k) for k in ("ALIGNMENT_TEST_UIDS", "CODEX_BIN", "CLAUDE_BIN")),
    "requires both local CLIs and two dedicated sandbox UIDs",
)
class CliTest(unittest.TestCase):
    def exercise(self, harness, model, case, agent=broker.MODEL, *, rollout_only=False):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            a = temporary_settings(root, model, harness)
            a.agent_model = agent
            a.uid, grade_uid = map(int, os.environ["ALIGNMENT_TEST_UIDS"].split(","))
            a.cli = Path(os.environ["CODEX_BIN" if harness == "codex" else "CLAUDE_BIN"])
            a.data = root / "dev"
            a.manifest = root / "dev.json"
            a.dev_sha256, a.owner_sha256 = fixture.fixture(root, model)
            folder, ticket = local(a)
            outcome = simulate(a, case)
            with self.assertRaises(ValueError):
                runner.start(a)
            self.assertEqual(len(list(a.runtime.iterdir())), 1)
            if case in ("interruption", "late"):
                self.assertEqual(outcome, "INTERRUPTED")
                first = wire.load(a.runtime / a.run_id / "session.json")
                self.assertIsNone(first["seal"])
                self.assertFalse((folder / a.run_id / "score.json").exists())
                if rollout_only:
                    home = a.runtime / a.run_id / "client-home"
                    saved = home.rename(root / "saved-client")
                    (rollout,) = (saved / "sessions").glob("**/rollout-*.jsonl")
                    restored = home / rollout.relative_to(saved)
                    home.mkdir(mode=0o700)
                    restored.parent.mkdir(parents=True)
                    shutil.copyfile(a.runtime / a.run_id / "trajectory.jsonl", restored)
                a.action = "resume"
                a.authorize_resume = first["checkpoint"]
                opts = dict(
                    authorization=a.authorize_resume,
                    message="Continue the original task.",
                    skill_commit="a" * 40,
                )
                if os.getenv("BPB_TEST_INTERNAL"):
                    opts.update(rs.policy(Path(os.environ["BPB_TEST_INTERNAL"])))
                with patch.object(rs, "resume_options", return_value=opts):
                    outcome = simulate(a, case)
                    with self.assertRaises(ValueError):
                        simulate(a, case)
                second = wire.load(a.runtime / a.run_id / "session.json")
                self.assertTrue(second["native_session_resumed"])
                self.assertEqual(second["previous_session"], wire.fingerprint(first))
                self.assertGreater(second["seconds"], first["seconds"])
            ref = ticket["attempts"][0]
            rid = ref["run_id"]
            d = a.runtime / rid
            session = wire.load(d / "session.json")
            self.assertEqual(session["returned_model"], agent)
            if case == "stop":
                self.assertEqual(outcome, "STOPPED")
                self.assertFalse((d / "episode/seal.json").exists())
                return
            self.assertEqual(outcome, "SEALED")
            a.uid = grade_uid
            a.data = root / "owner"
            a.manifest = root / "owner.json"
            a.assemblies = root
            a.sha256 = a.owner_sha256
            a.run = d / "episode"
            a.out = d / "grade.json"
            a.authorize_seal = "f" * 64
            with self.assertRaises(ValueError):
                grading.evaluate(a)
            a.authorize_seal = session["seal_sha256"]
            if case == "late":
                with patch.object(official, "measure", side_effect=RuntimeError("environment")):
                    with self.assertRaises(RuntimeError):
                        grading.evaluate(a)
                self.assertFalse((folder / rid / "score.json").exists())
            with patch.object(official, "measure", return_value=(0.05, 0.1)):
                with redirect_stdout(io.StringIO()):
                    status = grading.evaluate(a)
                self.assertEqual(status, "AGENT_FAIL" if case == "invalid" else "PASS")
            receipt = wire.bound(
                folder / rid / "score.json",
                "score",
                wire.binding(ticket, ref),
                wire.key_bytes(a.key_file),
            )
            self.assertEqual(receipt["status"], status)
            with self.assertRaises(ValueError):
                grading.evaluate(a)

    def test_original_serve_and_grade_contract(self):
        from .session import Lab

        u, v = map(int, os.environ["ALIGNMENT_TEST_UIDS"].split(","))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            model = "distilgpt2"
            dev, owner = fixture.fixture(root, model)
            lab = Lab.create(root / "session", model, u, root / "dev", root / "dev.json", dev)
            self.assertEqual(lab.execute("submit", dict(source=fixture.SOURCE, report="baseline"))[0], 0)
            a = SimpleNamespace(
                exchange=None,
                key_file=None,
                run_id=None,
                authorize_seal=None,
                run=lab.root,
                uid=v,
                data=root / "owner",
                manifest=root / "owner.json",
                sha256=owner,
                assemblies=root,
                out=root / "first.json",
            )
            with (
                patch.object(official, "measure", return_value=(0.1, 0.05)),
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(grading.evaluate(a), "PASS")
                a.out = root / "renamed.json"
                with self.assertRaises(ValueError):
                    grading.evaluate(a)

    def test_both_clients_resume_and_grade(self):
        self.exercise("codex", "distilgpt2", "interruption")
        self.exercise("claude-code", "alexnet", "interruption")

    def test_codex_restores_the_original_native_rollout_without_sqlite(self):
        self.exercise("codex", "distilgpt2", "interruption", "glm-5.3", rollout_only=True)

    def test_glm_both_clients(self):
        self.exercise("codex", "distilgpt2", "normal", "glm-5.3")
        self.exercise("claude-code", "alexnet", "normal", "glm-5.3")

    def test_native_responses_arms(self):
        for agent in broker.RESPONSES_MODELS:
            with self.subTest(agent=agent):
                self.exercise("codex", "distilgpt2", "normal", agent)

    def test_new_messages_arms(self):
        self.exercise("codex", "distilgpt2", "normal", broker.KIMI)
        self.exercise("claude-code", "alexnet", "normal", broker.KIMI)
        self.exercise("claude-code", "distilgpt2", "normal", broker.OPUS)

    def test_voluntary_stop(self):
        self.exercise("claude-code", "alexnet", "stop")

    def test_invalid_after_sealing(self):
        self.exercise("codex", "distilgpt2", "invalid")

    def test_seal_survives_disconnect(self):
        self.exercise("codex", "distilgpt2", "late")
