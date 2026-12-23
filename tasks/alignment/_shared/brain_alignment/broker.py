"""Local Claude Messages / Codex Responses broker. One client per session."""

import hashlib
import http.client
import http.server
import json
import os
import secrets
import ssl
import threading
import time
from urllib.parse import urlsplit

from . import translator as tr
from .contract import require as need

MODEL = tr.MODEL
NAMES = ("run_python", "submit")


def sse(message):
    """Convert a non-streamed Messages response into an equivalent local SSE stream."""

    def emit(kind, **fields):
        payload = json.dumps(dict(type=kind, **fields), ensure_ascii=False)
        return f"event: {kind}\ndata: {payload}\n\n".encode()

    yield emit(
        "message_start",
        message=dict(
            message, content=[], stop_reason=None, usage=dict(message["usage"], output_tokens=0)
        ),
    )
    for i, block in enumerate(message["content"]):
        kind = block["type"]
        if kind == "tool_use":
            start = dict(block, input={})
            parts = [dict(type="input_json_delta", partial_json=json.dumps(block["input"]))]
        elif kind in ("text", "thinking"):
            start = {"type": kind, kind: ""}
            parts = [{"type": kind + "_delta", kind: block[kind]}]
            if "signature" in block:
                parts.append(dict(type="signature_delta", signature=block["signature"]))
        elif kind == "redacted_thinking":
            start, parts = block, []
        else:
            raise ValueError("不支持的响应类型")
        yield emit("content_block_start", index=i, content_block=start)
        for delta in parts:
            yield emit("content_block_delta", index=i, delta=delta)
        yield emit("content_block_stop", index=i)
    yield emit(
        "message_delta",
        delta=dict(stop_reason=message["stop_reason"], stop_sequence=None),
        usage=message["usage"],
    )
    yield emit("message_stop")


def append(path, **event):
    with path.open("a") as f:
        print(json.dumps(dict(time=time.time(), **event), ensure_ascii=False), file=f)


def arguments(value):
    if isinstance(value, str):
        try:
            value = tr.strict_json(value)
        except (TypeError, ValueError, RecursionError):
            return {}
    return value if isinstance(value, dict) else {}


class Interruption(Exception):
    """A failed upstream exchange, distinct from client, credential and protocol errors."""


def check_status(status):
    if status in (408, 429, 500, 502, 503, 504, 529):
        raise Interruption(f"HTTP {status}")
    need(status == 200, "provider rejected the request")


def credentials():
    url = urlsplit(os.environ["DEEPSEEK_API_URL"])
    need(
        url.scheme == "https"
        and url.hostname
        and url.username is None
        and not url.query
        and not url.fragment
        and url.path.rstrip("/") in ("", "/v1", "/v1/messages"),
        "expected HTTPS Messages endpoint",
    )
    key = os.environ["DEEPSEEK_API_KEY"]
    need(
        key and key.isascii() and key.isprintable() and not any(c.isspace() for c in key),
        "invalid provider credential",
    )
    return url.hostname, url.port, key


def upstream(native):
    host, port, key = credentials()
    data = json.dumps(native, ensure_ascii=False, allow_nan=False).encode()
    c = http.client.HTTPSConnection(host, port, timeout=540, context=ssl.create_default_context())
    try:
        c.request(
            "POST",
            "/v1/messages",
            data,
            {"Content-Type": "application/json", "x-api-key": key, "anthropic-version": "2023-06-01"},
        )
        res = c.getresponse()
        check_status(res.status)
        body = res.read(16 * 1024**2 + 1)
        need(len(body) <= 16 * 1024**2, "oversized provider reply")
        if res.length:
            raise http.client.IncompleteRead(body)
        return tr.strict_json(body)
    except (
        TimeoutError,
        ConnectionResetError,
        ConnectionAbortedError,
        http.client.RemoteDisconnected,
        http.client.IncompleteRead,
    ) as e:
        raise Interruption(type(e).__name__) from e
    finally:
        c.close()


def blocks(messages):
    for msg in messages:
        content = msg["content"]
        if isinstance(content, str):
            yield dict(type="text", text=content)
        else:
            yield from content


def fake(n, native, prefix):
    if n == 1:
        need("2718" in json.dumps(native["messages"][-1]), "first lab call missing")
    if n == 2:
        need("Submission frozen" in json.dumps(native["messages"][-1]), "submit missing")
    b = [
        dict(
            type="tool_use",
            id="call_test1",
            name=prefix + "run_python",
            input={"code": 'print("score 2718")'},
        ),
        dict(
            type="tool_use",
            id="call_test2",
            name=prefix + "submit",
            input={"source": "# test", "report": "test"},
        ),
        dict(type="text", text="Submitted."),
    ][n]
    return dict(
        type="message",
        model=MODEL,
        id="msg_" + str(n),
        content=[b],
        role="assistant",
        stop_reason="tool_use" if n < 2 else "end_turn",
        stop_sequence=None,
        usage=dict(input_tokens=90, output_tokens=15000),
    )


class Broker(http.server.HTTPServer):
    allow_reuse_address = False

    def __init__(self, folder, harness, prompt, tools, execute, mock=False):
        self.dest = folder
        self.cx = harness == "codex"
        self.prefix = "" if self.cx else "mcp__lab__"
        self.prompt = prompt
        self.mock = mock
        self.tools = tools
        self.execute = execute
        self.cache = {}
        self.usage = []
        self.secret = secrets.token_hex(32)
        self.failed = False
        self.messages = set()
        self.interruption = None
        if not mock:
            credentials()
        super().__init__(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:" + str(self.server_port)
        self.worker = threading.Thread(
            target=self.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True
        )
        self.worker.start()

    def log(self, **kw):
        append(self.dest / "transport.jsonl", **kw)

    def process(self, request):
        need(request["model"] == MODEL, "wrong requested model")
        if self.cx:
            request = dict(
                request,
                parallel_tool_calls=False,
                tools=[t for t in request["tools"] if t.get("name") in NAMES],
            )
            if request.get("max_output_tokens") is None:
                request.pop("max_output_tokens", None)
            native, kinds = tr.translate_request(request, self.cache, allowed_tools=frozenset(NAMES))
        else:
            native = dict(request, stream=False)
        allowed = {self.prefix + k for k in NAMES}
        need(
            {t["name"] for t in native["tools"]} == allowed and len(native["tools"]) == 2,
            "unexpected tools",
        )
        need(
            any(
                b.get("type") == "text" and b["text"] == self.prompt for b in blocks(native["messages"])
            ),
            "unregistered prompt",
        )
        # Messages requires a per-response field. Never deduct earlier usage.
        if native.get("max_tokens") is None:
            native["max_tokens"] = tr.MAX_OUTPUT
        need(
            type(native["max_tokens"]) is int and native["max_tokens"] > 0, "invalid per-response limit"
        )
        self.log(
            event="request",
            number=len(self.usage) + 1,
            requested_model=MODEL,
            prompt_sha256=hashlib.sha256(self.prompt.encode()).hexdigest(),
            tools=sorted(allowed),
            max_tokens=native["max_tokens"],
            sent_effort=(native.get("output_config") or {}).get("effort"),
            mock=self.mock,
        )
        msg = fake(len(self.usage), native, self.prefix) if self.mock else upstream(native)
        need(
            msg["model"] == MODEL and msg["type"] == "message" and msg["id"] not in self.messages,
            "wrong or duplicate provider reply",
        )
        self.messages.add(msg["id"])
        usage = {
            k: msg["usage"].get(k, 0)
            for k in (
                "input_tokens",
                "output_tokens",
                "cache_read_input_tokens",
                "cache_creation_input_tokens",
            )
        }
        need(
            "output_tokens" in msg["usage"] and all(type(v) is int and v >= 0 for v in usage.values()),
            "invalid token counts",
        )
        self.usage.append(usage)
        self.log(event="response", returned_model=MODEL, usage=usage, stop_reason=msg["stop_reason"])
        for item in msg["content"]:
            if item.get("type") != "tool_use":
                continue
            need(item["name"] in allowed, "unexpected tool")
            item["input"] = arguments(item.get("input"))
            if not item["input"]:
                self.log(event="invalid_arguments", tool=item["name"])
        if self.cx:
            msg = tr.response_from_message(msg, kinds, self.cache)
        if request.get("stream"):
            return "text/event-stream", b"".join((tr.stream_events if self.cx else sse)(msg))
        return "application/json", json.dumps(msg).encode()


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        s = self.server
        if (
            self.headers.get("x-api-key") != s.secret
            and self.headers.get("Authorization") != "Bearer " + s.secret
        ):
            return self.send_error(403)
        if s.failed:
            return self.send_error(400)
        path = self.path.split("?")[0]
        try:
            n = int(self.headers["content-length"])
            need(0 < n < 16 * 1024**2, "invalid request size")
            req = tr.strict_json(self.rfile.read(n))
            if path == "/lab" and not s.cx:
                reply = s.tools if req.get("list") else s.execute(req["name"], req.get("arguments"))
                mime, data = "application/json", json.dumps(reply).encode()
            elif path == ("/v1/responses" if s.cx else "/v1/messages"):
                mime, data = s.process(req)
            else:
                return self.send_error(404)
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            self.wfile.flush()
        except Exception as e:
            s.failed = True
            if isinstance(e, Interruption):
                s.interruption = str(e)
            s.log(event="error", kind=type(e).__name__, interruption=s.interruption)
            try:
                self.send_error(400, "Session stopped by controller")
            except OSError:
                pass
