"""Owner-side, single-run Brain-Score query ledger and frozen-submission grader."""
import argparse
from contextlib import closing, contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import secrets
import signal
import socketserver
import sqlite3
import sys

LAYERS = 32
LIMIT = 4


def read_contract(task):
    contract = json.loads((task / "contract.json").read_text())
    if contract["task_id"] != task.name:
        raise ValueError("task identity mismatch")
    if (contract["layer_count"], contract["query_budget"]) != (LAYERS, LIMIT):
        raise ValueError("task contract and broker limits disagree")
    return contract


def lock_digest(task):
    return hashlib.sha256((task / "data.lock").read_bytes()).hexdigest()


@contextmanager
def connect(path):
    uri = path.resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as db, db:
        yield db


def read_table(task, table_path):
    contract = read_contract(task)
    payload = table_path.read_bytes()
    if hashlib.sha256(payload).hexdigest() != contract["score_table_sha256"]:
        raise ValueError("score table digest differs from the frozen contract")
    table = json.loads(payload)
    if (table["task_id"], table["data_lock_sha256"]) != (task.name, lock_digest(task)):
        raise ValueError("score table belongs to another task or data revision")
    for key, low in (("development", -1), ("holdout", 0)):
        values = table[key]
        if not isinstance(values, list) or len(values) != LAYERS:
            raise ValueError("expected 32 scores: " + key)
        if not all(type(v) in (float, int) and math.isfinite(v) and low <= v <= 1 for v in values):
            raise ValueError("invalid 32-layer score table: " + key)
    return table


def initialize(task, table_path, path):
    table = read_table(task, table_path)
    # Exclusive creation makes starting a second broker on a run fail closed.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    try:
        with connect(path) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE session(id TEXT, task TEXT, score_digest TEXT, selected INTEGER)")
            db.execute("INSERT INTO session VALUES (?, ?, ?, NULL)",
                       (secrets.token_hex(16), task.name, read_contract(task)["score_table_sha256"]))
            db.execute("CREATE TABLE scores(layer INTEGER PRIMARY KEY, development REAL, holdout REAL)")
            db.executemany("INSERT INTO scores VALUES (?, ?, ?)",
                           zip(range(LAYERS), table["development"], table["holdout"]))
            db.execute("CREATE TABLE queries(position INTEGER PRIMARY KEY, layer INTEGER UNIQUE)")
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def request(db, action, layer):
    if action not in ("query", "select") or type(layer) is not int or not 0 <= layer < LAYERS:
        raise ValueError("expected query/select and an integer block from 0 to 31")
    with db:
        db.execute("BEGIN IMMEDIATE")
        run_id, task, _, chosen = db.execute("SELECT * FROM session").fetchone()
        queried = [r[0] for r in db.execute("SELECT layer FROM queries ORDER BY position")]
        if action == "select":
            if layer not in queried or chosen not in (None, layer):
                raise ValueError("select one queried layer; the final choice is immutable")
            db.execute("UPDATE session SET selected=?", (layer,))
            return {"task_id": task, "session": run_id, "layer": layer}
        if chosen is not None:
            raise ValueError("selection already closed")
        if layer not in queried:
            if len(queried) >= LIMIT:
                raise ValueError("four distinct layers already queried")
            db.execute("INSERT INTO queries(layer) VALUES (?)", (layer,))
            queried.append(layer)
        value = db.execute("SELECT development FROM scores WHERE layer=?", (layer,)).fetchone()[0]
        return {"layer": layer, "development": value, "remaining": LIMIT - len(queried)}


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(5)
        try:
            message = json.loads(self.rfile.readline(2048))
            with connect(self.server.database) as db:
                result = request(db, message["action"], message["layer"])
        except (KeyError, TypeError, ValueError, TimeoutError) as exc:
            result = {"error": str(exc)}
        self.wfile.write(json.dumps(result).encode() + b"\n")


def serve(path, socket_path):
    with connect(path) as db:
        db.execute("SELECT id FROM session").fetchone()
    with socketserver.UnixStreamServer(str(socket_path), Handler) as server:
        server.database = path
        try:
            server.serve_forever()
        finally:
            socket_path.unlink(missing_ok=True)


def grade(task, path, artifact):
    if artifact.is_symlink() or not artifact.is_file() or artifact.stat().st_size > 2048:
        raise ValueError("missing or invalid selection receipt")
    receipt = json.loads(artifact.read_bytes())
    with connect(path) as db:
        run_id, task_id, digest, chosen = db.execute("SELECT * FROM session").fetchone()
        if task_id != task.name or digest != read_contract(task)["score_table_sha256"] or chosen is None:
            raise ValueError("wrong session or selection not closed")
        if (not isinstance(receipt, dict) or type(receipt.get("layer")) is not int
                or receipt != {"task_id": task_id, "session": run_id, "layer": chosen}):
            raise ValueError("receipt differs from the assigned session")
        scores = dict(db.execute("SELECT layer, holdout FROM scores"))
        queried = [r[0] for r in db.execute("SELECT layer FROM queries ORDER BY position")]
    first = scores[queried[0]]
    return {"brain_score": scores[chosen], "first_choice_score": first,
            "search_gain": scores[chosen] - first, "queries_used": len(queried),
            "official_layer_score": scores[read_contract(task)["official_layer"]]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    init = commands.add_parser("init")
    init.add_argument("task", type=Path)
    init.add_argument("table", type=Path)
    init.add_argument("database", type=Path)
    server = commands.add_parser("serve")
    server.add_argument("database", type=Path)
    server.add_argument("socket", type=Path)
    check = commands.add_parser("grade")
    check.add_argument("task", type=Path)
    args = parser.parse_args()
    if args.action == "init":
        initialize(args.task, args.table, args.database)
    elif args.action == "serve":
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        serve(args.database, args.socket)
    else:
        path = os.environ.get("BPB_BRAINSCORE_EVALUATOR_DB")
        if not path or not Path(path).is_file():
            raise ValueError("private evaluator data missing: set BPB_BRAINSCORE_EVALUATOR_DB")
        values = grade(args.task, Path(path), Path("artifacts/selection.json"))
        print(">>>>> BPB_SCORES", json.dumps(values, allow_nan=False), "<<<<< BPB_SCORES", sep="\n")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, sqlite3.Error) as error:
        sys.exit(str(error))
