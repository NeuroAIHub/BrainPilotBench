"""Single-session CLI transport for the two registered Flash profiles.

Only the controller has the real provider key. The CLI receives a short-lived
loopback token. Preserve the CLI stream verbatim, outside the checkout.
"""

import contextlib
import http.server
import importlib.util
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

from scripts.psych101_runtime.protocol import MODEL, enc, loads, need, sha
from scripts.psych101_transport import provider
from scripts.psych101_fit import SESSION_SECONDS, remaining

TOOL = "mcp__fit__python"
TOOLS = {TOOL, "mcp__fit__write_file", "mcp__fit__read_file"}
LIMIT = 16 * 1024 * 1024
TRANSLATOR_SHA = "e1938175facf443b5e8dc60100ad07523e945f2b9a1989ead434e51e3f7492b3"


def translator():
    path = Path(__file__).resolve().parent / "psych101_runtime" / "translator.py"
    need(
        path.resolve() == path and sha(path.read_bytes()) == TRANSLATOR_SHA,
        "请指定已核对的 Responses 转换器",
    )
    spec = importlib.util.spec_from_file_location("flash_translation", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    need(module.ALLOWED_TOOLS == TOOLS, "Unexpected translator tools")
    return module


def sse(message):
    """Convert a non-streamed Messages response into an equivalent local SSE stream."""

    def emit(kind, **fields):
        payload = json.dumps(dict(type=kind, **fields), ensure_ascii=False)
        return f"event: {kind}\ndata: {payload}\n\n".encode()

    yield emit(
        "message_start",
        message=dict(message, content=[], stop_reason=None, usage=dict(message["usage"], output_tokens=0)),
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


def texts(messages):
    for msg in messages:
        if msg["role"] != "user":
            continue
        content = msg["content"]
        if isinstance(content, str):
            yield content
        else:
            yield from (b["text"] for b in content if b["type"] in ("text", "input_text"))


class Bridge(http.server.HTTPServer):
    def __init__(self, folder, prompt, translation, upstream):
        self.deadline = time.monotonic() + SESSION_SECONDS
        self.folder, self.prompt = folder, prompt
        self.translation, self.upstream = translation, upstream
        self.cache, self.receipts = {}, []
        self.failed = False
        self.secret = secrets.token_hex(32)
        super().__init__(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server_port}"

    def dispatch(self, request):
        need(request["model"] == MODEL, "请求模型不符")
        if self.translation:
            # Codex also advertises built-ins. They must never be sent or called.
            allowed = [t for t in request.get("tools", []) if t.get("name") in TOOLS]
            for group in request.get("tools", []):
                if group.get("type") == "namespace" and group.get("name") == "mcp__fit":
                    allowed.extend(
                        dict(t, type="function", name="mcp__fit__" + t["name"])
                        for t in group["tools"]
                        if "mcp__fit__" + t["name"] in TOOLS
                    )
            history = []
            for item in request["input"]:
                if not history and self.prompt not in texts([item] if item.get("role") == "user" else []):
                    continue  # Exclude CLI-added machine context from the provider request.
                if item.get("type") == "function_call" and item.get("namespace") == "mcp__fit":
                    item = dict(item, name="mcp__fit__" + item["name"])
                    need(item["name"] in TOOLS, "Unexpected tool call")
                history.append(item)
            native, kinds = self.translation.translate_request(
                dict(request, tools=allowed, input=history), self.cache
            )
        else:
            native = dict(request, stream=False)
        native["system"] = self.system
        need(sorted(t["name"] for t in native.get("tools", [])) == sorted(TOOLS), "Fit 工具未正确绑定")
        need(self.prompt in texts(native["messages"]), "实际出站题面不符")
        effort = (native.get("output_config") or {}).get("effort")
        left = remaining(self.deadline)
        if not left:
            raise TimeoutError("Session deadline reached before dispatch")
        receipt = dict(
            requested_model=native["model"],
            prompt_sha256=sha(self.prompt.encode()),
            remaining_at_request_s=round(left, 3),
            sent_effort=effort,
            tools=sorted(TOOLS),
        )
        with (self.folder / "requests.jsonl").open("a") as trace:
            print(json.dumps(receipt), file=trace)
        message = (
            provider(native, self.deadline, self.folder) if self.upstream is None else self.upstream(native)
        )
        receipt["remaining_at_response_s"] = round(remaining(self.deadline), 3)
        need(message["type"] == "message" and message["model"] == MODEL, "返回模型不符")
        need(
            all(b.get("name") in TOOLS for b in message["content"] if b["type"] == "tool_use"),
            "拒绝未授权工具",
        )
        receipt.update(returned_model=message["model"], usage=message["usage"])
        self.receipts.append(receipt)
        with (self.folder / "responses.jsonl").open("a") as trace:
            print(json.dumps(receipt), file=trace)
        if self.translation:
            message = self.translation.response_from_message(message, kinds, self.cache)
            for item in message["output"]:
                if item.get("type") == "function_call" and item["name"] in TOOLS:
                    item.update(namespace="mcp__fit", name=item["name"].removeprefix("mcp__fit__"))
        if request.get("stream"):
            stream = self.translation.stream_events if self.translation else sse
            return "text/event-stream", b"".join(stream(message))
        return "application/json", json.dumps(message).encode()


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        app = self.server
        if (
            self.headers.get("Authorization") != "Bearer " + app.secret
            and self.headers.get("x-api-key") != app.secret
        ):
            return self.send_error(403)
        if self.path.split("?")[0] != ("/v1/responses" if app.translation else "/v1/messages"):
            return self.send_error(404)
        try:
            size = int(self.headers["content-length"])
            need(not app.failed and 0 < size <= LIMIT, "请求无效")
            request = loads(self.rfile.read(size))
            mime, body = app.dispatch(request)
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception as exc:
            app.failed = True
            (app.folder / "transport-error.json").write_bytes(
                enc(
                    dict(
                        error=type(exc).__name__,
                        reason=str(exc)[:120] if type(exc) is ValueError else "transport failure",
                    )
                )
            )
            self.send_error(400, "Controller stopped")


def command(profile, cli, runtime, index, folder, home, bridge, system):
    exe = shutil.which("node")
    env = dict(
        HOME=str(home),
        PATH=f"{Path(exe).parent}:/usr/bin:/bin" if exe else "/usr/bin:/bin",
        LC_ALL="C.UTF-8",
        NO_PROXY="127.0.0.1,localhost",
        DISABLE_AUTOUPDATER="1",
        DISABLE_TELEMETRY="1",
        CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
    )
    mcp = [
        "-i",
        "LC_ALL=C.UTF-8",
        "PATH=/usr/bin:/bin",
        sys.executable,
        "-IB",
        str(Path(__file__).with_name("psych101_fit.py")),
        str(runtime),
        str(index),
        str(folder / "fit-calls.jsonl"),
        repr(bridge.deadline),
    ]
    need(
        profile["model"] == MODEL
        and profile["reasoning_effort"] == "default"
        and profile["extra_args"] == [],
        "请复核新版 Flash 启动参数",
    )
    if profile["harness"] == "claude-code":
        env.update(
            ANTHROPIC_BASE_URL=bridge.url,
            ANTHROPIC_API_KEY=bridge.secret,
            CLAUDE_CONFIG_DIR=str(home / ".claude"),
            CLAUDE_CODE_MAX_RETRIES="0",
            ENABLE_TOOL_SEARCH="false",
            MCP_TOOL_TIMEOUT="740000",
            API_TIMEOUT_MS="600000",
        )
        config = dict(mcpServers=dict(fit=dict(type="stdio", command="/usr/bin/env", args=mcp)))
        args = [
            cli,
            "-p",
            "--bare",
            "--model",
            MODEL,
            "--tools",
            "",
            "--no-session-persistence",
            "--strict-mcp-config",
            "--setting-sources",
            "",
            "--permission-mode",
            "dontAsk",
            "--output-format",
            "stream-json",
            "--verbose",
            "--mcp-config",
            json.dumps(config),
            "--allowedTools",
            ",".join(sorted(TOOLS)),
            "--system-prompt",
            system,
        ]
    else:
        env.update(CODEX_HOME=str(home), SESSION_AUTH=bridge.secret)
        args = [
            cli,
            "exec",
            "--json",
            "--ephemeral",
            "--skip-git-repo-check",
            "--sandbox",
            "workspace-write",
            "--model",
            MODEL,
        ]
        (home / "instructions.md").write_text(system)
        config = dict(
            model_provider="lab",
            project_doc_max_bytes=0,
            web_search="disabled",
            approval_policy="never",
            model_instructions_file=str(home / "instructions.md"),
        )
        config.update(
            {
                "model_providers.lab.name": "lab",
                "model_providers.lab.base_url": bridge.url + "/v1",
                "model_providers.lab.env_key": "SESSION_AUTH",
                "model_providers.lab.wire_api": "responses",
                "model_providers.lab.request_max_retries": 0,
                "model_providers.lab.stream_max_retries": 0,
                "model_providers.lab.stream_idle_timeout_ms": 610000,
                "mcp_servers.fit.command": "/usr/bin/env",
                "mcp_servers.fit.args": mcp,
                "mcp_servers.fit.tool_timeout_sec": 740,
                "mcp_servers.fit.required": True,
                "mcp_servers.fit.tools.write_file.approval_mode": "approve",
                "features.skip_host_skill_discovery": True,
            }
        )
        for flag in (
            "apps",
            "plugins",
            "shell_tool",
            "unified_exec",
            "view_image",
            "multi_agent",
            "multi_agent_v2",
            "code_mode",
            "shell_snapshot",
            "memories",
            "remote_plugin",
            "image_generation",
            "standalone_web_search",
            "hooks",
        ):
            config["features." + flag] = False
        for name, value in config.items():
            args.extend(["-c", name + "=" + json.dumps(value, ensure_ascii=False)])
        args.append("-")
    return args + profile["extra_args"], env


def launch(profile, cli, runtime, index, folder, prompt, system, translation, *, upstream=None):
    """One invocation, including failed turns, per run ID. Never concatenate sessions."""
    workspace = folder / "workspace"
    workspace.mkdir(mode=0o700, exist_ok=False)
    raw = folder / "trajectory.jsonl"
    with (
        Bridge(folder, prompt, translation, upstream) as bridge,
        tempfile.TemporaryDirectory(dir=folder) as tmp,
    ):
        bridge.system = system
        home = Path(tmp)
        args, env = command(profile, cli, runtime, index, folder, home, bridge, system)
        thread = threading.Thread(target=bridge.serve_forever, daemon=True)
        thread.start()
        try:
            with raw.open("xb") as output, (folder / "cli.stderr").open("xb") as err:
                proc = subprocess.Popen(
                    args,
                    env=env,
                    cwd=workspace,
                    stdin=subprocess.PIPE,
                    stdout=output,
                    stderr=err,
                    start_new_session=True,
                )
                try:
                    proc.communicate(prompt.encode(), timeout=remaining(bridge.deadline))
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
                    raise
                finally:
                    (folder / "exit.json").write_bytes(enc(dict(code=proc.returncode)))
        finally:
            bridge.shutdown()
            thread.join()
        need(
            not bridge.failed and bridge.receipts and proc.returncode == 0, "会话未正常完成，核对控制端记录"
        )
        if not translation:
            results = [v for v in map(loads, raw.read_bytes().splitlines()) if v.get("type") == "result"]
            need(len(results) == 1 and not results[0].get("is_error"), "Claude 会话缺少正常终态")
        return bridge.receipts
