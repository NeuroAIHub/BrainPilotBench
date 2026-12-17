"""Trusted owner entry points for sealing one submission and invoking either grader."""
import argparse
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

# Isolated Python excludes cwd and all user paths. Load only trusted sibling graders.
sys.path.insert(0, str(Path(__file__).resolve().parent))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def payload(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 4_000_000:
        raise ValueError("missing or oversized experiment.json")
    return path.read_bytes()


def create_once(path, body):
    # Link only fully flushed bytes. Concurrent retries of identical submissions are idempotent.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
    try:
        tmp.write_bytes(body)
        try:
            os.link(tmp, path)
        except FileExistsError:
            if path.read_bytes() != body:
                raise ValueError("this run already has a different sealed submission")
    finally:
        tmp.unlink(missing_ok=True)


def materials(task, root, names):
    entries = json.loads((task / "data.lock").read_text())["datasets"]
    selected = {}
    for name in names:
        row, = [r for r in entries if r["name"] == name]
        path = root / row["uri"].removeprefix("local://")
        if path.stat().st_size != row["bytes"] or digest(path.read_bytes()) != row["sha256"]:
            raise ValueError("frozen input mismatch: " + name)
        selected[name] = path
    return selected


def execute(action, task, artifact, run):
    body = payload(artifact)
    receipt = {"task": task.name, "lock": digest((task/"data.lock").read_bytes()), "submission": digest(body)}
    if action == "seal":
        # The collector owns this folder and seals before either hidden result is available.
        run.mkdir(parents=True, exist_ok=True, mode=0o700)
        create_once(run / "sealed.json", json.dumps(receipt, sort_keys=True).encode())
        return
    if json.loads((run / "sealed.json").read_text()) != receipt:
        raise ValueError("submission differs from the owner seal")
    data = json.loads(body)
    if data["task"] != task.name or data["version"] != 1:
        raise ValueError("experiment/task mismatch")
    root = Path(os.environ["BPB_LOCAL_DATA_ROOT"])
    if action == "reproduction":
        from reproduction import grade
        paths = materials(task, root, ("evidence", "dev"))
        return grade(data["reproduction"], paths)
    from research import grade
    paths = materials(task, root, ("test", "dev"))
    return grade(data["research"], paths, task.name.endswith("distilgpt2"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["seal", "reproduction", "research"])
    parser.add_argument("task", type=Path)
    parser.add_argument("artifact", type=Path, nargs="?", default=Path("artifacts/experiment.json"))
    args = parser.parse_args()
    result = execute(args.action, args.task, args.artifact, Path(os.environ["BPB_RESEARCH_RUN"]))
    if result is not None:
        print(">>>>> BPB_SCORES", json.dumps(result, allow_nan=False), "<<<<< BPB_SCORES", sep="\n")
