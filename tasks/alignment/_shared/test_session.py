"""Regression checks for the four-query boundary and immutable submission receipt."""
import concurrent.futures
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
import tempfile
import unittest

from baselines import baselines
from session import connect, grade, initialize, lock_digest, request


class SessionTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.task = root / "fixture-task"
        self.task.mkdir()
        (self.task / "data.lock").write_text('{"datasets": []}')
        self.table = root / "scores.json"
        self.db = root / "session.db"
        self.receipt = root / "selection.json"
        self.data = {"task_id": self.task.name, "data_lock_sha256": lock_digest(self.task),
                     "development": [i / 32 for i in range(32)], "holdout": [1 - i / 32 for i in range(32)]}
        self.table.write_text(json.dumps(self.data))
        self.bind_table()
        initialize(self.task, self.table, self.db)

    def bind_table(self):
        digest = hashlib.sha256(self.table.read_bytes()).hexdigest()
        (self.task / "contract.json").write_text(json.dumps(
            {"task_id": self.task.name, "official_layer": 5, "layer_count": 32,
             "query_budget": 4, "score_table_sha256": digest}))

    def call(self, action, layer):
        with connect(self.db) as db:
            return request(db, action, layer)

    def test_simultaneous_queries_cannot_bypass_budget(self):
        def try_layer(i):
            try:
                return self.call("query", i)["layer"]
            except ValueError:
                return None
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            accepted = [i for i in pool.map(try_layer, range(8)) if i is not None]
        self.assertEqual(len(accepted), 4)
        self.assertEqual(self.call("query", accepted[0])["remaining"], 0)
        with self.assertRaises(ValueError):
            self.call("query", 10)

    def test_final_receipt_and_replay(self):
        with self.assertRaises(ValueError):
            self.call("select", 6)
        for invalid in (True, 1.0, -1, 32, "1"):
            with self.assertRaises(ValueError):
                self.call("query", invalid)
        self.assertEqual(set(self.call("query", 5)), {"layer", "remaining", "development"})
        self.call("query", 7)
        receipt = self.call("select", 7)
        self.assertEqual(receipt, self.call("select", 7))
        with self.assertRaises(ValueError):
            self.call("select", 5)
        with self.assertRaises(ValueError):
            self.call("query", 5)
        self.receipt.write_text(json.dumps(receipt))
        result = grade(self.task, self.db, self.receipt)
        self.assertEqual(result["queries_used"], 2)
        self.assertEqual(result["search_gain"], -2 / 32)
        new_db = self.db.with_suffix(".other")
        initialize(self.task, self.table, new_db)
        with connect(new_db) as db:
            request(db, "query", 7)
            request(db, "select", 7)
        with self.assertRaises(ValueError):
            grade(self.task, new_db, self.receipt)
        self.receipt.write_text(json.dumps({**receipt, "layer": 5}))
        with self.assertRaises(ValueError):
            grade(self.task, self.db, self.receipt)

    def test_client_and_server_restart_preserve_budget(self):
        shared = Path(__file__).resolve().parent
        socket = self.db.parent / "brain-score.sock"
        env = dict(os.environ, BPB_BRAINSCORE_SOCKET=str(socket))

        def start():
            proc = subprocess.Popen([sys.executable, shared / "session.py", "serve", self.db, socket])
            self.addCleanup(stop, proc)
            for _ in range(100):
                if socket.is_socket():
                    return proc
                self.assertIsNone(proc.poll())
                time.sleep(0.02)
            self.fail("broker did not bind")

        def stop(proc):
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)

        def client(action, layer):
            return subprocess.run([sys.executable, shared / "probe.py", action, str(layer)],
                                  cwd=self.db.parent, env=env, capture_output=True, text=True)

        server = start()
        candidates = [0, 10, 21, 31]
        values = [json.loads(client("query", i).stdout)["development"] for i in candidates]
        stop(server)
        start()
        self.assertNotEqual(client("query", 12).returncode, 0)
        choice = candidates[values.index(max(values))]
        self.assertEqual(client("select", choice).returncode, 0)
        self.assertEqual(grade(self.task, self.db, self.receipt)["queries_used"], 4)

    def test_tables_and_baselines(self):
        self.assertEqual(baselines(self.data, 5)["equidistant_four"], self.data["holdout"][31])
        for field, wrong in (("development", [0] * 31), ("holdout", [float("nan")] * 32),
                             ("data_lock_sha256", "wrong")):
            self.table.write_text(json.dumps({**self.data, field: wrong}))
            self.bind_table()
            with self.assertRaises(ValueError):
                initialize(self.task, self.table, self.db.with_suffix(".wrong"))
        self.table.write_text(json.dumps(self.data))
        with self.assertRaisesRegex(ValueError, "digest"):
            initialize(self.task, self.table, self.db.with_suffix(".wrong"))


if __name__ == "__main__":
    unittest.main()
