"""Legacy Codex import tests. No real model credentials, sessions, runs or datasets."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts import alignment_resume_v2 as v2
from brain_alignment import broker, wire
from brain_alignment import test_runtime as fixture


class Checks(unittest.TestCase):
    def test_no_ambiguous_or_spent_attempts(self):
        events = [dict(event="request"), dict(event="error", kind="Interruption", interruption="HTTP 429")]
        app = [dict(method="turn/completed", params=dict(turn=dict(status="failed")))]
        session = dict(
            decision="INTERRUPTED",
            exit_kind="upstream",
            seal=None,
            seal_sha256=None,
            trace=dict(submissions=0),
            seconds=1.5,
        )
        self.assertEqual(v2.terminal(session, events, app), "HTTP 429")
        for changes in (
            dict(seconds=2700),
            dict(seal={}),
            dict(decision="STOPPED"),
            dict(exit_kind="deadline"),
        ):
            with self.assertRaises(ValueError):
                v2.terminal(dict(session, **changes), events, app)
        with self.assertRaises(ValueError):
            v2.terminal(session, events, [])
        events[-1]["interruption"] = "TimeoutError"
        with self.assertRaises(ValueError):
            v2.terminal(session, events, app)

    def test_lost_history_blocks_first_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "trajectory.jsonl").write_text(
                json.dumps(dict(type="response_item", payload=dict(type="function_call", call_id="call_abc")))
                + "\n"
            )
            segment = v2.Continuation(root, root, {}, 2700, dict(message="fixture"))
            segment.record = {}
            with self.assertRaisesRegex(ValueError, "restore every"):
                segment.confirm([dict(role="user", content="task"), dict(role="user", content="fixture")])


# This subprocess uses the archived client with a private synthetic ticket and a stub service.
OLD_CLIENT = """
import os, sys, json, socket, shutil
from pathlib import Path
from unittest.mock import patch
sys.path[:0]=[str(Path.cwd()/'tasks/alignment/_shared'),str(Path.cwd())]
from brain_alignment import runner,broker,release,wire,test_runtime as fixture
from brain_alignment.test_execution import temporary_settings,local
root,cli,uid,case=sys.argv[1:]
root=Path(root)
a=temporary_settings(root,'distilgpt2','codex')
a.uid=int(uid);a.agent_model='glm-5.3';a.retries=0;a.cli=Path(cli)
a.data=root/'dev';a.manifest=root/'dev.json'
a.dev_sha256,a.owner_sha256=fixture.fixture(root,a.model)
release.export(root/'bundle')
folder,t=local(a)
key=wire.key_bytes(a.key_file)
t.update(scope='registered',task_version='alignment-v2-20261228')
(folder/'registration.json').rename(root/'local-registration.json')
wire.send(folder/'registration.json','registration',t,key)
count=iter(range(5))
def provider(request):
 n=next(count)
 if n==0:return broker.fake(0,request,'')
 if case=='dns':raise socket.gaierror()
 broker.check_status(429)
with patch.object(broker,'credentials'),patch.object(broker,'upstream',provider),patch.object(broker.http.client.HTTPSConnection,'connect',side_effect=AssertionError('offline')):
 assert runner.start(a) in ('INTERRUPTED','INFRA')
print(a.run_id)
"""


@unittest.skipUnless(
    all(os.getenv(k) for k in ("BPB_OLD_ALIGNMENT", "BPB_TEST_INTERNAL", "CODEX_BIN", "ALIGNMENT_TEST_UIDS")),
    "needs old checkout, dedicated UIDs, pinned CLI and Internal policy",
)
class RoundTrip(unittest.TestCase):
    def test_both_original_stops(self):
        for kind in ("dns", "rate"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                self.exercise(Path(tmp).resolve(), kind)

    def exercise(self, root, kind):
        cli = Path(os.environ["CODEX_BIN"])
        uid = os.environ["ALIGNMENT_TEST_UIDS"].split(",")[0]
        out = subprocess.check_output(
            [sys.executable, "-IB", "-c", OLD_CLIENT, root, cli, uid, kind],
            cwd=os.environ["BPB_OLD_ALIGNMENT"],
            text=True,
        )
        rid = out.splitlines()[-1]
        a = SimpleNamespace(
            source=root,
            old_runtime=root / "runtime",
            exchange=root / "recovered",
            runtime=root / "work",
            review=root / "audit.json",
            team=root / "team",
            run_id=rid,
            root_id=rid,
            cli=cli,
            resume_skill=Path(os.environ["BPB_TEST_INTERNAL"]),
        )
        a.runtime.mkdir(mode=0o700)
        a.exchange.mkdir(mode=0o700)
        old = a.old_runtime / rid
        key = wire.key_bytes(root / "operator.key")
        prev = wire.load(old / "session.json")
        check = wire.fingerprint(prev)
        sha = prev["trace"]["sha256"]
        claim = a.team / "02_runs/alignment/brainscore-alignment-language-distilgpt2" / v2.ARM / rid
        claim.mkdir(parents=True)
        wire.put(
            claim / "result.json",
            dict(
                status="INFRA_ERR",
                receipt_sha256=check,
                raw_trace_sha256=sha,
                registration_sha256=prev["binding"]["registration_sha256"],
                task=claim.parents[1].name,
                run_id=rid,
                parent_episode_id=None,
                arm_id=v2.ARM,
            ),
        )
        wire.put(
            a.review,
            {
                rid: dict(
                    signed_receipt=check,
                    trajectory_sha256=sha,
                    current_workspace=v2.rs.fingerprint(old / "episode/lab/work"),
                )
            },
        )
        original = v2.original(a, key)
        a.authorize_resume = v2.prepare(a, key, original)

        def verify():
            data = subprocess.check_output(
                [
                    sys.executable,
                    "-IB",
                    a.resume_skill / "scripts/alignment_v2_verify.py",
                    "--source",
                    root,
                    "--exchange",
                    a.exchange,
                    "--key-file",
                    root / "operator.key",
                    "--run-id",
                    rid,
                    "--root-id",
                    rid,
                    "--adapter-sha256",
                    wire.file_hash(Path(v2.__file__)),
                ],
                stderr=subprocess.PIPE,
            )
            return json.loads(data)

        self.assertEqual(verify()["status"], "PREPARED")
        attempts = iter([1, 2])

        def stub(request, **options):
            n = next(attempts)
            if n == 1:
                self.assertIn("2718", json.dumps(request["messages"]))
                self.assertEqual(
                    [b["text"] for b in request["messages"][-1]["content"] if b.get("type") == "text"],
                    [v2.rs.policy(a.resume_skill)["message"]],
                )
                request = dict(request, messages=[dict(content=request["messages"])])
            msg = broker.fake(n, request, "")
            if n == 1:
                msg["content"][0]["input"]["source"] = fixture.SOURCE
            return msg

        with (
            patch.object(broker, "credentials"),
            patch.object(broker, "upstream", stub),
            patch.object(
                broker.http.client.HTTPSConnection, "connect", side_effect=AssertionError("offline")
            ),
        ):
            result = v2.resume(a, key, original)
            self.assertEqual(result, "SEALED")
            with self.assertRaises(ValueError):
                v2.resume(a, key, original)
        session = wire.load(a.runtime / rid / "session.json")
        self.assertEqual(session["previous_session"], check)
        self.assertEqual(session["segment_id"], "0002")
        self.assertEqual(session["trace"]["submissions"], 1)
        self.assertGreater(session["seconds"], prev["seconds"])
        self.assertEqual(wire.fingerprint(wire.load(old / "session.json")), check)
        self.assertEqual(wire.file_hash(old / "trajectory.jsonl"), sha)
        self.assertEqual(verify()["status"], "PENDING_EVAL")
        grader = """
import sys,os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
sys.path[:0]=[str(Path.cwd()/'tasks/alignment/_shared'),str(Path.cwd())]
from brain_alignment import grading,official
root=Path(sys.argv[1]); rid=sys.argv[2]; d=root/"work"/rid
a=SimpleNamespace(run=d/"episode",out=d/"grade.json",key_file=root/"operator.key",
  exchange=root/"recovered",run_id=rid,uid=int(sys.argv[3]),data=root/"owner",
  manifest=root/"owner.json",assemblies=root,sha256=sys.argv[4],authorize_seal=sys.argv[5])
with patch.object(official,"measure",return_value=(0.1,0.05)):
 assert grading.evaluate(a)=="PASS"
"""
        subprocess.run(
            [
                sys.executable,
                "-IB",
                "-c",
                grader,
                root,
                rid,
                os.environ["ALIGNMENT_TEST_UIDS"].split(",")[1],
                original[0]["owner_manifest"],
                session["seal_sha256"],
            ],
            cwd=os.environ["BPB_OLD_ALIGNMENT"],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        self.assertEqual(verify()["status"], "PASS")
        (a.exchange / rid / rid / "segments/0001/end.json").write_bytes(b"{}")
        with self.assertRaises(subprocess.CalledProcessError):
            verify()
