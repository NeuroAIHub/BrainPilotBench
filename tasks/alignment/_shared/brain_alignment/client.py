import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

from scripts.provider_transport import CLIENT_TIMEOUT_MS
from .broker import RESPONSES_MODELS, OPUS, MODEL, NAMES, Broker, Interruption, append
from .contract import require as need

SYSTEM = "You are an independent computational neuroscientist in a blinded research trial. Complete the research assignment by iterating on development experiments. Use only the listed tools. Submit the requested module through the submit tool exactly once. Only development data is available. No external tools or delegation. Never print raw participant data, vectors, or sample labels to the chat. Work with aggregate statistics. Tool output is filtered. Print concise lines of labelled aggregate metrics (e.g. score, layer, baseline, mean, RSA or gain) or shapes, at most 5 decimal values per line. Never print samples, identifiers, raw arrays or records. Issue one tool call at a time and wait for the result. Save your solution.py in /work and use submit with an empty source and your report, or submit the complete module directly. Finish only after submit confirms that the submission was frozen."
DEV = "Your working directory /work persists between calls. The grader is independent. You will not get any hidden feedback. Never try to access other directories or reconstruct withheld records."


def launch(cli, s, d, home, segment=None):
    sid = segment.sid if segment else None
    user_text = segment.text(s.prompt) if segment else s.prompt
    node = Path(shutil.which("node") or sys.executable).parent
    env = dict(
        PATH=os.pathsep.join([str(node), os.defpath]),
        LANG="C.UTF-8",
        HOME=str(home),
        LC_ALL="C.UTF-8",
        NO_PROXY="127.0.0.1,localhost",
        OPENBLAS_NUM_THREADS="1",
    )
    cli = str(cli)
    if not s.cx:
        env.update(
            CLAUDE_CONFIG_DIR=str(home / ".claude"),
            ANTHROPIC_BASE_URL=s.url,
            ANTHROPIC_API_KEY=s.secret,
            ANTHROPIC_MODEL=s.model,
            ANTHROPIC_DEFAULT_HAIKU_MODEL=s.model,
            ANTHROPIC_DEFAULT_SONNET_MODEL=s.model,
            ANTHROPIC_DEFAULT_OPUS_MODEL=s.model,
            CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
            DISABLE_TELEMETRY="1",
            DISABLE_AUTOUPDATER="1",
            API_TIMEOUT_MS=CLIENT_TIMEOUT_MS,
            CLAUDE_CODE_MAX_RETRIES="0",
            MCP_TOOL_TIMEOUT="230000",
            ENABLE_TOOL_SEARCH="false",
        )
        config = dict(
            mcpServers={
                "lab": dict(
                    type="stdio",
                    command=sys.executable,
                    args=["-IB", str(Path(__file__).with_name("mcp.py"))],
                    env={"LAB_PORT": str(s.server_port), "LAB_AUTH": s.secret},
                )
            }
        )
        args = [
            cli,
            "-p",
            "--bare",
            "--model",
            s.model,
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
            *[s.prefix + k for k in NAMES],
            "--system-prompt",
            SYSTEM + " " + DEV + " The lab tools are named mcp__lab__run_python and mcp__lab__submit.",
        ]
        if sid:
            args.extend(["--resume", sid])
        if s.model == OPUS:
            args.extend(["--effort", "high"])
    else:
        env.update(CODEX_HOME=str(home), SESSION_AUTH=s.secret)
        args = [cli, "app-server", "--stdio"]
        config = [
            'model_provider="lab"',
            'model_providers.lab.name="lab"',
            'model_providers.lab.base_url="' + s.url + '/v1"',
            'model_providers.lab.env_key="SESSION_AUTH"',
            'model_providers.lab.wire_api="responses"',
            "model_providers.lab.request_max_retries=0",
            "model_providers.lab.stream_max_retries=0",
            "model_providers.lab.stream_idle_timeout_ms=610000",
            'web_search="disabled"',
            "project_doc_max_bytes=0",
            "features.skip_host_skill_discovery=true",
        ]
        for name in [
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
        ]:
            config.append("features." + name + "=false")
        if s.model in RESPONSES_MODELS:
            config.append('model_reasoning_effort="high"')
        for c in config:
            args += ["-c", c]
    with (d / "cli.stderr").open("a") as err:
        p = subprocess.Popen(
            args,
            env=env,
            cwd=home,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=err,
            text=True,
            bufsize=1,
            start_new_session=True,
        )
        try:
            if s.cx:
                return codex(p, s, d, home, segment, user_text)
            p.stdin.write(user_text)
            p.stdin.flush()
            if segment:
                segment.sent()
            p.stdin.close()
            result = None
            for line in p.stdout:
                with (d / "trajectory.jsonl").open("a") as raw:
                    raw.write(line)
                a = json.loads(line)
                kind = a.get("type")
                if kind == "system" and a.get("subtype") == "init":
                    append(
                        d / "trace.jsonl",
                        event="init",
                        model=a.get("model"),
                        tools=a.get("tools"),
                        version=a.get("claude_code_version"),
                    )
                elif kind == "assistant":
                    m = a["message"]
                    append(
                        d / "trace.jsonl",
                        event=kind,
                        id=m.get("id"),
                        model=m.get("model"),
                        content=[b for b in m["content"] if b.get("type") in ("text", "tool_use")],
                    )
                elif kind == "result":
                    result = a
                    append(
                        d / "trace.jsonl",
                        event="finished",
                        error=a.get("is_error"),
                        summary=a.get("result", "")[:450].replace(s.secret, "[removed]"),
                        ids=list(a.get("modelUsage", {})),
                        turns=a.get("num_turns"),
                    )
            if p.wait(15) or not result or result.get("is_error"):
                raise ValueError("Claude session interrupted")
            need(not sid or result["session_id"] == sid, "different Claude session")
            return result["session_id"]
        finally:
            natural = p.poll()
            if natural is None:
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                    p.wait(5)
                except subprocess.TimeoutExpired:
                    os.killpg(p.pid, signal.SIGKILL)
                    p.wait()
                except ProcessLookupError:
                    pass
            for stream in (p.stdin, p.stdout):
                try:
                    stream.close()
                except BrokenPipeError:
                    pass
            append(
                d / "trace.jsonl",
                event="exit",
                returncode=p.returncode,
                controller_stopped_server=natural is None,
            )
            if s.cx:
                sessions = list((home / "sessions").glob("**/rollout-*.jsonl"))
                if len(sessions) == 1:
                    shutil.copyfile(sessions[0], d / "trajectory.jsonl")
                else:
                    logpath = d / "app-server.jsonl"
                    append(d / "trace.jsonl", event="rollout_not_found", raw_server_events=logpath.is_file())


def codex(p, s, d, home, segment, user_text):
    def log(**kw):
        append(d / "trace.jsonl", **kw)

    def send(m):
        p.stdin.write(json.dumps(m) + "\n")
        p.stdin.flush()

    def read_until(want):
        for line in p.stdout:
            with (d / "app-server.jsonl").open("a") as raw:
                raw.write(line)
            m = json.loads(line)
            method = m.get("method")
            a = m.get("params", {})
            if method == "item/tool/call":
                need(a["tool"] in NAMES, "unexpected Codex reply")
                rc, out = s.execute(a["tool"], a.get("arguments"))
                send(
                    {
                        "id": m["id"],
                        "result": {
                            "success": rc == 0,
                            "contentItems": [dict(type="inputText", text=out)],
                        },
                    }
                )
                log(event="tool", name=a["tool"], status=rc)
            elif method and "id" in m:
                raise RuntimeError("Unexpected request " + method)
            elif method == "item/completed":
                item = a["item"]
                t = item["type"]
                if t == "agentMessage":
                    log(event=t, text=item.get("text"))
                if t in (
                    "commandExecution",
                    "webSearch",
                    "fileChange",
                    "mcpToolCall",
                    "collabAgentToolCall",
                    "imageGeneration",
                ):
                    raise RuntimeError("Unexpected tool " + t)
            elif method == "error":
                log(event="cli_error", error=str(a)[:400].replace(s.secret, "[removed]"))
            elif method == "turn/completed":
                log(event="finished", status=a["turn"]["status"])
                need(a["turn"]["status"] == "completed", "unexpected Codex reply")
                return a["turn"]
            elif not method and "id" in m:
                if "error" in m:
                    raise RuntimeError(str(m["error"])[:400].replace(s.secret, "[removed]"))
                need(m["id"] == want, "unexpected Codex reply")
                return m["result"]
        raise RuntimeError("Codex disconnected")

    def call(i, method, par):
        send(dict(method=method, id=i, params=par))
        return read_until(i)

    call(
        1,
        "initialize",
        dict(
            clientInfo=dict(name="brain_score_alignment", version="1"),
            capabilities=dict(experimentalApi=True),
        ),
    )
    send(dict(method="initialized"))
    sid = segment.sid if segment else None
    if sid:
        info = call(
            2,
            "thread/resume",
            dict(
                threadId=sid,
                model=s.model,
                modelProvider="lab",
                approvalPolicy="never",
                cwd=str(home),
                sandbox="read-only",
                environments=[],
                allowProviderModelFallback=False,
            ),
        )
    else:
        info = call(
            2,
            "thread/start",
            dict(
                model=s.model,
                modelProvider="lab",
                allowProviderModelFallback=False,
                cwd=str(home),
                environments=[],
                ephemeral=False,
                approvalPolicy="never",
                sandbox="read-only",
                dynamicTools=[dict(t, deferLoading=False) for t in s.tools],
                baseInstructions=SYSTEM,
                developerInstructions=DEV,
            ),
        )
    need(info["model"] == s.model, "unexpected Codex reply")
    tid = info["thread"]["id"]
    need(not sid or sid == tid, "different Codex thread")
    log(event="init", model=info["model"], provider=info.get("modelProvider"))
    call(
        3,
        "turn/start",
        {
            "threadId": tid,
            **({"effort": "high"} if s.model in RESPONSES_MODELS else {}),
            "environments": [],
            "input": [dict(type="text", text=user_text, text_elements=[])],
        },
    )
    if segment:
        segment.sent()
    read_until(None)
    return tid


def run_cli(harness, cli, d, prompt, tools, execute, *, mock=False, model=MODEL, segment=None):
    broker = Broker(d, harness, prompt, tools, execute, mock, model=model)
    try:
        if segment:
            broker.segment = segment
            broker.deadline = segment.started + segment.limit - segment.elapsed
            broker.cache = segment.client_cache
            thread = launch(cli, broker, d, segment.home, segment)
        else:
            with tempfile.TemporaryDirectory(dir=d) as home:
                thread = launch(cli, broker, d, Path(home))
        need(not broker.failed and broker.usage, "client did not complete")
        return thread
    finally:
        broker.shutdown()
        broker.server_close()
        if broker.interruption is not None:
            raise Interruption(broker.interruption)
