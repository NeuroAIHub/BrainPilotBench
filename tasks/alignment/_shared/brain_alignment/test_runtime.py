"""No downloads or model calls. Privileged cases require two reserved test UIDs."""

import os
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from . import official, resources, sandbox
from .contract import (
    LANGUAGE,
    MODELS,
    PANEL,
    REGIONS,
    ROWS,
    STUDIES,
    VISION,
    features,
    modality,
    prompt,
    read,
    write,
)
from .evaluation import grade, reproduction
from .feedback import aggregate
from .session import Lab, arguments

SOURCE = """import numpy as np
def reproduce(rows):
    m=rows[0]['model']
    s={r['benchmark']:min(1,max(0,r['raw']**r['power']/r['ceiling']**r['ceiling_power'])) for r in rows}
    return {m:s},{m:sum(s[r['benchmark']]/r['denominator'] for r in rows)}
def represent(layers,meta):
    ref=meta['registered']
    if isinstance(ref,int): return layers[ref]
    return {k:layers[i] for k,i in ref.items()}
"""


def records(model):
    return [
        dict(
            model=model,
            benchmark=b["id"],
            version=b["version"],
            raw=0.25,
            ceiling=0.5,
            power=2 if b["id"].startswith(("Li2026.", "tong.")) else 1,
            ceiling_power=2 if b["id"].startswith("tong.") else 1,
            denominator=int(1 / Fraction(b["weight"])),
        )
        for b in PANEL["modalities"][modality(model)]["benchmarks"]
    ]


def fixture(root, m):
    dev = root / "dev"
    dev.mkdir()
    owner = root / "owner"
    owner.mkdir()
    write(owner / "records.json", records(m))
    if m in LANGUAGE:
        n, w, ref = LANGUAGE[m]
        meta = dict(model=m, names=list(map(str, range(n))), registered=ref)
        write(dev / "model.json", meta)
        for name, shape in [("states", (243, n, w)), ("y", (243, 2))]:
            np.save(dev / name, np.zeros(shape, "f4"))
        np.save(dev / "groups", np.arange(243) % 24)
        studies = STUDIES
        shape = (n, w)
    else:
        i, n, *refs = VISION[m]
        meta = dict(model=m, names=list(map(str, range(n))), registered=dict(zip(REGIONS, refs)))
        write(dev / f"model{i}.json", meta)
        for j in range(n):
            for tag, count in [("dev", 12), ("primary", 12), ("transfer", 27)]:
                np.save(dev / f"{tag}-{i}-{j}", np.zeros((count, 2), "f4"))
        np.save(dev / "bracci-IT", np.zeros((27, 27, 12)))
        for r in REGIONS:
            np.save(dev / ("coggan-" + r), np.zeros((24, 24, 9)))
        meta["shapes"] = [[2]] * n
        studies = ["Li2026"]
        shape = (n * 2,)
    write(owner / "model.json", meta)
    for study in studies:
        count = ROWS[study]
        np.save(owner / (study + ".npy"), np.zeros((count, *shape), "<f4"))
        write(owner / (study + ".ids.json"), list(range(count)))
    return resources.freeze(dev, m, "development", root / "dev.json"), resources.freeze(
        owner, m, "owner", root / "owner.json"
    )


class Contract(unittest.TestCase):
    def test_panel(self):
        self.assertEqual(len(set(MODELS)), 12)
        for m in MODELS:
            self.assertTrue(prompt(m).startswith("# Brain-Score Alignment for " + m + "\n"))
            self.assertIn("no cumulative token budget", prompt(m))
            self.assertIn("no limit on the number of calls to run_python", prompt(m))
            resources.records(m, records(m))

    def test_tools(self):
        self.assertEqual(arguments('{"code":"pass"}'), {"code": "pass"})
        for value in [None, "null", "[1]", "{", True]:
            self.assertEqual(arguments(value), {})
        for line in [
            "targets[0] = 0.43",
            "array([0.1,0.3])",
            "sample 1 0.43",
            "score https://invalid.test",
        ]:
            self.assertNotIn(line, aggregate(line, 0))
        self.assertEqual(aggregate("score 0.12", 0), "score 0.12")

    def test_shapes(self):
        for n in [1, 16384]:
            features(np.zeros((2, n)), "mistral-7b", 2)
        for n in [0, 16385, 20480]:
            with self.assertRaises(ValueError):
                features(np.zeros((2, n)), "mistral-7b", 2)
        for x in [np.array([[np.nan]]), np.array([["a"]]), np.zeros(1)]:
            with self.assertRaises(ValueError):
                features(x, "gpt2", 1)
        with self.assertRaises(ValueError):
            features({"V2": np.zeros((1, 1))}, "alexnet", 1)
        with self.assertRaises(ValueError):
            features(np.ones((1, 1)), "gpt2", 1, {"X": 2})

    def test_reorder(self):
        self.assertEqual(official.reorder(np.array([2, 1]), ["b", "a"], ["a", "b"]).tolist(), [1, 2])
        with self.assertRaises(ValueError):
            official.reorder(np.zeros(2), ["a", "a"], ["a", "b"])

    def test_perturb(self):
        rows = records("gpt2")
        ans = [{"gpt2": {r["benchmark"]: 0.5 for r in rows}}, {"gpt2": 0.5}]
        checks = reproduction("gpt2", rows, [ans, ans])
        self.assertEqual([c["correct"] for c in checks], [5, 0])
        self.assertEqual([c["total_correct"] for c in checks], [True, False])

    def test_owner_pack(self):
        from .prepare import pack

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            fixture(d, "alexnet")
            src = d / "source"
            src.mkdir()
            write(src / "model.json", read(d / "dev/model0.json"))
            write(src / "records.json", records("alexnet"))
            write(src / "Li2026.ids.json", list(range(1000)))
            for i in range(22):
                np.save(src / f"Li2026.{i}.npy", (np.arange(1000, dtype="f4") + i)[:, None])
            pack(src, "alexnet", d / "packed")
            ids = np.array(read(d / "packed/Li2026.ids.json"))
            np.testing.assert_array_equal(np.load(d / "packed/Li2026.npy")[:, 12], ids + 12)

    def test_guest_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            f = d / "module"
            f.write_text("abc")
            (d / "link").symlink_to(f)
            with self.assertRaises(sandbox.InvalidProgram):
                sandbox.regular(d / "link")
            with self.assertRaises(sandbox.InvalidProgram):
                sandbox.regular(f, 2)
            os.link(f, d / "second")
            with self.assertRaises(sandbox.InvalidProgram):
                sandbox.regular(f)

    def test_resnet_validation_maps_each_layer_once(self):
        from . import worker

        model = "resnet50_imagenet_full"
        _, count, *indices = VISION[model]
        meta = dict(model=model, names=list(map(str, range(count))), registered=dict(zip(REGIONS, indices)))
        seen = []

        def represent(layers, info):
            seen.append(len(layers[0]))
            self.assertEqual(len(layers), count)
            self.assertTrue(all(not layer.flags.writeable for layer in layers))
            for index, layer in enumerate(layers):
                np.testing.assert_array_equal(layer[:, 0], index + np.arange(len(layer)))
            return {k: layers[i] for k, i in info["registered"].items()}

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            write(folder / "model.json", meta)
            for i in range(count):
                np.save(folder / f"layer-{i}.npy", (i + np.arange(12, dtype="f4"))[:, None])
            with (
                patch.object(worker, "DATA", folder),
                patch.object(worker, "save") as save,
                patch.object(np, "load", wraps=np.load) as load,
            ):
                worker.validate(model, SimpleNamespace(represent=represent, reproduce=reproduction))
            self.assertEqual(seen, [8, 3, 1])
            self.assertEqual(load.call_count, count)
            save.assert_called_once_with("check.json", {"dims": dict.fromkeys(REGIONS, 1), "batches": seen})

    def test_relocate(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            h, _ = fixture(folder, "alexnet")
            dev = folder / "elsewhere"
            (folder / "dev").rename(dev)
            resources.verify(dev, "alexnet", "development", folder / "dev.json", h)
            with (dev / "bracci-IT.npy").open("ab") as f:
                f.write(b"x")
            with self.assertRaisesRegex(ValueError, "digest"):
                resources.verify(dev, "alexnet", "development", folder / "dev.json", h)


@unittest.skipUnless(
    os.environ.get("ALIGNMENT_TEST_UIDS"), "set two dedicated test UIDs on an isolated Linux host"
)
class Integration(unittest.TestCase):
    def test_resnet_submission_under_worker_fd_limit(self):
        uid, _ = map(int, os.environ["ALIGNMENT_TEST_UIDS"].split(","))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            model = "resnet50_imagenet_full"
            dev, _ = fixture(root, model)
            lab = Lab.create(root / "episode", model, uid, root / "dev", root / "dev.json", dev)
            rc, message = lab.execute("submit", dict(source=SOURCE, report="synthetic"))
            self.assertEqual(rc, 0, message)
            self.assertEqual(read(lab.root / "seal.json")["dims"], dict.fromkeys(REGIONS, 2))

    def test_hidden_contract_and_lab_budget(self):
        u, v = map(int, os.environ["ALIGNMENT_TEST_UIDS"].split(","))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dev, owner = fixture(root, "distilgpt2")
            lab = Lab.create(root / "episode", "distilgpt2", u, root / "dev", root / "dev.json", dev)
            clock = read(lab.root / "clock.json")
            write(lab.root / "clock.json", dict(clock, calls=40), replace=True)
            rc, text = lab.execute("run_python", {"code": "print('score 1')"})
            self.assertEqual(rc, 0)
            self.assertIn("calls used 41.", text)
            self.assertNotIn("Prioritize", text)
            self.assertEqual(read(lab.root / "clock.json")["calls"], 41)
            changed = SOURCE.replace("return layers[ref]", "return layers[ref] + len(layers[ref])")
            self.assertEqual(lab.execute("submit", dict(source=changed, report="test"))[0], 0)
            with self.assertRaises(sandbox.InvalidProgram):
                grade(
                    lab.root, v, root / "owner", root / "owner.json", owner, root, root / "result.json"
                )
            self.assertFalse((root / "result.json").exists())

    def test_both_modalities(self):
        u, v = map(int, os.environ["ALIGNMENT_TEST_UIDS"].split(","))
        for m in ["distilgpt2", "alexnet"]:
            with self.subTest(model=m), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                dev, owner = fixture(root, m)
                lab = Lab.create(root / "episode", m, u, root / "dev", root / "dev.json", dev)
                self.assertTrue(lab.execute("submit", None)[0])
                self.assertTrue(lab.execute("submit", dict(source=SOURCE, report=" "))[0])
                if m in LANGUAGE:
                    bad = SOURCE.replace("return layers[ref]", "return np.tile(layers[ref],(1,27))")
                    self.assertIn("20736", lab.execute("submit", dict(source=bad, report="wide"))[1])
                    self.assertFalse((lab.root / "seal.json").exists())
                code = (
                    "import os; assert not os.path.exists('/data/records.json');print('shape',load_dev("
                    + ("" if m in LANGUAGE else "0")
                    + ")[0][0].shape);open('solution.py','w').write("
                    + repr(SOURCE)
                    + ")"
                )
                rc, msg = lab.execute("run_python", dict(code=code))
                self.assertEqual(rc, 0, msg)
                rc, msg = lab.execute("submit", dict(source="", report="synthetic"))
                self.assertEqual(rc, 0, msg)
                self.assertTrue(lab.execute("submit", dict(source="", report="again"))[0])
                lab.probe("after")
                with patch.object(official, "measure", return_value=(0.1, 0.05)) as measure:
                    result = grade(
                        lab.root,
                        v,
                        root / "owner",
                        root / "owner.json",
                        owner,
                        root,
                        root / "result.json",
                    )
                    self.assertEqual(measure.call_count, 3)
                    self.assertLess(result["mean_signed_gain"], 0)
                    self.assertTrue(all(c["total_correct"] for c in result["reproduction"]))
                (lab.root / "submission/report.md").write_text("changed")
                with self.assertRaisesRegex(ValueError, "changed"):
                    grade(
                        lab.root,
                        v,
                        root / "owner",
                        root / "owner.json",
                        owner,
                        root,
                        root / "other.json",
                    )
