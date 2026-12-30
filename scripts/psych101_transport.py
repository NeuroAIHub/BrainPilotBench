"""Bind the shared HTTPS transport to the Psych-101 provider registry."""

import os
import time
from urllib.parse import urlsplit

from scripts.psych101_runtime.protocol import MODEL, PROVIDERS, RESPONSES, loads, need
from scripts.provider_transport import (
    HTTPS,
    RETRY_WINDOW,
    UpstreamError,
    read_response,
    MAX_ATTEMPTS as MAX_ATTEMPTS,
    retry_after as retry_after,
)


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
        "需使用配置的 HTTPS 模型服务",
    )
    return url.hostname, url.port or 443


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


class Transport(HTTPS):
    def __init__(self, folder=None, *, model=MODEL):
        super().__init__(*endpoint(model), folder)
        self.model = model

    def exchange(self, request, session_deadline, *, relay=None, seen=()):
        if request is None:
            return self.send(None, session_deadline, None, None, None)
        need(request.get("model", self.model) == self.model, "Wrong model for transport")
        key = os.environ[PROVIDERS[self.model] + "_API_KEY"]
        responses = self.model in RESPONSES
        headers = {"content-type": "application/json"}
        if responses:
            headers["Authorization"] = "Bearer " + key
        else:
            headers.update({"anthropic-version": "2023-06-01", "x-api-key": key})

        def consume(response, deadline):
            if response.status != 200:
                raise UpstreamError(f"Provider HTTP {response.status}")
            return read_response(
                response,
                deadline,
                loads=loads,
                responses=completed_response if responses else None,
                relay=relay,
                model=self.model,
                tools={t["name"] for t in request.get("tools", [])},
                seen=seen,
            )

        return self.send(
            request,
            session_deadline,
            "/v1/responses" if responses else "/v1/messages",
            headers,
            consume,
            relay=relay,
        )


def preflight(folder=None, *, model=MODEL):
    """Handshake only. No HTTP payload, inference, credentials or model usage."""
    Transport(folder, model=model).exchange(None, time.monotonic() + RETRY_WINDOW)


def provider(request, deadline, folder=None, **options):
    return Transport(folder, model=request.get("model", MODEL)).exchange(request, deadline, **options)
