import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from . import broker, runner


class Adapter(unittest.TestCase):
    def test_status(self):
        broker.check_status(200)
        for status in (401, 403, 408, 429, 500, 502, 503, 504, 529):
            with self.assertRaises(broker.Interruption):
                broker.check_status(status)
        for status in (400, 404, 409, 422):
            with self.assertRaises(ValueError):
                broker.check_status(status)
        for url in ("http://example.org", "https://user@example.org", "https://example.org/?key=x"):
            with patch.dict("os.environ", DEEPSEEK_API_URL=url, DEEPSEEK_API_KEY="dummy"):
                with self.assertRaises(ValueError):
                    broker.credentials()

    def test_glm_uses_its_own_provider_and_rejects_flash(self):
        with patch.dict("os.environ", GLM_API_URL="https://glm.invalid", GLM_API_KEY="fixture"):
            self.assertEqual(broker.credentials("glm-5.3"), ("glm.invalid", None, "fixture"))
            with self.assertRaises(ValueError):
                broker.credentials("unregistered")
        with tempfile.TemporaryDirectory() as tmp:
            b = broker.Broker(Path(tmp), "codex", "task", [], None, True, model="glm-5.3")
            self.addCleanup(b.server_close)
            self.addCleanup(b.shutdown)
            with self.assertRaisesRegex(ValueError, "wrong requested model"):
                b.process(dict(model=broker.MODEL))

    def test_rejects_tools_outside_the_alignment_lab(self):
        req = dict(model=broker.MODEL, input=[dict(role="user", content="task")])
        for name in ("mcp__fit__python", "mcp__fit__write_file", "shell"):
            with self.subTest(name=name), self.assertRaises(broker.tr.ProtocolError):
                broker.tr.translate_request(
                    dict(req, tools=[dict(type="function", name=name, parameters={})]),
                    allowed_tools=frozenset(broker.NAMES),
                )

    def test_responses_request_pins_high_and_rejects_conflicts(self):
        request = dict(model=broker.GPT, input=[dict(role="user", content="task")], reasoning=None,
                       tools=[dict(type="function", name=t) for t in broker.NAMES],
                       instructions="allowed tools")
        native = broker.responses_request(request, "task")
        self.assertEqual(native["reasoning"]["effort"], "high")
        self.assertEqual(native["model"], broker.GPT)
        self.assertFalse(native["store"])
        astra = broker.responses_request(dict(request, model=broker.ASTRA), "task")
        self.assertEqual(astra, dict(native, model="gpt-6-astra"))
        with self.assertRaises(ValueError):
            broker.responses_request(dict(request, model=broker.OPUS), "task")
        with self.assertRaises(ValueError):
            broker.responses_request(dict(request, reasoning={"effort": "low"}), "task")
        with self.assertRaises(ValueError):
            broker.responses_request(request, "other")

    def test_plan_arms_and_restricted_harnesses(self):
        self.assertEqual(broker.arm_id("claude-code", broker.OPUS), "claude-code__opus-5.5")
        with self.assertRaises(ValueError):
            broker.arm_id("codex", broker.OPUS)
        with self.assertRaises(ValueError):
            broker.arm_id("claude-code", broker.GPT)
        self.assertEqual(broker.arm_id("codex", broker.ASTRA), "codex__gpt-6-astra")
        with self.assertRaises(ValueError):
            broker.arm_id("claude-code", broker.ASTRA)
        with self.assertRaises(broker.Interruption):
            broker.completed_response(b'data: {"type":"response.created"}\n\n')

    def test_malformed_arguments(self):
        for args in (None, "null", "[]", [], True, "{", '{"x":1,"x":2}'):
            self.assertEqual(broker.arguments(args), {})
        self.assertEqual(broker.arguments('{"code":"pass"}'), dict(code="pass"))
        self.assertEqual(set(broker.NAMES), {"run_python", "submit"})

    def test_multiple_responses_and_null_input(self):
        tools = [dict(type="function", name=n, parameters={"type": "object"}) for n in broker.NAMES]
        req = dict(
            model=broker.MODEL,
            input=[dict(role="user", content="task")],
            tools=tools,
            max_output_tokens=None,
        )
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            b = broker.Broker(folder, "codex", "task", [], None, True)
            self.addCleanup(b.server_close)
            self.addCleanup(b.shutdown)

            def reply(n, native, prefix):
                return dict(
                    type="message",
                    model=broker.MODEL,
                    id=str(n),
                    content=[dict(type="tool_use", id="x", name="run_python", input=None)],
                    role="assistant",
                    stop_reason="tool_use",
                    usage=dict(input_tokens=12, output_tokens=23000),
                )

            with patch.object(broker, "fake", reply):
                for _ in range(3):
                    _, message = b.process(req)
                    self.assertEqual(json.loads(message)["output"][0]["arguments"], "{}")
                self.assertEqual(runner.usage(folder)["token_counts"]["output_tokens"], 69000)
                rows = list(map(json.loads, (folder / "transport.jsonl").read_text().splitlines()))
                self.assertEqual([r["max_tokens"] for r in rows if r["event"] == "request"], [32768] * 3)
                with self.assertRaises(ValueError):
                    b.process(dict(req, input=[dict(role="user", content="changed")]))
