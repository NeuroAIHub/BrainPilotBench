"""A separate workspace per session. No free-form answer is ever a submission."""

import ast
import hashlib
import os
from pathlib import Path
import stat
import tempfile

LIMITS = {"model.py": 256 * 1024, "report.md": 64 * 1024}
PATH_SCHEMA = {"type": "string", "enum": list(LIMITS)}
WRITE = {
    "name": "write_file",
    "annotations": {"readOnlyHint": False, "openWorldHint": False, "idempotentHint": True},
    "description": "Create or replace a real file in your private workspace. Write complete model.py and report.md before ending. Correct errors by writing the file again.",
    "inputSchema": {
        "type": "object",
        "required": ["path", "content"],
        "additionalProperties": False,
        "properties": {"path": PATH_SCHEMA, "content": {"type": "string", "maxLength": LIMITS["model.py"]}},
    },
}
READ = {
    "name": "read_file",
    "description": "Read your current workspace model.py or report.md.",
    "annotations": {"readOnlyHint": True, "openWorldHint": False},
    "inputSchema": {
        "type": "object",
        "required": ["path"],
        "additionalProperties": False,
        "properties": {"path": PATH_SCHEMA},
    },
}


def validate(path, data):
    if path not in LIMITS or not data.strip() or len(data) > LIMITS[path]:
        raise ValueError("Missing, empty or oversized workspace file")
    text = data.decode("utf-8")
    if path == "model.py":
        # Parse only. Agent code runs exclusively inside the offline worker.
        tree = ast.parse(text, filename=path)
        compile(tree, path, "exec", dont_inherit=True)
        functions = [n.name for n in tree.body if isinstance(n, ast.FunctionDef)]
        classes = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Model"]
        if functions.count("fit") != 1 or len(classes) != 1:
            raise ValueError("Define fit(path, seed) and class Model exactly once")
        methods = {n.name for n in classes[0].body if isinstance(n, ast.FunctionDef)}
        if not {"predict_next", "event"} <= methods:
            raise ValueError("Model requires predict_next and event")
    return text


def target(workspace, path):
    if type(path) is not str or path not in LIMITS:
        raise ValueError("Only model.py and report.md may be accessed")
    if (
        workspace.resolve(strict=True) != workspace
        or not workspace.is_dir()
        or workspace.stat().st_mode & 0o077
    ):
        raise ValueError("Expected private workspace without links")
    dest = workspace / path
    if os.path.lexists(dest):
        meta = dest.lstat()
        if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_size > LIMITS[path]:
            raise ValueError("Expected a single regular workspace file")
    return dest


def read_file(workspace, path):
    dest = target(workspace, path)
    with open(dest, "rb", opener=lambda name, flags: os.open(name, flags | os.O_NOFOLLOW)) as f:
        data = f.read(LIMITS[path] + 1)
    return validate(path, data)


def write_file(workspace, path, content):
    dest = target(workspace, path)
    if type(content) is not str:
        raise ValueError("Expected UTF-8 text")
    data = content.encode()
    validate(path, data)
    # Never lose the last valid file to a truncated correction.
    with tempfile.NamedTemporaryFile(dir=workspace, delete=False) as f:
        temp = Path(f.name)
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    try:
        os.replace(temp, dest)
    finally:
        temp.unlink(missing_ok=True)
    return f"Saved {path} ({len(data)} bytes), SHA-256 {hashlib.sha256(data).hexdigest()}"
