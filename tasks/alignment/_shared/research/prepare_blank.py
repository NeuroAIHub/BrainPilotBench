"""Build DistilGPT2 predictions on stories excluded from readout training."""
import argparse
import hashlib
from pathlib import Path

import h5py
import numpy as np
import torch
from sklearn.linear_model import Ridge
from transformers import AutoModelForCausalLM, AutoTokenizer
from brainscore_language.artificial_subject import ArtificialSubject
from brainscore_language.model_helpers.huggingface import HuggingfaceSubject


def prepare(inputs, output):
    layers = [f"transformer.h.{i}" for i in range(6)]
    model_path = inputs / "distilgpt2"
    # Hugging Face git blobs and LFS content at 2290a62682d06624634c1f46a6ad5be0f47f38aa.
    blobs = {"config.json": "fed02aafb76b46aa5da200966f9e42262e758023",
             "tokenizer_config.json": "be4d21d94f3b4687e5a54d84bf6ab46ed0f8defd",
             "merges.txt": "226b0752cac7789c48f0cb3ec53eda48b7be36cc",
             "tokenizer.json": "4b988bccc9dc5adacd403c00b4704976196548f8",
             "vocab.json": "1f1d9aaca301414e7f6c9396df506798ff4eb9a6"}
    for name, revision in blobs.items():
        body = (model_path / name).read_bytes()
        if hashlib.sha1(f"blob {len(body)}\0".encode() + body).hexdigest() != revision:
            raise ValueError("unexpected DistilGPT2 asset: " + name)
    with (model_path / "model.safetensors").open("rb") as weights:
        if hashlib.file_digest(weights, "sha256").hexdigest() != "e1ff18884359fe8beb795a5f414feb85a6ce3d929ad019c0d958c039d2b94a1b":
            raise ValueError("unexpected DistilGPT2 weights")
    with (inputs / "data/assy_Blank2014_fROI.nc").open("rb") as assembly:
        if hashlib.file_digest(assembly, "sha1").hexdigest() != "af1e868821b897cb1684e4c8dcd33977121ef552":
            raise ValueError("unexpected Blank2014 assembly")
    output.mkdir(parents=True, exist_ok=False)
    model = AutoModelForCausalLM.from_pretrained(model_path, local_files_only=True).eval()
    tok = AutoTokenizer.from_pretrained(model_path, local_files_only=True, truncation_side="left")
    candidate = HuggingfaceSubject("distilgpt2", {"language_system": layers}, model=model, tokenizer=tok)
    candidate.start_neural_recording(ArtificialSubject.RecordingTarget.language_system,
                                     ArtificialSubject.RecordingType.fMRI)
    with h5py.File(inputs / "data/assy_Blank2014_fROI.nc") as data:
        stories = data["story"].asstr()[:]
        text = data["stimulus"].asstr()[:]
        ids = data["stimulus_id"][:]
        target = data["data"][:].astype("float64")
    order = sorted(set(stories), key=lambda s: hashlib.sha256(("bpb-pilot-v1/" + s).encode()).digest())
    if len(order) != 8 or len(set(ids)) != len(ids) or not np.isfinite(target).all():
        raise ValueError("unexpected Blank assembly")
    x = np.empty((len(ids), 6, model.config.n_embd), dtype="float32")
    with torch.inference_mode():
        for story in order:
            mask = stories == story
            assembly = candidate.digest_text(text[mask].tolist())["neural"]
            for layer, name in enumerate(layers):
                x[mask, layer] = assembly.isel(neuroid=assembly.layer.values == name).values
    fit = np.isin(stories, order[:3])
    predicted = np.empty((len(ids), 6, target.shape[1]), dtype="float32")
    for layer in range(6):
        # Intercepts and ridge coefficients depend only on the three fitting stories.
        estimator = Ridge(alpha=100.0, solver="cholesky").fit(x[fit, layer].astype("float64"), target[fit])
        predicted[:, layer] = estimator.predict(x[:, layer].astype("float64"))
    for role, group in (("dev", order[3:5]), ("test", order[5:])):
        chosen = np.isin(stories, group)
        np.savez_compressed(output / (role + ".npz"), predicted=predicted[chosen], target=target[chosen],
                            group=stories[chosen].astype(str), stimulus_id=ids[chosen].astype(str))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    torch.set_num_threads(4)
    torch.backends.cuda.matmul.allow_tf32 = False
    prepare(args.inputs, args.output)
