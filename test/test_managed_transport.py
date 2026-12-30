"""No provider credentials or external network. Exercise both loopback HTTP handlers."""

from contextlib import contextmanager
import http.client
import io
import json
import os
import socket
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from scripts import messages_stream as sse, provider_transport as tx, psych101_client as psych

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tasks/alignment/_shared"))
from brain_alignment import broker

GLM = "glm-5.3"


def frames(tool, model=GLM):
    return [
        dict(
            type="message_start",
            message=dict(
                type="message",
                id="m1",
                role="assistant",
                model=model,
                content=[],
                usage=dict(input_tokens=31, cache_read_input_tokens=17, output_tokens=1),
            ),
        ),
        dict(type="content_block_start", index=0, content_block=dict(type="text", text="")),
        dict(type="content_block_delta", index=0, delta=dict(type="text_delta", text="进度")),
        dict(type="content_block_stop", index=0),
        dict(
            type="content_block_start",
            index=1,
            content_block=dict(type="tool_use", name=tool, id="call1", input={}),
        ),
        dict(
            type="content_block_delta", index=1, delta=dict(type="input_json_delta", partial_json='{"code":')
        ),
        dict(
            type="content_block_delta",
            index=1,
            delta=dict(type="input_json_delta", partial_json='"print(1)"}'),
        ),
        dict(type="content_block_stop", index=1),
        dict(type="message_delta", delta=dict(stop_reason="tool_use"), usage=dict(output_tokens=42)),
        dict(type="message_stop"),
    ]


class Response(io.BytesIO):
    def __init__(self, data, *, status=200, mime="text/event-stream", retry=None):
        super().__init__(data)
        self.status, self.mime, self.retry = status, mime, retry
        self.length = None

    def getheader(self, key, default=None):
        return {"Content-Type": self.mime, "Retry-After": self.retry}.get(key, default)


def upstream(reply):
    con = Mock()
    con.getresponse.return_value = reply
    return con


class Bridges(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(
            patch.dict(os.environ, GLM_API_URL="https://example.invalid", GLM_API_KEY="fake-key")
        )
        self.https = self.enterContext(patch("http.client.HTTPSConnection"))
        self.enterContext(patch.object(sse, "PING_SECONDS", 0.05))

    @contextmanager
    def connect(self, kind):
        root = self.root / kind
        root.mkdir()
        if kind == "psych":
            server = psych.Bridge(root, "trial", None, None, model=GLM)
            server.system = "Fit"
            thread = threading.Thread(
                target=server.serve_forever, kwargs=dict(poll_interval=0.01), daemon=True
            )
            thread.start()
            tools = psych.TOOLS
        else:
            server = broker.Broker(root, "claude-code", "trial", [], None, model=GLM)
            tools = ["mcp__lab__" + t for t in broker.NAMES]
        body = dict(
            model=GLM,
            messages=[dict(role="user", content="trial")],
            stream=True,
            tools=[dict(name=t) for t in sorted(tools)],
        )
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=4)
        try:
            conn.request("POST", "/v1/messages", json.dumps(body), {"x-api-key": server.secret})
            result = conn.getresponse()
            self.assertEqual(result.status, 200)
            self.assertEqual(result.getheader("Content-Type"), "text/event-stream")
            self.assertIsNone(result.getheader("Content-Length"))
            yield server, result
        finally:
            conn.close()
            server.shutdown()
            server.server_close()

    def test_early_headers_live_delta_heartbeat_and_receipt(self):
        for kind, tool in [("psych", psych.TOOL), ("align", "mcp__lab__run_python")]:
            with self.subTest(kind=kind):
                events = frames(tool)
                headers, more = threading.Event(), threading.Event()

                class Slow(Response):
                    def readline(inner, *args):
                        if inner.tell() == cutoff:
                            self.assertTrue(more.wait(4))
                        return super().readline(*args)

                data = b"".join(sse.frame(row).replace(b"\n", b"\r\n") for row in events)
                cutoff = data.index(b"event: content_block_stop")
                con = upstream(None)

                def getresponse():
                    self.assertTrue(headers.wait(4))
                    return Slow(data)

                con.getresponse.side_effect = getresponse
                self.https.return_value = con
                try:
                    with self.connect(kind) as (server, response):
                        iterator = sse.events(response, time.monotonic() + 5)
                        self.assertEqual(next(iterator)["type"], "ping")
                        self.assertEqual(next(iterator)["type"], "ping")
                        headers.set()
                        actual = []
                        while len(actual) < 3:
                            row = next(iterator)
                            if row["type"] != "ping":
                                actual.append(row)
                        self.assertEqual(actual, events[:3])
                        self.assertEqual(next(iterator)["type"], "ping")
                        more.set()
                        for row in iterator:
                            if row["type"] != "ping":
                                actual.append(row)
                            if row["type"] == "message_stop":
                                break
                        self.assertEqual(actual, events)
                        self.assertFalse(server.failed)
                        self.assertTrue(json.loads(con.request.call_args.args[2])["stream"])
                finally:
                    headers.set()
                    more.set()
                files = list((self.root / kind).glob("*.jsonl"))
                rows = [json.loads(line) for f in files for line in f.read_bytes().splitlines()]
                uses = [r["usage"] for r in rows if "usage" in r]
                self.assertEqual(len(uses), 1)
                self.assertEqual(
                    [uses[0][k] for k in ("input_tokens", "cache_read_input_tokens", "output_tokens")],
                    [31, 17, 42],
                )
                self.assertTrue(
                    any(r["event"] == "claude_stream" and r["pings"] >= 3 for r in rows if "event" in r)
                )
                self.assertNotIn("fake-key", str(rows))

    def test_incomplete_stream_never_closes_tool_or_reposts(self):
        for kind, tool in [("psych", psych.TOOL), ("align", "mcp__lab__submit")]:
            con = upstream(Response(b"".join(map(sse.frame, frames(tool)[:-1]))))
            self.https.return_value = con
            with self.connect(kind) as (server, response):
                data = response.read()
                self.assertIn(b"event: error", data)
                self.assertNotIn(b"message_stop", data)
                self.assertEqual(data.count(b"event: content_block_stop"), 1)
                self.assertNotIn(b"HTTP/", data)
                self.assertTrue(server.failed)
                self.assertIsNotNone(server.interruption)
                self.assertFalse(server.receipts if kind == "psych" else server.usage)
            con.request.assert_called_once()

    def test_invalid_id_tool_and_provider_error_do_not_escape(self):
        for kind, events in [
            ("psych", frames(psych.TOOL, "other")),
            ("align", frames("shell")),
        ]:
            self.https.return_value = upstream(Response(b"".join(map(sse.frame, events))))
            with self.connect(kind) as (_, response):
                data = response.read()
                self.assertIn(b"event: error", data)
                self.assertNotIn(b"other", data)
                self.assertNotIn(b"shell", data)
                self.assertNotIn(b"message_stop", data)

    def test_retry_after_before_first_frame_and_single_json_fallback(self):
        for kind, tool in [("psych", psych.TOOL), ("align", "mcp__lab__submit")]:
            x = frames(tool)[0]["message"]
            x.update(content=[dict(type="text", text="json")], stop_reason="end_turn")
            first = upstream(Response(b"", status=429, retry="7"))
            second = upstream(Response(json.dumps(x).encode(), mime="application/json"))
            self.https.side_effect = [first, second]
            with (
                patch.object(tx.HTTPS, "cooldown", return_value=0),
                patch.object(tx.HTTPS, "wait", autospec=True) as wait,
                self.connect(kind) as (_, response),
            ):
                data = response.read()
                self.assertIn(b"event: message_stop", data)
                self.assertEqual(data.count(b"event: message_start"), 1)
                self.assertEqual(wait.call_args.args[1], 7)
                self.assertEqual(first.request.call_args, second.request.call_args)
                self.assertEqual(first.request.call_count, 1)
                self.assertEqual(second.request.call_count, 1)

    def test_alignment_glm_retries_only_explicit_rate_limits(self):
        for status in [401, 403, 408, 500, 503, 529]:
            con = upstream(Response(b"", status=status))
            self.https.return_value = con
            with self.assertRaises(broker.Interruption):
                broker.upstream(dict(model=GLM))
            con.request.assert_called_once()
        con = upstream(Response(b"", status=429))
        self.https.return_value = con
        with (
            patch.object(tx.time, "sleep") as sleep,
            patch.object(tx.random, "uniform", return_value=1),
            self.assertRaises(broker.Interruption),
        ):
            broker.upstream(dict(model=GLM))
        self.assertEqual(con.request.call_count, tx.MAX_ATTEMPTS)
        self.assertEqual([args.args[0] for args in sleep.call_args_list], [2, 4, 8, 16, 32, 64, 90])

    def test_tight_budget_never_retries_and_siblings_share_cooldown(self):
        con = upstream(Response(b"", status=429, retry="10"))
        self.https.return_value = con
        for name in ("first", "sibling"):
            (self.root / name).mkdir()
            with self.assertRaises(broker.Interruption):
                broker.upstream(dict(model=GLM), deadline=time.monotonic() + 0.5, folder=self.root / name)
        con.request.assert_called_once()

    def test_non_glm_alignment_keeps_its_single_attempt_policy(self):
        con = upstream(Response(b"", status=429))
        self.https.return_value = con
        with patch.dict(os.environ, DEEPSEEK_API_URL="https://example.invalid", DEEPSEEK_API_KEY="mock"):
            with self.assertRaises(broker.Interruption):
                broker.upstream(dict(model=broker.MODEL))
        con.request.assert_called_once()

    def test_no_replay_of_stream_error_or_ambiguous_timeout(self):
        for failure in (TimeoutError(), http.client.RemoteDisconnected()):
            con = Mock()
            con.getresponse.side_effect = failure
            self.https.return_value = con
            with self.assertRaises(broker.Interruption):
                broker.upstream(dict(model=GLM))
            con.request.assert_called_once()
        fail = dict(type="error", error=dict(type="rate_limit_error", message="private data"))
        con = upstream(Response(sse.frame(fail)))
        self.https.return_value = con
        with self.connect("align") as (_, response):
            data = response.read()
            self.assertIn(b"event: error", data)
            self.assertNotIn(b"private data", data)
        con.request.assert_called_once()

    def test_absolute_deadline_breaks_an_idle_socket(self):
        a, b = socket.socketpair()
        with a, b, tx.socket_budget(a, 0.1):
            # The peer never closes. The absolute watchdog must interrupt a read
            # even when the socket's per-read timeout is much longer.
            a.settimeout(3)
            self.assertEqual(a.recv(1), b"")

    def test_invalid_tool_arguments_and_bad_order_cannot_finish(self):
        for style in ("truncated", "malformed", "reordered"):
            events = frames("mcp__lab__submit")
            if style == "truncated":
                events = events[:6]
            elif style == "malformed":
                events[6]["delta"]["partial_json"] = "oops"
            else:
                events[6]["index"] = 4
            response = Response(b"".join(map(sse.frame, events)))
            relay = Mock()
            with self.assertRaises(ValueError):
                sse.message(response, GLM, {"mcp__lab__submit"}, relay, time.monotonic() + 5, set())
            self.assertNotIn("message_stop", [item.args[0]["type"] for item in relay.event.call_args_list])

    def test_partial_usage_is_cumulative_and_thinking_signature_is_preserved(self):
        events = frames(psych.TOOL)
        events[1]["content_block"] = {"type": "thinking", "thinking": ""}
        events[2]["delta"] = {"type": "thinking_delta", "thinking": "synthetic"}
        events.insert(
            3,
            dict(
                type="content_block_delta", index=0, delta=dict(type="signature_delta", signature="fixture")
            ),
        )
        stream = Response(b": comment\n\n" + sse.PING + b"".join(map(sse.frame, events)))
        relay = Mock()
        msg = sse.message(stream, GLM, {psych.TOOL}, relay, time.monotonic() + 2, set())
        self.assertEqual([x.args[0] for x in relay.event.call_args_list], events)
        self.assertEqual(msg["usage"]["output_tokens"], 42)
        self.assertEqual(msg["content"][1]["input"], {"code": "print(1)"})

    def test_both_codex_glm_adapters_retry_a_single_turn_once(self):
        for kind, tools in (("alignment", broker.NAMES), ("psych", psych.TOOLS)):
            root = self.root / kind
            root.mkdir()
            request = dict(
                model=GLM,
                input=[dict(role="user", content="trial")],
                tools=[dict(name=t, type="function", parameters={}) for t in tools],
            )
            msg = frames("unused")[0]["message"]
            msg.update(content=[dict(type="text", text="done")], stop_reason="end_turn")
            con = upstream(None)
            con.getresponse.side_effect = [
                Response(b"", status=429),
                Response(json.dumps(msg).encode(), mime="application/json"),
            ]
            self.https.return_value = con
            with patch.object(tx.HTTPS, "cooldown", return_value=0), patch.object(tx.time, "sleep") as sleep:
                if kind == "alignment":
                    b = broker.Broker(root, "codex", "trial", [], None, model=GLM)
                    try:
                        _, result = b.process(request)
                        self.assertEqual(len(b.usage), 1)
                    finally:
                        b.shutdown()
                        b.server_close()
                else:
                    with psych.Bridge(root, "trial", psych.translator(), None, model=GLM) as b:
                        b.system = "rules"
                        _, result = b.dispatch(request)
                        self.assertEqual(len(b.receipts), 1)
                self.assertEqual(json.loads(result)["model"], GLM)
                self.assertEqual(con.request.call_count, 2)
                self.assertEqual(*con.request.call_args_list)
                sleep.assert_called_once()

    def test_client_disconnect_does_not_duplicate_billed_completion(self):
        handler = Mock()
        relay = sse.Relay(handler)
        # Drop midway through a valid upstream response. Complete the usage
        # record, don't write a second HTTP response and don't issue a new POST.
        con = upstream(Response(b"".join(map(sse.frame, frames("mcp__lab__submit")))))
        self.https.return_value = con
        b = broker.Broker(self.root, "claude-code", "trial", [], None, model=GLM)
        request = dict(
            model=GLM,
            messages=[dict(role="user", content="trial")],
            stream=True,
            tools=[dict(name="mcp__lab__" + t) for t in broker.NAMES],
        )
        handler.wfile.write.side_effect = [None, None, BrokenPipeError()]
        try:
            _, body = b.process(request, relay)
            relay.close(body)
            self.assertTrue(relay.disconnected)
            self.assertEqual(len(b.usage), 1)
            self.assertEqual(b.usage[0]["output_tokens"], 42)
            con.request.assert_called_once()
            handler.send_response.assert_called_once_with(200)
        finally:
            b.shutdown()
            b.server_close()
