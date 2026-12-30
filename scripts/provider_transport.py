"""Bounded HTTPS exchange shared by the managed experiment clients."""

from contextlib import contextmanager
from datetime import timezone
from email.utils import parsedate_to_datetime
import fcntl
import hashlib
import http.client
import json
import math
import random
import socket
import ssl
import threading
import time

from scripts import messages_stream

MAX_ATTEMPTS = 8
CONNECT_SECONDS = 12
RETRY_WINDOW = 565
READ_SECONDS = 540
CLIENT_TIMEOUT_MS = "600000"
COOLDOWN = 45


class UpstreamError(ValueError):
    """The request stopped without a usable completion."""


def remaining(deadline):
    return max(0.0, deadline - time.monotonic())


def retry_after(header):
    if not header:
        return 0
    try:
        header = header.strip()
        if header.isascii() and header.isdigit():
            return int(header)
        dt = parsedate_to_datetime(header)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0, math.ceil(dt.timestamp() - time.time()))
    except (ValueError, TypeError, OverflowError):
        return 0


@contextmanager
def socket_budget(sock, seconds):
    """An idle socket timeout alone cannot stop a continuously trickling response."""

    def expire():
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    sock.settimeout(min(READ_SECONDS, seconds))
    timer = threading.Timer(seconds, expire)
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        timer.cancel()


def read_response(response, deadline, *, loads, responses=None, relay=None, model=None, tools=(), seen=()):
    """Handle native Messages SSE, JSON-only gateways and the existing Responses adapter."""
    mime = (response.getheader("Content-Type", "") or "").split(";", 1)[0].strip().lower()
    if mime == "text/event-stream" and relay is not None:
        return messages_stream.message(response, model, tools, relay, deadline, seen, loads)
    data = response.read(messages_stream.LIMIT + 1)
    if len(data) > messages_stream.LIMIT:
        raise UpstreamError("Oversized provider reply")
    if isinstance(getattr(response, "length", None), int) and response.length:
        raise http.client.IncompleteRead(data)
    if responses and mime == "text/event-stream":
        return responses(data)
    return loads(data)


class HTTPS:
    """Share a rate-limit gate in the private run root. Locks never span sleep or I/O."""

    def __init__(self, host, port, folder, *, retry_connect=True, retry_429=True, logger=None):
        self.logger = logger
        self.host, self.port = host, port or 443
        self.folder = folder
        self.retry_connect, self.retry_429 = retry_connect, retry_429
        if folder is not None:
            identity = hashlib.sha256(f"{self.host}:{self.port}".encode()).hexdigest()[:16]
            self.gate = folder.parent / f".transport-{identity}.json"

    def log(self, event, **details):
        if self.logger:
            self.logger(event=event, **details)
        elif self.folder is not None:
            with (self.folder / "transport.jsonl").open("a", encoding="utf8") as f:
                print(json.dumps(dict(at=time.time(), event=event, **details)), file=f)

    def cooldown(self, seconds=0):
        if self.folder is None or not (self.retry_429 or self.retry_connect):
            return 0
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

    def wait(self, seconds, deadline, relay):
        if seconds >= remaining(deadline):
            raise TimeoutError("No request budget left for backoff")
        if relay is None:
            time.sleep(seconds)
        elif relay.stop.wait(seconds):
            raise UpstreamError("Client disconnected during backoff")

    def send(self, request, session_deadline, path, headers, consume, *, relay=None):
        deadline = min(session_deadline, time.monotonic() + RETRY_WINDOW)
        body = json.dumps(request, allow_nan=False).encode() if request is not None else None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            while pause := self.cooldown():
                self.log("cooldown", seconds=round(pause, 3))
                # Siblings released from the same gate must not all retry together.
                self.wait(pause + random.uniform(0, min(2, pause / 4)), deadline, relay)
            timeout = min(CONNECT_SECONDS, remaining(deadline))
            if not timeout:
                raise TimeoutError("Session deadline reached before connection")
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
                    if not self.retry_connect or attempt == MAX_ATTEMPTS:
                        raise
                else:
                    if body is None:
                        self.log("preflight_ok", attempt=attempt)
                        return
                    budget = remaining(deadline)
                    if not budget:
                        raise TimeoutError("Session deadline reached before request")
                    if relay and relay.disconnected:
                        raise UpstreamError("Client disconnected before request")
                    # After transmission begins only an explicit HTTP 429 may
                    # re-enter the loop. An interrupted stream may be billable.
                    try:
                        with socket_budget(con.sock, budget):
                            con.request("POST", path, body, headers)
                            response = con.getresponse()
                            if response.status == 429 and self.retry_429:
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
                                result = consume(response, deadline)
                                if attempt > 1:
                                    self.log("recovered", attempt=attempt)
                                return result
                    except messages_stream.StreamError:
                        self.log("stream_failed", attempt=attempt)
                        raise
                    except (OSError, http.client.HTTPException) as exc:
                        self.log("response_unknown", error=type(exc).__name__, attempt=attempt)
                        self.cooldown(COOLDOWN)
                        raise
            finally:
                con.close()
            self.wait(delay, deadline, relay)
