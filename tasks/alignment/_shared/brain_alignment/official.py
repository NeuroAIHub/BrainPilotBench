"""Adapters for the two pinned Brain-Score checkouts in panel-v1.json."""

import hashlib
import importlib
import os
from functools import lru_cache
from importlib.metadata import version
from pathlib import Path
from unittest.mock import patch

import numpy as np

from .contract import digest, normalized, require

SOURCES = {
    "language": {
        "benchmarks/blank2014/benchmark.py": "8eb35d8282d6531d76c20b8bd88efaa229ac67cacdbc6db16ea9e29335baeb7b",
        "benchmarks/fedorenko2016/benchmark.py": "b07032b37afaecfc53c340eae5e435bbc7012f56e242d28921232672c105100b",
        "benchmarks/pereira2018/benchmark.py": "3d37fbd0ef61b6c373f7d038a33784afec77ce248956be29c0a7a4dcd9e765a8",
        "metrics/linear_predictivity/metric.py": "5a9814e3737b58ac05c52a0d567db87c8e561f36579c66c717d956f5e7fdadf4",
        "utils/transformations.py": "a66d69149f566ef3cd6908c98f5d90bea47bcfc934ecc85dcfdcefccc85536c0",
    },
    "vision": {
        "metrics/regression_correlation/metric.py": "4965f847459e637314ea150520df200636ec1e55da34820184897508dcd38b6a",
        "benchmarks/li2026/benchmark.py": "bb7b7570c984636a5ee88eea6a393024ed41164e248fa7a5077ca350017cb950",
        "benchmark_helpers/neural_common.py": "2bd6614abd3e4f1e83c6f6d57d7ffd7bc6d01f66e7ddd438b15f1fee816a1062",
    },
}


@lru_cache(None)
def verify_runtime(kind):
    versions = {
        "numpy": "1.26.4",
        "scipy": "1.13.1",
        "brainscore-core": "2.5.2",
        "scikit-learn": "1.6.1" if kind == "language" else "1.5.2",
    }
    for package, expected in versions.items():
        require(version(package) == expected, f"{package} {expected} required for {kind}")
    os.environ.update(
        RESULTCACHING_DISABLE="1",
        HF_HUB_OFFLINE="1",
        BS_INSTALL_DEPENDENCIES="no",
        CUDA_VISIBLE_DEVICES="",
    )
    if kind == "language":
        import torch

        require(
            torch.__version__.split("+")[0] == "2.6.0" and not torch.cuda.is_available(),
            "use the CPU language readout",
        )
        torch.set_num_threads(1)
    module = importlib.import_module("brainscore_" + kind)
    folder = Path(module.__file__).resolve().parent
    for name, h in SOURCES[kind].items():
        require(digest(folder / name) == h, "wrong Brain-Score sources for " + kind)
        importlib.import_module("brainscore_" + kind + "." + name[:-3].replace("/", "."))


def assembly(root, name, expected):
    path = root / name
    require(path.is_file() and not path.is_symlink(), "missing official assembly")
    with path.open("rb") as f:
        require(
            hashlib.file_digest(f, "sha1").hexdigest() == expected, "wrong upstream assembly version"
        )
    return str(path)


def reorder(x, ids, target):
    positions = {str(v): i for i, v in enumerate(ids)}
    require(
        len(positions) == len(target) == len(x) and set(positions) == set(map(str, target)),
        "stimulus mismatch",
    )
    return x[[positions[str(v)] for v in target]]


def language_benchmark(root, study, record):
    from brainscore_core.metrics import Score
    from brainscore_core.supported_data_standards.brainio.assemblies import (
        AssemblyLoader,
        NeuroidAssembly,
    )
    from brainscore_language.benchmarks.blank2014.ceiling import ExtrapolationCeiling
    from brainscore_language.metrics.linear_predictivity.metric import ridge_pearsonr

    family = study.split(".")[0].lower()
    module = importlib.import_module(f"brainscore_language.benchmarks.{family}.benchmark")
    name, checksum, group = {
        "pereira2018": (
            "Pereira2018_language",
            "f8434b4022f5b2c862f0ff2854d5b3f5f2a7fb96",
            "passage_label",
        ),
        "blank2014": ("Blank2014_fROI", "af1e868821b897cb1684e4c8dcd33977121ef552", "story"),
        "fedorenko2016": (
            "Fedorenko2016_language",
            "2966b6d78e972a72068aa6907377483f427e8d9a",
            "sentence_id",
        ),
    }[family]
    data = AssemblyLoader(NeuroidAssembly, assembly(root, "assy_" + name + ".nc", checksum)).load()
    data.attrs["identifier"] = name.replace("_", ".")

    def ceiling(identifier, sha1, version_id, assembly_prefix, cls):
        path = assembly(root, assembly_prefix + identifier.replace(".", "_") + ".nc", sha1)
        value = AssemblyLoader(cls, path).load()
        value.attrs["identifier"] = identifier
        return value

    def metric(key, **kw):
        require(key == "ridge_pearsonr", "unexpected readout")
        return ridge_pearsonr(**kw)

    factory = getattr(module, study.replace(".", "_") + "_ridge")
    with (
        patch.object(module, "load_dataset", return_value=data),
        patch.object(module, "load_metric", metric),
    ):
        if family == "pereira2018":
            with patch.object(module, "load_from_s3", ceiling):
                bench = factory()
        else:
            with patch.object(ExtrapolationCeiling, "__call__", return_value=Score(record["ceiling"])):
                bench = factory()
    labels = bench.data[group].values
    return bench, [np.flatnonzero(labels == value) for value in sorted(set(labels))]


class Candidate:
    def __init__(self, x, bench, groups):
        self.x, self.bench, self.groups = x, bench, iter(groups)
        self.n = 0

    def start_neural_recording(self, **kwargs):
        pass

    def digest_text(self, text):
        from brainscore_core.supported_data_standards.brainio.assemblies import (
            NeuroidAssembly,
        )

        ix = next(self.groups)
        self.n += len(ix)
        require(np.array_equal(self.bench.data["stimulus"].values[ix], text), "wrong text order")
        u = np.arange(self.x.shape[1])
        a = NeuroidAssembly(
            self.x[ix],
            dims=("presentation", "neuroid"),
            coords={
                "stimulus": ("presentation", text),
                "part_number": ("presentation", np.arange(len(ix))),
                "layer": ("neuroid", ["representation"] * len(u)),
                "neuron_number_in_layer": ("neuroid", u),
                "neuroid_id": ("neuroid", [f"rep--{i}" for i in u]),
            },
        )
        return {"neural": a}


def vision_benchmark(root, region):
    import h5py
    from brainscore_core.supported_data_standards.brainio.assemblies import (
        NeuronRecordingAssembly,
    )
    from brainscore_vision.benchmarks.li2026 import benchmark as li

    with h5py.File(
        assembly(root, "assy_Li2026_Assembly.nc", "bb59217628132183a57ef10bb9017d857816ed53")
    ) as h:
        ids = h["stimulus_id"].asstr()[:]
        coords = {
            "stimulus_id": ("presentation", ids),
            "nsd_id": ("presentation", h["nsd_id"][:]),
            "time_bin_start": ("time_bin", h["time_bin_start"][:]),
            "time_bin_end": ("time_bin", h["time_bin_end"][:]),
        }
        for k in ("neuroid_id", "region", "animal", "reliability_window", "reliability"):
            arr = h[k].asstr()[:] if h[k].dtype.kind == "O" else h[k][:]
            coords[k] = ("neuroid", arr)
        a = NeuronRecordingAssembly(
            h["data"][:], coords=coords, dims=["presentation", "neuroid", "time_bin"]
        )
    a.attrs["stimulus_set"] = None
    with patch.object(li, "load_dataset", return_value=a):
        bench = getattr(li, "Li2026" + region + "RidgeCV")()
    require(
        bench._assembly.shape == (1000, dict(IT=21059, V2=2523, V4=3414)[region]),
        "wrong Li2026 assembly",
    )
    return bench, ids


def measure(root, study, key, x, ids, record):
    verify_runtime("vision" if study == "Li2026" else "language")
    if study == "Li2026":
        bench, target = vision_benchmark(root, key)
        from brainscore_core.supported_data_standards.brainio.assemblies import (
            NeuroidAssembly,
        )
        from brainscore_vision.benchmark_helpers.neural_common import explained_variance

        a = NeuroidAssembly(
            reorder(x, ids, target),
            dims=["presentation", "neuroid"],
            coords={
                "stimulus_id": ("presentation", target),
                "nsd_id": ("presentation", bench._assembly["nsd_id"].values),
                "neuroid_id": ("neuroid", np.arange(x.shape[1])),
                "feature": ("neuroid", np.arange(x.shape[1])),
            },
        )
        raw = bench._similarity_metric(a, bench._assembly)
        score = explained_variance(raw, bench.ceiling)
    else:
        bench, groups = language_benchmark(root, study, record)
        candidate = Candidate(reorder(x, ids, bench.data["stimulus_id"].values), bench, groups)
        score = bench(candidate)
        raw = score.attrs["raw"]
        require(candidate.n == len(x), "incomplete readout")
    require(
        int(bench.version) == record["version"] and abs(float(bench.ceiling) - record["ceiling"]) < 1e-6,
        "readout version mismatch",
    )
    expected = normalized(
        "vision" if study == "Li2026" else "language", float(raw), float(bench.ceiling)
    )
    require(abs(float(score) - expected) < 1e-6, "readout normalization mismatch")
    return float(raw), float(score)
