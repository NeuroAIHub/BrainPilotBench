"""Offline checks for both CLI transports. Never send a production request."""

from pathlib import Path
import http.client
import os
import ssl
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from scripts import psych101_transport as transport


class VerifiedTransport(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.folder = Path(area.name) / "run1"
        self.folder.mkdir()
        self.budget = time.monotonic() + 3600
        self.endpoint = self.enterContext(
            patch.dict(
                os.environ, DEEPSEEK_API_URL="https://example.invalid", DEEPSEEK_API_KEY="fixture-not-a-key"
            )
        )
        self.https = self.enterContext(patch("http.client.HTTPSConnection"))
        self.nap = self.enterContext(patch.object(transport.time, "sleep"))

    def connection(self, status=200):
        connection = Mock()
        response = connection.getresponse.return_value
        response.status = status
        response.read.return_value = b'{"message":"ok"}'
        response.getheader.return_value = None
        return connection

    def send(self):
        return transport.provider({"text": "private-prompt"}, self.budget, self.folder)

    def log(self):
        return (self.folder / "transport.jsonl").read_text()

    def test_preflight_handshake_has_no_api_key_or_post(self):
        connection = self.connection()
        self.https.return_value = connection
        transport.preflight(self.folder)
        connection.connect.assert_called_once()
        connection.request.assert_not_called()
        connection.close.assert_called_once()
        self.assertTrue(self.https.call_args.kwargs["context"].check_hostname)
        self.assertEqual(self.https.call_args.kwargs["context"].verify_mode, ssl.CERT_REQUIRED)

    def test_cert_and_dns_recover_on_new_connections_with_one_post(self):
        a, b, c = (self.connection() for _ in range(3))
        a.connect.side_effect = ssl.SSLCertVerificationError("bad cert")
        b.connect.side_effect = ConnectionRefusedError()
        self.https.side_effect = [a, b, c]
        self.assertEqual(self.send(), {"message": "ok"})
        a.request.assert_not_called()
        b.request.assert_not_called()
        c.request.assert_called_once()
        self.assertEqual(self.nap.call_count, 2)
        for call in self.https.call_args_list:
            self.assertEqual(call.kwargs["context"].verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(call.kwargs["context"].check_hostname)
        self.assertNotIn("private-prompt", self.log())
        self.assertNotIn("fixture-not-a-key", self.log())
        self.assertIn("recovered", self.log())

    def test_backoff_bounded_and_no_post_on_persistent_bad_cert(self):
        conn = self.connection()
        conn.connect.side_effect = ssl.SSLCertVerificationError("rejected")
        self.https.return_value = conn
        with patch.object(transport.Transport, "cooldown", return_value=0):
            with self.assertRaises(ssl.SSLCertVerificationError):
                self.send()
        self.assertEqual(self.https.call_count, transport.MAX_ATTEMPTS)
        self.assertEqual(self.nap.call_count, transport.MAX_ATTEMPTS - 1)
        conn.request.assert_not_called()

    def test_shared_cooldown_is_scoped_to_provider_and_obeys_budget(self):
        sibling = self.folder.parent / "run2"
        sibling.mkdir()
        transport.Transport(self.folder).cooldown(45)
        self.assertGreater(transport.Transport(sibling).cooldown(), 40)
        with self.assertRaises(TimeoutError):
            transport.provider({}, time.monotonic() + 3, sibling)
        self.https.assert_not_called()
        self.nap.assert_not_called()
        with patch.dict(os.environ, DEEPSEEK_API_URL="https://other.invalid"):
            self.assertEqual(transport.Transport(sibling).cooldown(), 0)

    def test_rate_limit_honors_retry_after(self):
        a, b = self.connection(429), self.connection()
        a.getresponse.return_value.getheader.return_value = "14"
        self.https.side_effect = [a, b]
        with patch.object(transport.Transport, "cooldown", return_value=0):
            self.assertEqual(self.send(), {"message": "ok"})
        self.nap.assert_called_once_with(14)
        self.assertEqual(transport.retry_after("nonsense"), 0)
        with patch.object(transport.time, "time", return_value=10):
            self.assertEqual(transport.retry_after("Thu, 01 Jan 1970 00:00:30 GMT"), 20)

    def test_no_replay_on_auth_denial_or_ambiguous_server_response(self):
        for status in (400, 401, 403, 500, 502, 503, 504):
            with self.subTest(status=status), patch.object(transport.Transport, "cooldown", return_value=0):
                conn = self.connection(status)
                self.https.return_value = conn
                with self.assertRaises(ValueError):
                    self.send()
                conn.request.assert_called_once()
        self.nap.assert_not_called()

    def test_disconnect_after_send_is_never_retried(self):
        for step in ("request", "getresponse", "read"):
            with self.subTest(stage=step), patch.object(transport.Transport, "cooldown", return_value=0):
                conn = self.connection()
                self.https.return_value = conn
                target = conn.getresponse.return_value.read if step == "read" else getattr(conn, step)
                target.side_effect = http.client.RemoteDisconnected()
                with self.assertRaises(http.client.RemoteDisconnected):
                    self.send()
                conn.request.assert_called_once()
        self.assertIn("response_unknown", self.log())
        self.nap.assert_not_called()

    def test_glm_uses_only_its_own_endpoint_and_key(self):
        conn = self.connection()
        self.https.return_value = conn
        with patch.dict(os.environ, GLM_API_URL="https://glm.invalid", GLM_API_KEY="other-fixture"):
            transport.provider({"model": "glm-5.3"}, self.budget, self.folder)
        self.assertEqual(self.https.call_args.args[0], "glm.invalid")
        self.assertEqual(conn.request.call_args.args[3]["x-api-key"], "other-fixture")
        with self.assertRaises(ValueError):
            transport.provider({"model": "unsupported"}, self.budget, self.folder)
        conn.request.assert_called_once()

    def test_gpt_uses_responses_and_rejects_truncated_streams(self):
        conn = self.connection()
        self.https.return_value = conn
        reply = conn.getresponse.return_value
        reply.getheader.return_value = "text/event-stream"
        reply.read.return_value = b'data: {"type":"response.completed","response":{"status":"completed"}}'
        with patch.dict(os.environ, GPT_API_URL="https://gpt.invalid", GPT_API_KEY="test-fixture"):
            result = transport.provider({"model": "gpt-6-astra"}, self.budget, self.folder)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(conn.request.call_args.args[1], "/v1/responses")
        self.assertEqual(conn.request.call_args.args[3]["Authorization"], "Bearer test-fixture")
        self.assertNotIn("x-api-key", conn.request.call_args.args[3])
        with self.assertRaises(ValueError):
            transport.completed_response(b'data: {"type":"response.incomplete"}')

    def test_plain_http_is_rejected(self):
        with patch.dict(os.environ, DEEPSEEK_API_URL="http://example.invalid"):
            with self.assertRaises(ValueError):
                self.send()
        self.https.assert_not_called()
