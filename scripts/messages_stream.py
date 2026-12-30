"""Bounded Messages SSE relay for the two local Claude Code bridges."""

import json
import threading
import time


PING_SECONDS = 10
LIMIT = 16 * 1024 * 1024
PING = b'event: ping\ndata: {"type":"ping"}\n\n'
ERROR = (
    b'event: error\ndata: {"type":"error","error":{"type":"api_error","message":"Controller stopped"}}\n\n'
)


class StreamError(ValueError):
    """An incomplete or failed provider stream. Never replay the request."""


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def events(response, deadline, loads=json.loads):
    """Read incrementally through HTTPResponse, including chunk boundaries and CRLF."""
    left = LIMIT
    data = []
    name = None
    while True:
        if time.monotonic() >= deadline:
            raise TimeoutError("Messages stream exceeded request budget")
        line = response.readline(left + 1)
        if time.monotonic() >= deadline:
            raise TimeoutError("Messages stream exceeded request budget")
        if not line:
            raise StreamError("Messages stream closed before message_stop")
        left -= len(line)
        check(left >= 0, "Oversized Messages stream")
        line = line.rstrip(b"\r\n")
        if not line:
            if data:
                try:
                    event = loads(b"\n".join(data))
                except (ValueError, RecursionError) as exc:
                    raise StreamError("Invalid Messages stream JSON") from exc
                check(isinstance(event, dict) and isinstance(event.get("type"), str), "Invalid SSE event")
                check(not name or name == event["type"].encode(), "Mismatched SSE event name")
                yield event
            data = []
            name = None
        elif line.startswith(b"data:"):
            data.append(line[5:].lstrip(b" "))
        elif line.startswith(b"event:"):
            name = line[6:].strip()


def frame(event):
    return (
        "event: "
        + event["type"]
        + "\ndata: "
        + json.dumps(event, ensure_ascii=False, allow_nan=False)
        + "\n\n"
    ).encode()


def message(response, model, tools, relay, deadline, seen, loads=json.loads):
    """Check identity and tools before exposing blocks. Keep tool completion and
    the terminal events private until the caller has committed its usage receipt.
    """
    msg = block = None
    index = 0
    parts = []
    tool_ids = set()
    finished = False
    for event in events(response, deadline, loads):
        kind = event["type"]
        if kind == "ping":
            continue
        if kind == "error":
            raise StreamError("Provider reported a stream error")
        if kind == "message_start":
            check(msg is None, "Repeated message_start")
            head = event["message"]
            check(
                head["type"] == "message"
                and head["role"] == "assistant"
                and head["model"] == model
                and isinstance(head["id"], str)
                and head["id"]
                and head["id"] not in seen
                and head["content"] == [],
                "Invalid Messages identity",
            )
            msg = dict(head, usage=dict(head["usage"]), content=[])
        elif msg is None:
            raise StreamError("Missing message_start")
        elif kind == "content_block_start":
            check(not finished and block is None and event["index"] == index, "Invalid block start")
            block = dict(event["content_block"])
            check(
                block["type"] in ("text", "thinking", "redacted_thinking", "tool_use"),
                "Unsupported content block",
            )
            if block["type"] == "tool_use":
                check(
                    block["name"] in tools
                    and isinstance(block["id"], str)
                    and block["id"]
                    and block["id"] not in tool_ids,
                    "Unexpected tool or duplicate call",
                )
                tool_ids.add(block["id"])
            parts = []
        elif kind == "content_block_delta":
            check(block is not None and event["index"] == index, "Unbound block delta")
            delta = event["delta"]
            if block["type"] == "tool_use":
                check(
                    delta["type"] == "input_json_delta" and isinstance(delta["partial_json"], str),
                    "Invalid tool delta",
                )
                parts.append(delta["partial_json"])
            else:
                check(
                    delta["type"]
                    in {
                        "text": ("text_delta", "citations_delta"),
                        "thinking": ("thinking_delta", "signature_delta"),
                    }.get(block["type"], ()),
                    "Invalid content delta",
                )
        elif kind == "content_block_stop":
            check(block is not None and event["index"] == index, "Unbound block stop")
            if block["type"] == "tool_use":
                if parts:
                    check(not block.get("input"), "Conflicting tool input")
                    block["input"] = loads("".join(parts))
                check(isinstance(block.get("input"), dict), "Invalid tool input")
                relay.hold = True
            msg["content"].append(block)
            block = None
            index += 1
        elif kind == "message_delta":
            check(block is None and not finished, "Invalid message delta")
            # Counts are cumulative, including the initial message_start.
            msg["usage"].update(event.get("usage") or {})
            msg["stop_reason"] = event["delta"].get("stop_reason")
            finished = bool(msg["stop_reason"])
            relay.hold = True
        elif kind == "message_stop":
            if not finished or block is not None:
                raise StreamError("Premature message_stop")
            usage = msg["usage"]
            check(
                all(type(usage.get(k)) is int and usage[k] >= 0 for k in ("input_tokens", "output_tokens")),
                "Invalid Messages usage",
            )
            relay.event(event)
            return msg
        else:
            # Do not relay unrecognized extensions, especially tool-bearing events.
            continue
        relay.event(event)
    raise StreamError("Missing message_stop")


class Relay:
    """One writer at a time. Pings cover DNS, response headers, backoff and idle reads."""

    def __init__(self, handler, log=None):
        self.log = log
        self.first_event = None
        self.closed = False
        self.handler = handler
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.started = False
        self.disconnected = False
        self.hold = False
        self.pending = []
        self.pings = 0
        self.frames = 0

    def start(self):
        self.began = time.monotonic()
        h = self.handler
        h.close_connection = True
        h.connection.settimeout(PING_SECONDS)
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream")
        h.send_header("Cache-Control", "no-store")
        h.send_header("Connection", "close")
        self.started = True
        self.pump = threading.Thread(target=self._heartbeat, daemon=True)
        h.end_headers()
        self._write(PING)
        self.pump.start()

    def _heartbeat(self):
        while not self.stop.wait(PING_SECONDS):
            self._write(PING)

    def _write(self, payload):
        with self.lock:
            if self.disconnected:
                return
            try:
                self.handler.wfile.write(payload)
                self.handler.wfile.flush()
                if payload == PING:
                    self.pings += 1
            except OSError:
                # Drain a billed response for its receipt, but never retry or write
                # an HTTP error after the stream has started.
                self.disconnected = True
                self.stop.set()

    def event(self, event):
        if self.first_event is None:
            self.first_event = round(time.monotonic() - self.began, 3)
        self.frames += 1
        data = frame(event)
        if self.hold:
            self.pending.append(data)
        else:
            self._write(data)

    def close(self, fallback=None):
        if self.closed:
            return
        self.closed = True
        self.stop.set()
        if self.pump.is_alive():
            self.pump.join()
        if fallback is None:
            self._write(ERROR)
        elif self.frames:
            for data in self.pending:
                self._write(data)
        else:
            # A gateway that ignores stream=true may still return valid Messages JSON.
            self._write(fallback)
        if self.log:
            self.log(
                event="claude_stream",
                first_event_s=self.first_event,
                frames=self.frames,
                pings=self.pings,
                elapsed_s=round(time.monotonic() - self.began, 3),
                client_disconnected=self.disconnected,
                completed=fallback is not None,
                json_fallback=not self.frames and fallback is not None,
            )
