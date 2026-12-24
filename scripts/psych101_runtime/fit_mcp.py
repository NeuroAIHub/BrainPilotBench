"""Narrow stdio tool for the experiment. The launcher fixes the task and filesystem."""

from . import workspace
import hashlib
import json
import os
import selectors
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
MAX_CODE = 256 * 1024
MAX_OUTPUT = 16 * 1024
TIMEOUT = 720
TOOL = {
    "name": "python",
    "annotations": {"readOnlyHint": True, "openWorldHint": False},
    "description": "Run Python offline to inspect this task's read-only Fit file at FIT_PATH (/fit.jsonl), test code and print diagnostics. Each call starts fresh and allows 12 minutes and 16 KiB of combined output. Use load_model() to import your saved model.py in the sandbox. No shell, network or held-out data.",
    "inputSchema": {
        "type": "object",
        "required": ["code"],
        "additionalProperties": False,
        "properties": {"code": {"type": "string", "maxLength": MAX_CODE}},
    },
}


def worker(runtime, index, code, timeout=TIMEOUT, *, workspace_dir=None):
    if type(index) is not int or index not in range(6):
        raise ValueError("Invalid Fit worker")
    if type(code) is not str or len(code.encode()) > MAX_CODE:
        raise ValueError("Expected up to 256 KiB of Python")
    job = {"code": code}
    if workspace_dir and (workspace_dir / "model.py").exists():
        job["model"] = workspace.read_file(workspace_dir, "model.py")
    root = runtime / f"fit-box-{index}"
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Missing isolated environment")
    args = [sys.executable, "-I", "-B", "-u", str(HERE / "box.py"), "debug", str(root), "65013", "65013"]
    env = dict(
        PATH="/usr/bin:/bin",
        LC_ALL="C.UTF-8",
        OPENBLAS_NUM_THREADS="1",
        OMP_NUM_THREADS="1",
        MKL_NUM_THREADS="1",
    )
    deadline = time.monotonic() + timeout
    data = bytearray()
    with subprocess.Popen(
        args,
        cwd="/",
        env=env,
        close_fds=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    ) as proc:
        try:
            payload = memoryview((json.dumps(job) + "\n").encode())
            with selectors.DefaultSelector() as sel:
                sel.register(proc.stdout, selectors.EVENT_READ)
                sel.register(proc.stdin, selectors.EVENT_WRITE)
                while sel.get_map():
                    left = deadline - time.monotonic()
                    if left <= 0:
                        return "Debug execution timed out.", True
                    for key, kind in sel.select(left):
                        if kind == selectors.EVENT_WRITE:
                            try:
                                payload = payload[os.write(key.fd, payload[:4096]) :]
                            except BrokenPipeError:
                                payload = payload[:0]
                            if not payload:
                                sel.unregister(key.fileobj)
                                proc.stdin.close()
                        else:
                            part = os.read(key.fd, 4096)
                            if not part:
                                sel.unregister(key.fileobj)
                                continue
                            data.extend(part)
                            if len(data) > MAX_OUTPUT:
                                return data[:MAX_OUTPUT].decode(
                                    errors="replace"
                                ) + "\nOutput limit reached. Print a smaller summary.", True
            try:
                status = proc.wait(timeout=max(0.01, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                return "Debug execution timed out.", True
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    text = data.decode(errors="replace").replace(str(HERE), "<runtime>")
    return text or f"Process exited with status {status}.", status != 0


def serve(index, audit, invoke, file_call):
    for line in sys.stdin:
        message = json.loads(line)
        if "id" not in message:
            continue
        method = message.get("method")
        params = message.get("params", {})
        response = {"jsonrpc": "2.0", "id": message["id"]}
        if method == "initialize":
            response["result"] = {
                "protocolVersion": params.get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "psych101-fit", "version": "2.0.0"},
            }
        elif method == "ping":
            response["result"] = {}
        elif method == "tools/list":
            response["result"] = {"tools": [TOOL, workspace.WRITE, workspace.READ]}
        elif method == "tools/call" and params.get("name") in ("write_file", "read_file"):
            text, error = file_call(params["name"], params.get("arguments"))
            response["result"] = {"content": [{"type": "text", "text": text}], "isError": error}
        elif method == "tools/call" and params.get("name") == "python":
            fields = params.get("arguments")
            start = time.monotonic()
            try:
                if not isinstance(fields, dict) or set(fields) != {"code"}:
                    raise ValueError("Only code is accepted")
                text, error = invoke(index, fields["code"])
            except (TypeError, ValueError, OSError) as exc:
                text, error = str(exc).replace(str(HERE), "<runtime>"), True
            if audit is not None:
                # Store code locally for later analysis, never transcripts or tool output.
                revision = None
                if (
                    isinstance(fields, dict)
                    and type(fields.get("code")) is str
                    and len(fields["code"].encode()) <= MAX_CODE
                ):
                    content = fields["code"].encode()
                    revision = hashlib.sha256(content).hexdigest()
                    directory = Path(audit).parent / "fit-sources"
                    directory.mkdir(mode=0o700, exist_ok=True)
                    target = directory / (revision + ".py")
                    if not target.exists():
                        with target.open("xb") as stream:
                            os.fchmod(stream.fileno(), 0o600)
                            stream.write(content)
                with open(audit, "a", encoding="utf-8") as log:
                    print(
                        json.dumps(
                            dict(
                                at=int(time.time()),
                                seconds=round(time.monotonic() - start, 2),
                                error=error,
                                script_sha256=revision,
                            )
                        ),
                        file=log,
                    )
            response["result"] = {"content": [{"type": "text", "text": text}], "isError": error}
        else:
            response["error"] = {"code": -32601, "message": "Method not found"}
        print(json.dumps(response), flush=True)
