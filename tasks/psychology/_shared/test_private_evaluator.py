"""Synthetic private scoring checks. Never require access to Psych-101 Test."""
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from evaluator.score import LinuxWorker
import score_isolated
from test_byte_protocol import fixture


class PrivateScoring(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.bundle, self.data, contract = fixture(Path(temp.name), "uniform")
        self.spec = json.loads(contract.read_text())
        self.spec["splits"]["test"] = self.spec["splits"].pop("valid")
        (self.data / "valid.jsonl").rename(self.data / "test.jsonl")

    def test_coverage_checked_before_worker(self):
        self.spec["splits"]["test"]["responses"] += 1
        with patch.object(score_isolated, "Worker") as worker, self.assertRaisesRegex(ValueError, "count changed"):
            score_isolated.score_split(self.bundle, self.data, self.spec, "", split="test")
        worker.assert_not_called()

    def test_changed_staged_weights_rejected_before_worker(self):
        with patch.object(score_isolated, "Worker") as worker, self.assertRaisesRegex(ValueError, "frozen submission"):
            artifacts = self.bundle / "artifacts"
            digests = {path.relative_to(artifacts).as_posix(): "0" * 64
                       for path in artifacts.glob("submission/seed-*/*")}
            score_isolated.score_split(self.bundle, self.data, self.spec, "", split="test",
                                       frozen_files=digests)
        worker.assert_not_called()

    def test_worker_cannot_inject_score_or_return_incomplete_distribution(self):
        class InvalidWorker:
            def __init__(self, *_args):
                pass

            def request(self, request, _deadline):
                if request["op"] == "new_participant":
                    return {"ready": True}
                return {"step": request["step"], "response_id": request["response_id"],
                        "mean_response_nll": 0, "probabilities": [0.5, 0.5]}

            def close(self):
                pass

        with self.assertRaisesRegex(ValueError, "257 probabilities"):
            score_isolated.score_split(self.bundle, self.data, self.spec, "", split="test",
                                       worker_factory=InvalidWorker)

    def test_docker_has_no_data_or_credentials_mount(self):
        with patch.object(score_isolated.Worker, "start") as start:
            score_isolated.Worker(Path("/staged/models"), 0, "sha256:" + "a" * 64)
        command = start.call_args.args[0]
        mounts = [command[i+1] for i, arg in enumerate(command) if arg == "--mount"]
        self.assertEqual(len(mounts), 2)
        self.assertTrue(all(m.endswith(",readonly") for m in mounts))
        self.assertIn("source=/staged/models,target=/artifact", mounts[0])
        self.assertIn("inference_worker.py,target=/worker.py", mounts[1])
        self.assertEqual(command[command.index("--network")+1], "none")
        self.assertEqual(command[command.index("--log-driver")+1], "none")
        self.assertIn("--read-only", command)

    @unittest.skipUnless(sys.platform == "linux" and os.geteuid() == 0 and os.uname().machine == "x86_64",
                         "requires privileged Linux x86-64 launcher with libseccomp")
    def test_isolation_and_exact_prefixes_with_real_worker(self):
        # The submitted module must already be confined at import time.
        code = r"""
import os, socket
assert os.getuid() == 65532 and os.getgroups() == []
assert os.environ.get('PSYCH_OWNER_SECRET') is None
assert set(os.listdir('/')) == {'artifact', 'stdlib'}
assert not os.path.exists('/proc') and not os.path.exists(OWNER_FILE)
for attempt in (socket.socket, lambda: open('/artifact/write', 'w'), lambda: os.mkdir('/created')):
    try:
        attempt()
    except PermissionError:
        pass
    else:
        raise ValueError('isolation failed')
class Model:
    def __init__(self, config, weights):
        self.calls = iter([('Intro. A <<', [65]), ('Intro. A <<A>>. B <<', [50, 48]),
                           ('Intro. A <<A>>. B <<20>>. C <<', [195, 169])])
        self.prefix = None
    def predict_next(self, prefix, response_prefix_bytes):
        if not response_prefix_bytes:
            self.prefix, self.expected = next(self.calls)
        assert self.prefix == prefix
        assert list(response_prefix_bytes) == self.expected[:len(response_prefix_bytes)]
        return [1/257] * 257
""".replace("OWNER_FILE", repr(str(self.data / "test.jsonl")))
        for path in self.bundle.glob("artifacts/submission/seed-*/model.py"):
            path.write_text(code)
        with patch.dict(os.environ, BPB_SUBMISSION_ISOLATION="linux-seccomp", PSYCH_OWNER_SECRET="synthetic"):
            metrics, detail = score_isolated.score_split(self.bundle, self.data, self.spec, "", split="test",
                                                         worker_factory=LinuxWorker)
        self.assertEqual(detail["scope"], "private_test")
        self.assertEqual(metrics["responses"], 3)
        self.assertAlmostEqual(metrics["mean_response_nll"], 8 * math.log(257) / 3)


if __name__ == "__main__":
    unittest.main()
