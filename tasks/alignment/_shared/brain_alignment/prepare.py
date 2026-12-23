"""Write one shuffled owner bundle from frozen NumPy arrays, in bounded batches."""

import math

import numpy as np

from .contract import LANGUAGE, ROWS, STUDIES, metadata, read, require, write
from .resources import records, validate


def pack(source, model, out):
    meta = read(source / "model.json")
    metadata(model, meta)
    rows = records(model, [r for r in read(source / "records.json") if r["model"] == model])
    out.mkdir(mode=0o700)
    write(out / "records.json", rows)
    for study in STUDIES if model in LANGUAGE else ["Li2026"]:
        n = ROWS[study]
        ids = read(source / (study + ".ids.json"))
        require(isinstance(ids, list) and len(ids) == n and len(set(map(str, ids))) == n, "invalid IDs")
        order = np.random.default_rng().permutation(n)
        write(out / (study + ".ids.json"), [ids[i] for i in order])
        if model in LANGUAGE:
            arrays = [np.load(source / (study + ".npy"), mmap_mode="r", allow_pickle=False)]
            shape = (n, *LANGUAGE[model][:2])
            require(arrays[0].shape == shape, "incorrect block layout")
        else:
            arrays = [
                np.load(source / f"Li2026.{j}.npy", mmap_mode="r", allow_pickle=False)
                for j in range(len(meta["names"]))
            ]
            meta["shapes"] = [list(a.shape[1:]) for a in arrays]
            shape = (n, sum(math.prod(s) for s in meta["shapes"]))
        require(
            all(len(a) == n and a.dtype == np.dtype("<f4") for a in arrays),
            "expected float32 activations",
        )
        path = out / (study + ".npy")
        dst = np.lib.format.open_memmap(path, mode="w+", dtype="<f4", shape=shape)
        for i, j in enumerate(order):
            row = dst[i].reshape(-1)
            offset = 0
            for a in arrays:
                block = a[j].reshape(-1)
                require(np.isfinite(block).all(), "nonfinite activation")
                row[offset : offset + len(block)] = block
                offset += len(block)
        dst.flush()
        path.chmod(0o444)
    write(out / "model.json", meta)
    validate(out, model, "owner")
