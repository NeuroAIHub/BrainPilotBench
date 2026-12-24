"""Single source of task identity, resources and validation rules."""

import hashlib
import json
import math
import os
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PANEL = json.loads((HERE.parents[1] / "panel-v1.json").read_bytes())
LANGUAGE = {
    "distilgpt2": (6, 768, 5),
    "gpt2": (12, 768, 11),
    "gpt2-medium": (24, 1024, 22),
    "gpt-neo-125m": (12, 768, 11),
    "opt-6.7b": (32, 4096, 31),
    "mistral-7b": (32, 4096, 31),
}
# Archive index, node count and reference taps in V2, V4, IT order.
VISION = {
    "alexnet": (0, 22, 7, 7, 12),
    "resnet50_imagenet_full": (1, 143, 99, 57, 107),
    "grcnn": (2, 44, 20, 2, 20),
    "vits14_supervised_linhead": (3, 14, 4, 7, 11),
    "vith14_supervised_linhead": (4, 32, 13, 21, 31),
    "ijepa_vith14_linhead": (5, 32, 13, 21, 31),
}
MODELS = (*LANGUAGE, *VISION)
REGIONS = ("V2", "V4", "IT")
STUDIES = ("Pereira2018.384sentences", "Blank2014", "Fedorenko2016")
ROWS = dict(zip(STUDIES, (384, 1317, 416)))
ROWS["Li2026"] = 1000
SECONDS = 2700
CALLS = 40
LIMITS = {"language": 16384, "vision": 524288}


def require(ok, why):
    if not ok:
        raise ValueError(why)


def modality(model):
    require(model in MODELS, "unknown model")
    return "language" if model in LANGUAGE else "vision"


def prompt(model):
    kind = modality(model)
    if kind == "language":
        count, width, reference = LANGUAGE[model]
        fields = dict(count=count, width=width, reference=reference)
    else:
        index, count, v2, v4, it = VISION[model]
        fields = dict(index=index, count=count, v2=v2, v4=v4, it=it)
    return (HERE / (kind + ".md")).read_text(encoding="utf-8").format(model=model, **fields)


def digest(file):
    h = hashlib.sha256()
    with file.open("rb") as f:
        for block in iter(lambda: f.read(4 << 20), b""):
            h.update(block)
    return h.hexdigest()


def write(path, data, *, replace=False):
    """Atomic publication. Do not overwrite a seal or completed grade."""
    payload = (json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode()
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(payload)
        f.flush()
        os.fsync(f.fileno())
    try:
        if replace:
            os.replace(tmp, path)
        else:
            os.link(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def read(path):
    require(path.is_file() and not path.is_symlink(), "expected a regular file")
    return json.loads(path.read_bytes())


def metadata(model, meta):
    kind = modality(model)
    require(
        set(meta) == {"model", "registered", "names"} and meta["model"] == model, "wrong model metadata"
    )
    if kind == "language":
        count, _, ref = LANGUAGE[model]
    else:
        _, count, *indices = VISION[model]
        ref = dict(zip(REGIONS, indices))
    names = meta["names"]
    require(
        meta["registered"] == ref
        and isinstance(names, list)
        and len(names) == count
        and all(isinstance(x, str) and x for x in names),
        "incorrect node order or registered readout",
    )


def features(value, model, n, expected=None):
    import numpy as np

    lang = modality(model) == "language"
    limit = LIMITS[modality(model)]
    values = {"X": value} if lang else value
    require(
        isinstance(values, dict) and set(values) == ({"X"} if lang else set(REGIONS)),
        "invalid feature keys",
    )
    arrays = {}
    for key, block in values.items():
        x = np.asarray(block)
        require(
            x.ndim == 2 and x.shape[0] == n and x.dtype.kind in "iuf", "expected a real [N,D] matrix"
        )
        if not 1 <= x.shape[1] <= limit:
            raise WidthError(x.shape[1], limit)
        require(expected is None or expected[key] == x.shape[1], "feature width changed")
        x = np.ascontiguousarray(x, dtype="<f4")
        require(np.isfinite(x).all(), "nonfinite features")
        arrays[key] = x
    return arrays


class WidthError(ValueError):
    def __init__(self, width, limit):
        self.width = width
        super().__init__(f"Feature width {width} outside 1..{limit}")


def normalized(kind, raw, ceiling):
    require(math.isfinite(raw) and math.isfinite(ceiling) and ceiling > 0, "invalid readout")
    return min(1.0, max(0.0, raw / ceiling)) if kind == "language" else raw**2 / ceiling
