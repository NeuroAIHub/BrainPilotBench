"""Opt-in long-idle integration checks. Only a synthetic local provider is reachable."""

import http.client
import http.server
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from scripts import flash_messages, psych101_client
from scripts.psych101_runtime import fixture
from scripts.psych101_runtime.protocol import profile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tasks/alignment/_shared"))
from brain_alignment import broker, client, session

MODEL = "glm-5.3"


class LocalProvider(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        test = self.server.test
        test.assertEqual(self.path, "/v1/messages")
        test.assertEqual(self.headers["x-api-key"], "fixture")
        test.assertEqual(request["model"], MODEL)
        test.assertIs(request["stream"], True)
        n = len(test.attempts)
        test.attempts.append(request)
        if not n:
            self.send_response(429)
            self.send_header("Retry-After", "2")
            self.end_headers()
            return
        if n == 1:
            test.assertEqual(request, test.attempts[0])
        if test.psych:
            msg = fixture.mock_provider(request)
            if n == 1:
                time.sleep(test.delay)
        else:
            msg = broker.fake(n - 1, request, "mcp__lab__")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.end_headers()
        for index, event in enumerate(flash_messages.sse(msg)):
            self.wfile.write(event)
            self.wfile.flush()
            if not test.psych and n == 1 and index == 2:
                time.sleep(test.delay)


@unittest.skipUnless(
    os.getenv("BPB_TEST_STREAM_DELAY") and os.getenv("BPB_PSYCH101_RUNTIME"),
    "requires the pinned CLI and an explicit local stream delay in seconds",
)
class ClaudeKeepalive(unittest.TestCase):
    def setUp(self):
        self.delay = float(os.environ["BPB_TEST_STREAM_DELAY"])
        self.assertTrue(0 < self.delay < 530)
        self.rt = Path(os.environ["BPB_PSYCH101_RUNTIME"])
        self.cli = self.rt / "tools/bin/claude-2.1.195"
        self.attempts = []
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(folder) / "run"
        self.root.mkdir(mode=0o700)
        server = self.enterContext(http.server.HTTPServer(("127.0.0.1", 0), LocalProvider))
        server.test = self
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

        def loopback(host, port, *, timeout, context):
            self.assertEqual((host, port), server.server_address)
            self.assertTrue(context.check_hostname)
            return http.client.HTTPConnection(host, port, timeout=timeout)

        self.enterContext(
            patch.dict(
                os.environ, GLM_API_URL=f"https://127.0.0.1:{server.server_port}", GLM_API_KEY="fixture"
            )
        )
        self.enterContext(patch.object(http.client, "HTTPSConnection", loopback))

    def check_delivery(self, expected):
        rows = [json.loads(line) for line in (self.root / "transport.jsonl").read_bytes().splitlines()]
        types = [row["event"] for row in rows]
        self.assertEqual(types.count("rate_limited"), 1)
        self.assertEqual(types.count("recovered"), 1)
        self.assertEqual(len(self.attempts), expected + 1)
        streams = [row for row in rows if row["event"] == "claude_stream"]
        self.assertEqual(len(streams), expected)
        self.assertTrue(all(r["completed"] and r["frames"] and not r["client_disconnected"] for r in streams))
        first = streams[0]
        self.assertGreaterEqual(first["elapsed_s"], self.delay + 2)
        self.assertGreaterEqual(first["pings"], max(1, int(self.delay // 10)))
        if self.psych:
            self.assertGreaterEqual(first["first_event_s"], self.delay)
        elif self.delay >= 30:
            self.assertLess(first["first_event_s"], self.delay)
        print(
            json.dumps(
                dict(
                    domain="psych" if self.psych else "alignment",
                    first=first,
                    requests=expected,
                    posts=len(self.attempts),
                )
            ),
            flush=True,
        )

    def test_alignment_paused_tool_stream(self):
        self.psych = False
        seen = []

        def execute(name, args):
            seen.append(name)
            return 0, "score 2718" if name == "run_python" else "Submission frozen"

        client.run_cli(
            "claude-code",
            self.cli,
            self.root,
            "Synthetic test of the two lab tools.",
            session.TOOLS,
            execute,
            model=MODEL,
        )
        self.assertEqual(seen, ["run_python", "submit"])
        self.check_delivery(3)

    def test_psych_delayed_headers(self):
        self.psych = True
        import csv

        with fixture.synthetic(self.rt) as temp:
            root = temp / "resources"
            with (root / "contracts/six-domain-selection.csv").open() as f:
                index = [r["task_id"] for r in csv.DictReader(f)].index(fixture.TASK)
            replies = psych101_client.launch(
                profile("claude-code__glm-5.3"),
                self.cli,
                root,
                index,
                self.root,
                "Synthetic research with three Fit tools.",
                "Use Fit tools only.",
                None,
            )
        self.assertEqual(len(replies), 5)
        self.assertEqual((self.root / "workspace/model.py").read_text(), fixture.MODEL_FILE)
        self.assertEqual((self.root / "workspace/report.md").read_text(), fixture.REPORT)
        self.check_delivery(5)
