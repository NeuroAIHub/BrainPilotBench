"""Single-session CLI transport for the registered Psych-101 profiles.

Only the controller has the real provider key. The CLI receives a short-lived
loopback token. Preserve the CLI stream verbatim, outside the checkout.
"""

import contextlib
import http.server
from functools import cache
import importlib.util
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time

from scripts.psych101_runtime.protocol import MODEL, OPUS_MODEL, PROVIDERS, RESPONSES, enc, loads, need, profile as planned_profile, sha
from scripts.psych101_transport import UpstreamError, provider
from scripts import messages_stream as sse, research_session as rs
from scripts.provider_transport import CLIENT_TIMEOUT_MS
from scripts.psych101_fit import SESSION_SECONDS, remaining

TOOL = "mcp__fit__python"
TOOLS = frozenset((TOOL, "mcp__fit__write_file", "mcp__fit__read_file"))
LIMIT = 16 * 1024 * 1024
TRANSLATOR_SHA = "796991d7e5af5cfeed2b9bcb2ca39ec2aad2984dd854562bc731ff7c172d3fd4"


@cache
def translator():
    path = Path(__file__).resolve().parent / "flash_messages.py"
    need(
        path.resolve() == path and sha(path.read_bytes()) == TRANSLATOR_SHA,
        "请指定已核对的 Responses 转换器",
    )
    spec = importlib.util.spec_from_file_location("flash_translation", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    need(module.MODEL == MODEL and set(PROVIDERS) - {*RESPONSES, OPUS_MODEL} <= module.SUPPORTED_MODELS, "Unexpected translator model")
    return module


def texts(messages):
    for msg in messages:
        if msg["role"] != "user":
            continue
        content = msg["content"]
        if isinstance(content, str):
            yield content
        else:
            yield from (b["text"] for b in content if b["type"] in ("text", "input_text"))


def native_request(request, tools, history, system):
    need(history and not request.get("previous_response_id") and not request.get("conversation"),
         "Expected stateless request with registered prompt")
    need(all(t.get("type") == "function" for t in tools), "Unexpected tool type")
    reasoning = dict(request.get("reasoning") or {})
    need(reasoning.get("effort", "high") == "high", "Expected high reasoning")
    return dict(model=request["model"], tools=tools, input=history, instructions=system,
                reasoning=dict(reasoning, effort="high"), store=False, stream=True,
                parallel_tool_calls=False, include=["reasoning.encrypted_content"])


def check_native(message):
    need(message.get("object") == "response" and message["status"] == "completed",
         "Incomplete Responses reply")
    for item in message["output"]:
        need(item["type"] in ("message", "function_call", "reasoning"), "Unexpected response item")
        if item["type"] == "function_call":
            need(item["name"] in TOOLS, "拒绝未授权工具")
    usage = message["usage"]
    inp, out = usage["input_tokens"], usage["output_tokens"]
    cached = (usage.get("input_tokens_details") or {}).get("cached_tokens", 0)
    need(all(type(v) is int and v >= 0 for v in (inp, out, cached)) and cached <= inp,
         "Invalid Responses token counts")
    return dict(input_tokens=inp - cached, cache_read_input_tokens=cached, output_tokens=out)


class Bridge(http.server.HTTPServer):
    def __init__(self, folder, prompt, translation, upstream, *, model=MODEL):
        need(model in PROVIDERS, "Unexpected model")
        self.model = model
        self.started = time.monotonic()
        self.deadline = self.started + SESSION_SECONDS
        self.folder, self.prompt = folder, prompt
        self.translation, self.upstream = translation, upstream
        self.cache, self.receipts = {}, []
        self.seen = set()
        self.failed = False
        self.interruption = None
        self.segment = None
        self.secret = secrets.token_hex(32)
        super().__init__(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server_port}"

    def log_stream(self, **details):
        with (self.folder / "transport.jsonl").open("a", encoding="utf8") as f:
            print(json.dumps(dict(at=time.time(), **details)), file=f)

    def dispatch(self, request, relay=None):
        need(request["model"] == self.model, "请求模型不符")
        responses = self.model in RESPONSES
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
                    if responses:
                        item.pop("namespace")
                history.append(item)
            if responses:
                native = native_request(request, allowed, history, self.system)
            else:
                native, kinds = self.translation.translate_request(
                    dict(request, tools=allowed, input=history), self.cache, allowed_tools=TOOLS, model=self.model
                )
        else:
            need(not responses, "GPT requires Codex")
            native = dict(request, stream=bool(request.get("stream")))
        need(native["model"] == self.model, "转换后模型不符")
        need(sorted(t["name"] for t in native.get("tools", [])) == sorted(TOOLS), "Fit 工具未正确绑定")
        if responses:
            effort = native["reasoning"]["effort"]
        else:
            native["system"] = self.system
            need(self.prompt in texts(native["messages"]), "实际出站题面不符")
            effort = (native.get("output_config") or {}).get("effort")
            if self.model == OPUS_MODEL:
                need(effort == "high", "Opus requires high effort")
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
        if self.segment:
            self.segment.confirm(native["input"] if responses else native["messages"])
        if relay:
            relay.start()
        try:
            message = (
                provider(native, self.deadline, self.folder, relay=relay, seen=self.seen)
                if self.upstream is None else self.upstream(native)
            )
        except (UpstreamError, sse.StreamError, OSError, http.client.HTTPException) as error:
            self.interruption = str(error) if isinstance(error, UpstreamError) else type(error).__name__
            raise
        receipt["remaining_at_response_s"] = round(remaining(self.deadline), 3)
        need(message["model"] == self.model, "返回模型不符")
        if responses:
            usage = check_native(message)
        else:
            need(message["type"] == "message", "Unexpected Messages reply")
            need(
                all(b.get("name") in TOOLS for b in message["content"] if b["type"] == "tool_use"),
                "拒绝未授权工具",
            )
            usage = message["usage"]
        if relay and message.get("id"):
            need(message["id"] not in self.seen, "Duplicate Messages response")
            self.seen.add(message["id"])
        receipt.update(returned_model=message["model"], usage=usage)
        if self.segment:
            receipt["provider_usage"] = message["usage"]
            receipt["segment_id"] = self.segment.path.name
            if message.get("id"):
                receipt["response_id"] = sha(message["id"].encode())
        self.receipts.append(receipt)
        with (self.folder / "responses.jsonl").open("a") as trace:
            print(json.dumps(receipt), file=trace)
        if self.translation:
            if not responses:
                message = self.translation.response_from_message(message, kinds, self.cache, model=self.model)
            for item in message["output"]:
                if item.get("type") == "function_call" and item["name"] in TOOLS:
                    item.update(namespace="mcp__fit", name=item["name"].removeprefix("mcp__fit__"))
        if relay and relay.frames:
            return "text/event-stream", b""
        if request.get("stream"):
            stream = self.translation.stream_events if self.translation else translator().sse
            return "text/event-stream", b"".join(stream(message))
        return "application/json", json.dumps(message).encode()


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        app = self.server
        relay = None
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
            if not app.translation and request.get("stream"):
                relay = sse.Relay(self, app.log_stream)
            mime, body = app.dispatch(request, relay)
            if relay:
                relay.close(body)
                if relay.disconnected:
                    raise UpstreamError("Claude client disconnected")
                return
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception as exc:
            app.failed = True
            if relay and relay.started:
                relay.close()
                if relay.disconnected:
                    app.interruption = app.interruption or "Claude client disconnected"
            (app.folder / "transport-error.json").write_bytes(
                enc(
                    dict(
                        error=type(exc).__name__,
                        reason=app.interruption or (str(exc)[:120] if type(exc) is ValueError else "transport failure"),
                    )
                )
            )
            if not relay or not relay.started:
                with contextlib.suppress(OSError):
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
        profile == planned_profile(profile["arm_id"]) and profile["model"] == bridge.model,
        "请复核已登记的 Psych-101 启动参数",
    )
    if profile["harness"] == "claude-code":
        env.update(
            ANTHROPIC_BASE_URL=bridge.url,
            ANTHROPIC_API_KEY=bridge.secret,
            CLAUDE_CONFIG_DIR=str(home / ".claude"),
            CLAUDE_CODE_MAX_RETRIES="0",
            ENABLE_TOOL_SEARCH="false",
            MCP_TOOL_TIMEOUT="740000",
            API_TIMEOUT_MS=CLIENT_TIMEOUT_MS,
        )
        config = dict(mcpServers=dict(fit=dict(type="stdio", command="/usr/bin/env", args=mcp)))
        args = [
            cli,
            "-p",
            "--bare",
            "--model",
            profile["model"],
            "--tools",
            "",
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
            "--skip-git-repo-check",
            "--sandbox",
            "workspace-write",
            "--model",
            profile["model"],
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
        return args + profile["extra_args"] + ["-"], env
    return args + profile["extra_args"], env


def launch(profile, cli, runtime, index, folder, prompt, system, translation, *, upstream=None, resume=None):
    workspace = folder / "workspace"
    if not resume:
        workspace.mkdir(mode=0o700, exist_ok=False)
    raw = folder / "trajectory.jsonl"
    bound = dict(run_id=folder.name, harness=profile["harness"], profile=profile,
                 prompt_sha256=sha(prompt.encode()), system_sha256=sha(system.encode()), tools=sorted(TOOLS))
    with (
        rs.Segment(folder, workspace, bound, SESSION_SECONDS, resume) as segment,
        Bridge(folder, prompt, translation, upstream, model=profile["model"]) as bridge,
    ):
        bridge.system = system
        bridge.segment = segment
        bridge.cache = segment.client_cache
        bridge.started = time.monotonic()
        bridge.deadline = bridge.started + segment.begin()
        args, env = command(profile, cli, runtime, index, folder, segment.home, bridge, system)
        if resume:
            if translation:
                args[-1:] = ["resume", segment.sid, "-"]
            else:
                args.extend(["--resume", segment.sid])
            error = folder / "transport-error.json"
            if error.exists():
                # This fragment has already been preserved in the previous segment.
                error.rename(segment.path / "previous-error.json")
        thread = threading.Thread(target=bridge.serve_forever, daemon=True)
        thread.start()
        timed_out = False
        request_count = sum(1 for _ in rs.lines(folder / "requests.jsonl"))
        try:
            with raw.open("ab" if resume else "xb") as output, (segment.path / "cli.stderr").open("xb") as err:
                offset = output.tell()
                proc = subprocess.Popen(
                    args, env=env, cwd=workspace, stdin=subprocess.PIPE, stdout=output, stderr=err,
                    start_new_session=True,
                )
                try:
                    data = segment.text(prompt).encode()
                    if resume:
                        proc.stdin.write(data)
                        proc.stdin.flush()
                        segment.sent()
                        data = None
                    proc.communicate(data, timeout=remaining(bridge.deadline))
                except subprocess.TimeoutExpired:
                    timed_out = True
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
                finally:
                    elapsed = time.monotonic() - bridge.started
                    rs.save(folder / "elapsed.json", dict(seconds=elapsed + segment.elapsed))
                    rs.save(folder / "exit.json", dict(code=proc.returncode))
        finally:
            bridge.shutdown()
            thread.join()
        shutil.copyfile(segment.path / "cli.stderr", folder / "cli.stderr")
        rows = [loads(line) for line in raw.read_bytes()[offset:].splitlines() if line.strip()]
        if resume:
            need(rs.identifier(rows) == segment.sid, "missing resumed client ID")
        if translation:
            done = bool(rows and rows[-1].get("type") == "turn.completed")
        else:
            results = [v for v in rows if v.get("type") == "result"]
            done = len(results) == 1 and not results[0].get("is_error")
        if timed_out or elapsed + segment.elapsed > SESSION_SECONDS:
            outcome = "deadline"
        elif bridge.interruption:
            outcome = "interrupted"
        elif not bridge.failed and bridge.receipts and proc.returncode == 0 and done:
            outcome = "completed"
        else:
            outcome = "review"
        filenames = ["launch.json", "claim.json", "system.md", "prompt.md", "fit-calls.jsonl",
                     "trajectory.jsonl", "transport-error.json", "exit.json", "elapsed.json",
                     "requests.jsonl", "responses.jsonl", "transport.jsonl"]
        requests = sum(1 for _ in rs.lines(folder / "requests.jsonl")) - request_count
        segment.finish(outcome, elapsed, bridge.interruption, filenames, len(bridge.receipts),
                       requests - len(bridge.receipts))
        if timed_out:
            raise TimeoutError("Psych-101 research time limit exceeded")
        need(outcome == "completed", "会话未正常完成，核对控制端记录")
        return list(rs.lines(folder / "responses.jsonl"))
