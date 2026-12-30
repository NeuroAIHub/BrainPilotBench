"""Retry only before a verified HTTPS request can be accepted, or on an explicit rate limit."""

from datetime import timezone
from email.utils import parsedate_to_datetime
import fcntl
import hashlib
import http.client
import json
import math
import os
import random
import ssl
import time
from urllib.parse import urlsplit

from scripts.psych101_runtime.protocol import MODEL, PROVIDERS, RESPONSES, loads, need
from scripts.psych101_fit import remaining

MAX_ATTEMPTS = 8
CONNECT_SECONDS = 12
RETRY_WINDOW = 565  # Leave room before both clients' 600+ second transport limits.
COOLDOWN = 45
RESULT_LIMIT = 16 * 1024 * 1024


def endpoint(model=MODEL):
    need(model in PROVIDERS, "Unknown Psych-101 provider")
    url = urlsplit(os.environ[PROVIDERS[model] + "_API_URL"])
    need(
        url.scheme == "https"
        and url.hostname
        and not url.username
        and not url.password
        and not url.query
        and not url.fragment
        and url.path in ("", "/", "/v1", "/v1/"),
        "需使用配置的 HTTPS 模型 服务",
    )
    return url.hostname, url.port or 443


class UpstreamError(ValueError):
    """Explicit provider rejection or failed completion, separate from a local protocol error."""


def completed_response(data):
    for line in data.splitlines():
        if not line.startswith(b"data:") or line[5:].strip() == b"[DONE]":
            continue
        event = loads(line[5:])
        if event.get("type") in ("response.failed", "error"):
            raise UpstreamError("Failed Responses stream")
        if event.get("type") == "response.completed":
            return event["response"]
    raise UpstreamError("Incomplete Responses stream")


def retry_after(header):
    if not header:
        return 0
    try:
        if header.strip().isdigit():
            return int(header)
        dt = parsedate_to_datetime(header)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0, math.ceil(dt.timestamp() - time.time()))
    except (ValueError, TypeError, OverflowError):
        return 0


class Transport:
    """Shared cooldown for the same endpoint. No API keys, prompts or response bodies in the log."""

    def __init__(self, folder=None, *, model=MODEL):
        self.host, self.port = endpoint(model)
        self.model = model
        self.folder = folder
        if folder is not None:
            identity = hashlib.sha256(f"{self.host}:{self.port}".encode()).hexdigest()[:16]
            self.gate = folder.parent / f".transport-{identity}.json"

    def log(self, event, **details):
        if self.folder is not None:
            with (self.folder / "transport.jsonl").open("a", encoding="utf8") as f:
                print(json.dumps(dict(at=time.time(), event=event, **details)), file=f)

    def cooldown(self, seconds=0):
        if self.folder is None:
            return 0
        # Only trusted control processes can update this directory. The lock is
        # never held during a provider request, tool call, or backoff.
        with self.gate.open("a+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            f.seek(0)
            state = f.read()
            current = time.time()
            until = json.loads(state)["until"] if state else 0
            if seconds and current + seconds > until:
                until = current + seconds
                f.seek(0)
                f.truncate()
                json.dump({"until": until}, f)
                f.flush()
            return max(0, until - current)

    def wait(self, seconds, deadline):
        if seconds >= remaining(deadline):
            raise TimeoutError("No session budget for another connection attempt")
        if seconds > 0:
            time.sleep(seconds)

    def exchange(self, request, session_deadline):
        if request is not None:
            need(request.get("model", self.model) == self.model, "Wrong model for transport")
        deadline = min(session_deadline, time.monotonic() + RETRY_WINDOW)
        body = json.dumps(request, allow_nan=False).encode() if request is not None else None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            while pause := self.cooldown():
                self.log("cooldown", seconds=round(pause, 3))
                self.wait(pause, deadline)
            timeout = min(CONNECT_SECONDS, remaining(deadline))
            if not timeout:
                raise TimeoutError("Session deadline reached before provider connection")
            con = http.client.HTTPSConnection(
                self.host, self.port, timeout=timeout, context=ssl.create_default_context()
            )
            delay = random.uniform(0.75, 1.0) * min(90, 2**attempt)
            try:
                try:
                    con.connect()
                except OSError as exc:
                    self.log(
                        "connect_failed",
                        attempt=attempt,
                        error=type(exc).__name__,
                        verify_code=getattr(exc, "verify_code", None),
                        errno=exc.errno,
                    )
                    if attempt >= 3:
                        self.cooldown(COOLDOWN)
                    if attempt == MAX_ATTEMPTS:
                        raise
                else:
                    if body is None:
                        self.log("preflight_ok", attempt=attempt)
                        return
                    timeout = min(540, remaining(deadline))
                    if not timeout:
                        raise TimeoutError("Session deadline reached before provider request")
                    con.sock.settimeout(timeout)
                    # Once transmission begins, a timeout/reset may mask a billed
                    # completion. Never send that request again automatically.
                    try:
                        key = os.environ[PROVIDERS[self.model] + "_API_KEY"]
                        responses = self.model in RESPONSES
                        headers = {"content-type": "application/json"}
                        if responses:
                            headers["Authorization"] = "Bearer " + key
                        else:
                            headers.update({"anthropic-version": "2023-06-01", "x-api-key": key})
                        con.request("POST", "/v1/responses" if responses else "/v1/messages", body, headers)
                        response = con.getresponse()
                        if response.status == 429:
                            delay = max(delay, retry_after(response.getheader("Retry-After")))
                            self.log("rate_limited", attempt=attempt, wait_s=delay)
                            self.cooldown(delay)
                            if attempt == MAX_ATTEMPTS:
                                raise UpstreamError("Provider HTTP 429")
                        else:
                            if response.status != 200:
                                self.log("http_error", status=response.status, attempt=attempt)
                                if response.status >= 500:
                                    self.cooldown(COOLDOWN)
                                raise UpstreamError(f"Provider HTTP {response.status}")
                            data = response.read(RESULT_LIMIT + 1)
                            need(len(data) <= RESULT_LIMIT, "服务响应过大")
                            if responses and response.getheader("Content-Type", "").startswith("text/event-stream"):
                                parsed = completed_response(data)
                            else:
                                parsed = loads(data)
                            if attempt > 1:
                                self.log("recovered", attempt=attempt)
                            return parsed
                    except (OSError, http.client.HTTPException) as exc:
                        self.log("response_unknown", error=type(exc).__name__, attempt=attempt)
                        self.cooldown(COOLDOWN)
                        raise
            finally:
                con.close()
            self.wait(delay, deadline)


def preflight(folder=None, *, model=MODEL):
    """Handshake only. No HTTP payload, inference, credentials or model usage."""
    Transport(folder, model=model).exchange(None, time.monotonic() + RETRY_WINDOW)


def provider(request, deadline, folder=None):
    return Transport(folder, model=request.get("model", MODEL)).exchange(request, deadline)
