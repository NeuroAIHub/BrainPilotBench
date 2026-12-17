"""Synthetic local-only data preparation tests. No network, Test download or root needed."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import prepare_fit_view as view
import stage_local_splits as local


class LocalSplits(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.workspaces = base / "public"
        self.target = base / "private"
        self.target.mkdir(mode=0o700)
        self.source = base / "input.jsonl"
        self.task = {"experiment_id": "demo/exp.csv", "task_id": "psych101-demo", "splits": {}}
        self.folder = self.target / self.task["task_id"]
        self.public = self.workspaces / self.task["task_id"] / "public_data"
        self.public.mkdir(parents=True)
        for split, ids in (("train", "abcde"), ("valid", "f")):
            payload = b"".join(self.row(pid) for pid in ids)
            (self.public / f"{split}.jsonl").write_bytes(payload)
            self.task["splits"][split] = {"sha256": hashlib.sha256(payload).hexdigest(), "rows": len(ids)}
        self.source.write_bytes(self.row("g", "a") + self.row("h"))
        self.index = {"tasks": [self.task, {"experiment_id": local.MISSING, "task_id": "missing"}]}
        for mock in (patch.object(local, "load_index", return_value=self.index),
                     patch.object(local, "task_ids", return_value=[self.task["task_id"]])):
            mock.start()
            self.addCleanup(mock.stop)

    def row(self, pid, text=None):
        return (json.dumps({"participant": pid, "text": f"Choice <<{text or pid}>>.",
                            "experiment": self.task["experiment_id"]}) + "\n").encode()

    def build(self, verify=False):
        return local.assemble(self.source, self.workspaces, self.target, verify)

    def test_overlap_is_reported_without_resplitting(self):
        summary = self.build()
        self.assertEqual(summary, self.build(verify=True))
        self.assertEqual(summary["review_text_overlap"], ["psych101-demo"])
        self.assertEqual((self.folder / "test.jsonl").read_bytes(), self.source.read_bytes())
        report = json.loads((self.target / "manifest.json").read_text())["tasks"]["psych101-demo"]
        self.assertEqual(report["test_rows_matching"]["public"], 1)
        self.assertEqual([report["splits"][k]["rows"] for k in ("fit", "holdout", "valid", "test")],
                         [4, 1, 1, 2])
        root = self.public.parent.parent
        (self.public.parent / "contract.json").write_text(json.dumps(self.task))
        with patch.object(view, "ROOT", root):
            exported = b"".join(view.fit_rows(self.workspaces, self.task["task_id"]))
        self.assertEqual(exported, (self.folder / "fit.jsonl").read_bytes())
        self.assertNotIn(self.row("f"), exported)
        self.assertNotIn(self.row("g", "a"), exported)

    def test_id_overlap_blocks_preparation(self):
        self.source.write_bytes(self.row("f"))
        with self.assertRaisesRegex(ValueError, "repeated participant"):
            self.build()

    def test_corrupt_test_or_extra_record_blocks_verification(self):
        self.build()
        path = self.folder / "test.jsonl"
        path.write_bytes(self.source.read_bytes() + self.row("i"))
        with self.assertRaisesRegex(ValueError, "additional Test"):
            self.build(verify=True)

    def test_changed_public_input_is_rejected(self):
        (self.public / "valid.jsonl").write_bytes(self.row("j"))
        with self.assertRaisesRegex(ValueError, "Changed public"):
            self.build()

    def test_widened_permissions_are_rejected(self):
        self.build()
        (self.folder / "valid.jsonl").chmod(0o644)
        with self.assertRaisesRegex(ValueError, "owner-only"):
            self.build(verify=True)

    def test_unrecognized_experiment_cannot_create_paths(self):
        self.source.write_bytes(self.row("h").replace(b"demo/exp.csv", b"../unexpected"))
        with self.assertRaisesRegex(ValueError, "Unrecognized experiment"):
            self.build()


if __name__ == "__main__":
    unittest.main()
