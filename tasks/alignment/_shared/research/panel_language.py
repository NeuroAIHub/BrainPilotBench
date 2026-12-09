"""Run the registered GPT readout and retain block responses for every neural presentation."""
from contextlib import ExitStack
import os
from unittest.mock import patch

import numpy as np
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

from replay_panel import digest


def evaluate(owner, name, benchmark, weights, folder):
    from brainscore_core.metrics import Score
    from brainscore_language.benchmarks.blank2014.ceiling import ExtrapolationCeiling
    from brainscore_language.model_helpers.huggingface import HuggingfaceSubject
    from expanded_score import build_benchmark
    from score_language import pereira, dataset, ceiling_file, ridge_pearsonr
    from expanded_language import assembly_groups

    fixed = {"gpt2":11, "gpt2-medium":22, "gpt-neo-125m":11}[name]
    layer = f"transformer.h.{fixed}"
    model = AutoModelForCausalLM.from_pretrained(weights, local_files_only=True, use_safetensors=True).eval()
    tok = AutoTokenizer.from_pretrained(weights, local_files_only=True, truncation_side="left")
    all_layers = [f"transformer.h.{i}" for i in range(model.config.num_hidden_layers)]
    subject = HuggingfaceSubject(name, {"language_system":layer}, model=model, tokenizer=tok)
    native = subject.digest_text
    observations = []
    def record(text):
        is_neural = not benchmark.startswith("Futrell")
        buffers = [[] for _ in all_layers]
        with ExitStack() as hooks:
            if is_neural:
                for i, item in enumerate(all_layers):
                    def capture(module, inputs, output, index=i):
                        hidden = output[0] if isinstance(output, (list, tuple)) else output
                        buffers[index].append(hidden[0, -1].detach().cpu().numpy())
                    handle = model.get_submodule(item).register_forward_hook(capture)
                    hooks.callback(handle.remove)
            result = native(text)
        if is_neural:
            act = np.stack([np.stack(group) for group in buffers], axis=1)
            # Every saved registered-layer vector must equal the official readout supplied to the scorer.
            np.testing.assert_array_equal(act[:, fixed], result["neural"].values)
        else:
            act = result["behavior"].values
        path = folder / f"presentations-{len(observations):03d}.npz"
        tmp = path.with_suffix(".partial.npz")
        np.savez(tmp, values=act, stimulus=np.asarray(list(text), dtype=str))
        os.replace(tmp, path)
        observations.append({"stimuli":len(text), "file":path.name, "shape":list(act.shape), "sha256":digest(path)})
        return result
    subject.digest_text = record
    with ExitStack() as stack:
        if benchmark.startswith("Pereira2018."):
            from common import DATA
            stack.enter_context(patch.object(pereira, "load_dataset", dataset))
            stack.enter_context(patch.object(pereira, "load_from_s3", ceiling_file))
            stack.enter_context(patch.object(pereira, "load_metric", lambda _, **kw:ridge_pearsonr(**kw)))
            n = benchmark.split(".")[1][:3]
            bench = getattr(pereira, f"Pereira2018_{n}sentences_ridge")()
            source = DATA
        else:
            source, _ = assembly_groups(benchmark)
            if not benchmark.startswith("Futrell"):
                import json
                evidence = owner / "artifacts/brainpilotbench-research-v1/brainscore-research-distilgpt2/evidence.json"
                ceiling = json.loads(evidence.read_text())["measurements"]["distilgpt2"][benchmark]["ceiling"]
                stack.enter_context(patch.object(ExtrapolationCeiling, "__call__", return_value=Score(ceiling)))
            bench = build_benchmark(benchmark)
        with torch.inference_mode():
            score = bench(subject)
        return dict(version=int(bench.version), score=float(score), raw=float(score.attrs["raw"]),
                    ceiling=float(bench.ceiling), source_sha256=digest(source), observations=observations,
                    activation_layers=[] if benchmark.startswith("Futrell") else all_layers,
                    fixed_readout="reading_times" if benchmark.startswith("Futrell") else layer)
