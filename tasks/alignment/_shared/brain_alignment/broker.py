"""Local Claude Messages / Codex Responses broker. One client per session."""

import hashlib
import http.client
import http.server
import json
import os
import secrets
import threading
import time
from urllib.parse import urlsplit

from scripts import flash_messages as tr, messages_stream as sse
from scripts.provider_transport import HTTPS, UpstreamError, read_response
from .contract import SECONDS, require as need

MODEL = tr.MODEL
GPT = "gpt-6.1-sol"
ASTRA = "gpt-6-astra"
RESPONSES_MODELS = (GPT, ASTRA)
OPUS = "claude-opus-5-5"
KIMI = "kimi-k3.1-pro"
PROVIDERS = {MODEL: "DEEPSEEK", "glm-5.3": "GLM", GPT: "GPT", ASTRA: "GPT", OPUS: "CLAUDE", KIMI: "KIMIK"}


def arm_id(harness, model):
    need(harness in ("codex", "claude-code") and model in PROVIDERS, "unknown client or model")
    need(model not in RESPONSES_MODELS or harness == "codex", "GPT requires Codex")
    need(model != OPUS or harness == "claude-code", "Opus requires Claude Code")
    return harness + "__" + ("opus-5.5" if model == OPUS else model)


def effort(model):
    return "high" if model in (*RESPONSES_MODELS, OPUS) else "default"


NAMES = ("run_python", "submit")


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
    if status in (401, 403, 408, 429, 500, 502, 503, 504, 529):
        raise Interruption(f"HTTP {status}")
    need(status == 200, "provider rejected the request")


def credentials(model=MODEL):
    need(model in PROVIDERS, "unregistered agent model")
    url = urlsplit(os.environ[PROVIDERS[model] + "_API_URL"])
    need(
        url.scheme == "https"
        and url.hostname
        and url.username is None
        and not url.query
        and not url.fragment
        and url.path.rstrip("/") in ("", "/v1", "/v1/responses" if model in RESPONSES_MODELS else "/v1/messages"),
        "expected HTTPS model endpoint",
    )
    key = os.environ[PROVIDERS[model] + "_API_KEY"]
    need(
        key and key.isascii() and key.isprintable() and not any(c.isspace() for c in key),
        "invalid provider credential",
    )
    return url.hostname, url.port, key


def upstream(native, *, deadline=None, folder=None, relay=None, seen=(), log=None):
    model = native["model"]
    host, port, key = credentials(model)
    transport = HTTPS(host, port, folder, retry_connect=False, retry_429=model == "glm-5.3", logger=log)
    responses = model in RESPONSES_MODELS
    if responses:
        path = "/v1/responses"
        headers = {"Content-Type": "application/json", "Authorization": "Bearer " + key}
    else:
        path = "/v1/messages"
        headers = {"Content-Type": "application/json", "x-api-key": key, "anthropic-version": "2023-06-01"}

    def consume(response, end):
        check_status(response.status)
        return read_response(
            response, end, loads=tr.strict_json, responses=completed_response if responses else None,
            relay=relay, model=model, tools={t["name"] for t in native.get("tools", [])}, seen=seen,
        )

    try:
        return transport.send(native, deadline if deadline is not None else time.monotonic()+SECONDS,
                              path, headers, consume, relay=relay)
    except (UpstreamError, sse.StreamError, OSError, http.client.HTTPException) as exc:
        raise Interruption(str(exc) if isinstance(exc, UpstreamError) else type(exc).__name__) from exc


def completed_response(body):
    """Check the terminal Responses envelope before delivering tool calls locally."""
    for line in body.splitlines():
        if not line.startswith(b"data:") or line[5:].strip() == b"[DONE]":
            continue
        event = tr.strict_json(line[5:])
        if event.get("type") in ("response.failed", "error"):
            raise Interruption("failed Responses exchange")
        if event.get("type") in ("response.completed", "response.incomplete"):
            return event["response"]
    raise Interruption("incomplete Responses stream")


def responses_request(request, prompt):
    need(request.get("model") in RESPONSES_MODELS, "unregistered Responses model")
    need(not request.get("previous_response_id") and not request.get("conversation"), "stateful request")
    items = request["input"]
    need(isinstance(items, list), "invalid Responses input")
    start = next(
        (i for i, item in enumerate(items) if item.get("role") == "user" and
         any(b.get("text") == prompt for b in blocks([item]))), None
    )
    need(start is not None, "unregistered prompt")
    need(all(t.get("type") == "function" for t in request["tools"]), "unexpected tool type")
    # The pinned Codex client can emit null reasoning for a custom provider.
    reasoning = dict(request.get("reasoning") or {})
    need(reasoning.get("effort", "high") == "high", "GPT requires high reasoning")
    reasoning["effort"] = "high"
    return dict(
        model=request["model"], input=items[start:], instructions=request["instructions"], store=False,
        reasoning=reasoning, stream=True, tools=request["tools"],
        parallel_tool_calls=False, include=["reasoning.encrypted_content"],
    )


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
        model=native["model"],
        id="msg_" + str(n),
        content=[b],
        role="assistant",
        stop_reason="tool_use" if n < 2 else "end_turn",
        stop_sequence=None,
        usage=dict(input_tokens=90, output_tokens=15000),
    )


class Broker(http.server.HTTPServer):
    allow_reuse_address = False

    def __init__(self, folder, harness, prompt, tools, execute, mock=False, *, model=MODEL):
        need(model in PROVIDERS, "unregistered agent model")
        arm_id(harness, model)
        self.model = model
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
        self.segment = None
        self.deadline = time.monotonic() + SECONDS
        if not mock:
            credentials(model)
        super().__init__(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:" + str(self.server_port)
        self.worker = threading.Thread(
            target=self.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True
        )
        self.worker.start()

    def log(self, **kw):
        if self.segment:
            kw["segment_id"] = self.segment.path.name
        append(self.dest / "transport.jsonl", **kw)

    def respond(self, native, stream):
        self.log(event="request", number=len(self.usage)+1, requested_model=self.model,
                 prompt_sha256=hashlib.sha256(self.prompt.encode()).hexdigest(),
                 tools=sorted(NAMES), sent_effort="high", mock=self.mock)
        if self.mock:
            last = native["input"][-1]
            test = fake(len(self.usage), dict(native, messages=[last]), "")
            msg = tr.response_from_message(dict(test, model=MODEL), {}, self.cache)
            msg["model"] = self.model
        else:
            msg = upstream(native, deadline=self.deadline, folder=self.dest, log=self.log)
        need(msg["model"] == self.model and msg["object"] == "response" and msg["id"] not in self.messages
             and msg["status"] in ("completed", "incomplete"), "wrong Responses reply")
        self.messages.add(msg["id"])
        counts = msg["usage"]
        usage = {k:counts[k] for k in ("input_tokens", "output_tokens")}
        cached = (counts.get("input_tokens_details") or {}).get("cached_tokens", 0)
        need(all(type(v) is int and v >= 0 for v in (*usage.values(), cached))
             and cached <= usage["input_tokens"], "invalid token counts")
        usage["cache_read_input_tokens"] = cached
        usage["input_tokens"] -= cached
        self.usage.append(usage)
        self.log(event="response", returned_model=msg["model"], response_id=hashlib.sha256(msg["id"].encode()).hexdigest(), usage=usage, provider_usage=msg["usage"], stop_reason=msg["status"])
        for part in msg["output"]:
            need(part.get("type") in ("reasoning", "message", "function_call"), "unexpected response item")
            if part["type"] == "function_call":
                need(part["name"] in NAMES, "unexpected tool")
        if stream:
            return "text/event-stream", b"".join(tr.stream_events(msg))
        return "application/json", json.dumps(msg).encode()

    def process(self, request, relay=None):
        need(request["model"] == self.model, "wrong requested model")
        if self.cx:
            request = dict(
                request,
                parallel_tool_calls=False,
                tools=[t for t in request["tools"] if t.get("name") in NAMES],
            )
            if request.get("max_output_tokens") is None:
                request.pop("max_output_tokens", None)
            if self.model in RESPONSES_MODELS:
                native = responses_request(request, self.prompt)
            else:
                native, kinds = tr.translate_request(request, self.cache, allowed_tools=frozenset(NAMES), model=self.model)
        else:
            native = dict(request, stream=bool(request.get("stream")))
        need(native["model"] == self.model, "changed agent model")
        allowed = {self.prefix + k for k in NAMES}
        need(
            {t["name"] for t in native["tools"]} == allowed and len(native["tools"]) == 2,
            "unexpected tools",
        )
        if self.segment:
            self.segment.confirm(native["input"] if self.model in RESPONSES_MODELS else native["messages"])
        if self.model in RESPONSES_MODELS:
            return self.respond(native, request.get("stream"))
        need(
            any(
                b.get("type") == "text" and b["text"] == self.prompt for b in blocks(native["messages"])
            ),
            "unregistered prompt",
        )
        if self.model == OPUS:
            need(native.get("output_config", {}).get("effort") == "high", "Opus requires high reasoning")
        # Messages requires a per-response field. Never deduct earlier usage.
        if native.get("max_tokens") is None:
            native["max_tokens"] = tr.MAX_OUTPUT
        need(
            type(native["max_tokens"]) is int and native["max_tokens"] > 0, "invalid per-response limit"
        )
        self.log(
            event="request",
            number=len(self.usage) + 1,
            requested_model=self.model,
            prompt_sha256=hashlib.sha256(self.prompt.encode()).hexdigest(),
            tools=sorted(allowed),
            max_tokens=native["max_tokens"],
            sent_effort=(native.get("output_config") or {}).get("effort"),
            mock=self.mock,
        )
        if relay:
            relay.start()
        msg = fake(len(self.usage), native, self.prefix) if self.mock else upstream(
            native, deadline=self.deadline, folder=self.dest, relay=relay, seen=self.messages, log=self.log
        )
        need(
            msg["model"] == self.model and msg["type"] == "message" and msg["id"] not in self.messages,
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
        self.log(event="response", returned_model=self.model, response_id=hashlib.sha256(msg["id"].encode()).hexdigest(), usage=usage, provider_usage=msg["usage"], stop_reason=msg["stop_reason"])
        for item in msg["content"]:
            if item.get("type") != "tool_use":
                continue
            need(item["name"] in allowed, "unexpected tool")
            item["input"] = arguments(item.get("input"))
            if not item["input"]:
                self.log(event="invalid_arguments", tool=item["name"])
        if self.cx:
            msg = tr.response_from_message(msg, kinds, self.cache, model=self.model)
        if relay and relay.frames:
            return "text/event-stream", b""
        if request.get("stream"):
            return "text/event-stream", b"".join((tr.stream_events if self.cx else tr.sse)(msg))
        return "application/json", json.dumps(msg).encode()


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        s = self.server
        relay = None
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
                if not s.cx and req.get("stream"):
                    relay = sse.Relay(self, s.log)
                mime, data = s.process(req, relay)
                if relay:
                    relay.close(data)
                    if relay.disconnected:
                        raise Interruption("Claude client disconnected")
                    return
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
            if relay and relay.started:
                relay.close()
                if relay.disconnected:
                    s.interruption = "Claude client disconnected"
            if isinstance(e, Interruption):
                s.interruption = str(e)
            s.log(event="error", kind=type(e).__name__, interruption=s.interruption)
            if relay and relay.started:
                return
            try:
                self.send_error(400, "Session stopped by controller")
            except OSError:
                pass
