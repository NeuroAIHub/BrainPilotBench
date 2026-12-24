"""Relocatable, role-specific manifests. The operator supplies the trusted manifest digest."""

import math
from fractions import Fraction

from .contract import (
    LANGUAGE,
    PANEL,
    REGIONS,
    ROWS,
    STUDIES,
    VISION,
    digest,
    metadata,
    read,
    require,
    write,
)


def files(model, role):
    if role == "development":
        if model in LANGUAGE:
            return {"model.json", "states.npy", "groups.npy", "y.npy"}
        index, n, *_ = VISION[model]
        return {
            f"model{index}.json",
            "bracci-IT.npy",
            *(f"coggan-{r}.npy" for r in REGIONS),
            *(f"{tag}-{index}-{j}.npy" for tag in ("dev", "primary", "transfer") for j in range(n)),
        }
    require(role == "owner", "invalid role")
    names = {"model.json", "records.json"}
    studies = STUDIES if model in LANGUAGE else ["Li2026"]
    return names | {s + suffix for s in studies for suffix in (".npy", ".ids.json")}


def shape(file):
    import numpy as np

    x = np.load(file, allow_pickle=False, mmap_mode="r")
    require(x.dtype.kind in "iuf" and all(x.shape), "invalid array")
    return x.shape


def records(model, items):
    kind = "language" if model in LANGUAGE else "vision"
    refs = {r["id"]: r for r in PANEL["modalities"][kind]["benchmarks"]}
    require(
        len(items) == len(refs) and {r["benchmark"] for r in items} == set(refs), "wrong measurement set"
    )
    for r in items:
        name = r["benchmark"]
        require(
            set(r)
            == {
                "benchmark",
                "version",
                "model",
                "raw",
                "ceiling",
                "power",
                "ceiling_power",
                "denominator",
            }
            and r["model"] == model
            and r["version"] == refs[name]["version"],
            "record identity mismatch",
        )
        require(
            all(
                type(r[k]) in (int, float) and math.isfinite(r[k])
                for k in ("raw", "ceiling", "denominator")
            )
            and r["ceiling"] > 0
            and r["denominator"] == 1 / Fraction(refs[name]["weight"]),
            "invalid normalization",
        )
        powers = (2, 2) if name.startswith("tong.") else (2, 1) if name.startswith("Li2026.") else (1, 1)
        require((r["power"], r["ceiling_power"]) == powers, "wrong normalization powers")
    return items


def validate(root, model, role):
    import numpy as np

    require(
        root.is_dir() and set(p.name for p in root.iterdir()) == files(model, role),
        "unexpected or missing bundle members",
    )
    require(all(p.is_file() and not p.is_symlink() for p in root.iterdir()), "invalid bundle path")
    language = model in LANGUAGE
    name = "model.json" if language or role == "owner" else f"model{VISION[model][0]}.json"
    meta = read(root / name)
    if role == "owner":
        records(model, read(root / "records.json"))
        if not language:
            shapes = meta.pop("shapes")
            require(
                len(shapes) == VISION[model][1]
                and all(len(s) in (1, 3) and all(type(a) is int and a > 0 for a in s) for s in shapes),
                "bad node shapes",
            )
        for study in STUDIES if language else ["Li2026"]:
            ids = read(root / (study + ".ids.json"))
            n = ROWS[study]
            require(
                len(ids) == len(set(map(str, ids))) == n and isinstance(ids, list), "wrong stimulus IDs"
            )
            x = np.load(root / (study + ".npy"), allow_pickle=False, mmap_mode="r")
            expected = (n, *LANGUAGE[model][:2]) if language else (n, sum(math.prod(s) for s in shapes))
            require(
                x.dtype == np.dtype("<f4") and x.flags.c_contiguous and x.shape == expected,
                "wrong held-out activations",
            )
    elif language:
        require(shape(root / "states.npy") == (243, *LANGUAGE[model][:2]), "wrong layer layout")
        labels = shape(root / "y.npy")
        require(len(labels) == 2 and labels[0] == 243, "wrong development responses")
        g = np.load(root / "groups.npy", allow_pickle=False)
        require(
            g.shape == (243,) and g.dtype.kind in "iu" and len(np.unique(g)) == 24, "wrong story groups"
        )
    else:
        i, count, *_ = VISION[model]
        for j in range(count):
            d, p, t = [shape(root / f"{k}-{i}-{j}.npy") for k in ("dev", "primary", "transfer")]
            require(
                len(d) in (2, 4) and d[0] == p[0] == 12 and t[0] == 27 and d[1:] == p[1:] == t[1:],
                "invalid visual split",
            )
        require(
            shape(root / "bracci-IT.npy") == (27, 27, 12)
            and all(shape(root / f"coggan-{r}.npy") == (24, 24, 9) for r in REGIONS),
            "wrong RDM",
        )
    metadata(model, meta)


def freeze(root, model, role, manifest):
    validate(root, model, role)
    require(not manifest.resolve().is_relative_to(root.resolve()), "keep manifest separate")
    write(
        manifest,
        dict(
            schema="alignment-bundle/1",
            model=model,
            role=role,
            files={name: digest(root / name) for name in sorted(files(model, role))},
        ),
    )
    return digest(manifest)


def verify(root, model, role, manifest, expected):
    require(digest(manifest) == expected, "manifest digest mismatch")
    doc = read(manifest)
    require(
        (doc["schema"], doc["model"], doc["role"]) == ("alignment-bundle/1", model, role)
        and set(doc["files"]) == files(model, role),
        "wrong bundle identity",
    )
    validate(root, model, role)
    for name, h in doc["files"].items():
        require(digest(root / name) == h, "bundle digest mismatch")
    return doc["files"]
