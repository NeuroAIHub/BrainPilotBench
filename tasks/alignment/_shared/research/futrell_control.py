"""Repeat the prespecified DistilGPT2 historical Futrell control on another panel GPT."""
import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

from replay_panel import ROOT, digest, write

SOURCES = {"futrell_20230502": "9bbe987e596097e2318232dc47a8a59e6849e93e8d0270a75cf9f1c3dbeda640",
           "huggingface_20230502": "e47ae0d21be7a8ee21688143424a8a172b0cd9de1860a89b88cdefb37bff8ee8",
           "preprocessing_20230502": "0f262132d67975e8ccf24ab8a7be9ec067d22a9352b1c4f1c53fcaf85a8ba80e"}


def run(owner, name, archived):
    panel = json.loads((ROOT / "panel-v1.json").read_text())
    revision = panel["distilgpt2_futrell_release_revision"]
    current = panel["upstream"]["language"]
    sys.path[:0] = [str(owner / "fp32"), str(owner / ".cache/upstream" / ("language-" + current))]
    os.environ.update(BS_INSTALL_DEPENDENCIES="no", RESULTCACHING_DISABLE="1", HF_HUB_OFFLINE="1")
    import numpy as np
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer
    from brainscore_core.supported_data_standards.brainio import assemblies
    from common import precision
    from expanded_score import build_benchmark
    from expanded_language import assembly_groups
    sys.modules["brainio.assemblies"] = assemblies
    modules = {}
    for key, checksum in SOURCES.items():
        path = archived / (key + ".py")
        if digest(path) != checksum:
            raise ValueError(f"historical plugin digest changed: {key}")
        spec = importlib.util.spec_from_file_location(key, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        modules[key] = module
    wrapper = modules["huggingface_20230502"]
    wrapper.prepare_context = modules["preprocessing_20230502"].prepare_context
    benchmark = modules["futrell_20230502"]
    key = "Futrell2018-pearsonr"
    data = build_benchmark(key).data
    source, _ = assembly_groups(key)
    with patch.object(benchmark, "load_dataset", return_value=data):
        bench = benchmark.Futrell2018Pearsonr()
    weights = owner / ".cache/panel-v1-weights" / name
    lock = json.loads((ROOT / "model-lock-v1.json").read_text())["models"][name]
    sha = digest(weights / "model.safetensors")
    if sha != lock["files_sha256"]["model.safetensors"]:
        raise ValueError("unexpected model weights")
    precision()
    model = AutoModelForCausalLM.from_pretrained(weights, local_files_only=True).eval()
    tok = AutoTokenizer.from_pretrained(weights, truncation_side="left", local_files_only=True)
    subject = wrapper.HuggingfaceSubject(name, {}, model=model, tokenizer=tok)
    folder = owner / "artifacts/panel-replay-v1" / name / key / "historical"
    folder.mkdir(parents=True, exist_ok=True)
    native = subject.digest_text
    path = folder / "predictions.npz"
    def observe(words):
        result = native(words)
        tmp = path.with_suffix(".partial.npz")
        np.savez(tmp, words=np.asarray(words, dtype=str), values=result["behavior"].values)
        os.replace(tmp, path)
        return result
    subject.digest_text = observe
    with torch.inference_mode():
        result = bench(subject)
    record = dict(model=name, benchmark=key, version=int(bench.version), submission_id=lock["submission_id"],
                  replay_revision=revision, source_files=SOURCES, source_sha256=digest(source), checkpoint={"sha256":sha},
                  score=float(result), raw=float(result.attrs["raw"]), ceiling=float(bench.ceiling),
                  words=data.sizes["presentation"], predictions_sha256=digest(path))
    write(folder / "control.json", record)
    print(name, record["score"])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("owner", type=Path)
    p.add_argument("model", choices=["gpt2", "gpt2-medium", "gpt-neo-125m"])
    p.add_argument("archive", type=Path, help="directory containing the three checksum-pinned historical upstream files")
    a = p.parse_args()
    run(a.owner, a.model, a.archive)
