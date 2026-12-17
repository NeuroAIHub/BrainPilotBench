"""Reproduce the panel manifest from archived model pages (offline)."""
import hashlib
import json
import sys
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from coverage import DetailScores

MODELS = {
    "language": [(1651, "distilgpt2"), (2072, "gpt2"), (2073, "gpt2-medium"),
                 (2075, "gpt-neo-125m"), (2737, "opt-6.7b"), (2710, "mistral-7b")],
    "vision": [(982, "alexnet"), (2240, "resnet50_imagenet_full"), (1025, "grcnn"),
               (2893, "vits14_supervised_linhead"), (2888, "vith14_supervised_linhead"),
               (2873, "ijepa_vith14_linhead")]}
# (registered leaf, benchmark version, inverse of its rational panel weight)
LEAVES = {
    "language": [("Pereira2018.243sentences-ridge", 1, 12), ("Pereira2018.384sentences-ridge", 1, 12),
                 ("Blank2014-ridge", 1, 6), ("Fedorenko2016-ridge", 3, 6), ("Futrell2018-pearsonr", 1, 2)],
    "vision": [("tong.Coggan2024_fMRI.V1-rdm", 1, 12), ("tong.Coggan2024_fMRI.IT-rdm", 1, 12),
               ("Li2026.V2-ridgecv", 1, 18), ("Li2026.V4-ridgecv", 1, 18), ("Li2026.IT-ridgecv", 1, 18),
               ("Bracci2019.anteriorVTC-rdm", 1, 6), ("Geirhos2021edge-error_consistency", 1, 12),
               ("Geirhos2021silhouette-error_consistency", 1, 12), ("Baker2022inverted-accuracy_delta", 1, 6),
               ("BMD2024.dotted_1Behavioral-accuracy_distance", 1, 6)]}
REVISIONS = {"language": "cc9f623151b5e64be1919c8a8a8b08edc317b784",
             "vision": "e78c17eef7de038f955a6645b70aea03875133d3"}


def freeze(pages):
    result = {"version": "1", "date": "2026-12-03", "upstream": REVISIONS,
              "distilgpt2_futrell_release_revision": "87058fe979640b01cf144299b84fb828300ea837",
              "modalities": {}}
    for domain, leaves in LEAVES.items():
        if sum(Fraction(1, w) for _, _, w in leaves) != 1:
            raise ValueError("weights must sum to one")
        entries = []
        for ident, model in MODELS[domain]:
            page = (pages / f"{domain}-{ident}.html").read_bytes()
            parser = DetailScores()
            parser.feed(page.decode())
            scores = {key: parser.scores[f"{key}_v{v}"] for key, v, _ in leaves}
            weighted = sum(Fraction(scores[key]) / w for key, _, w in leaves)
            entries.append(dict(model=model, submission_id=ident, url=f"https://www.brain-score.org/model/{domain}/{ident}",
                                html_sha256=hashlib.sha256(page).hexdigest(), displayed_leaves=scores,
                                weighted_display_approx=round(float(weighted), 8)))
        result["modalities"][domain] = {
            "benchmarks": [dict(id=k, version=v, weight=f"1/{w}") for k, v, w in leaves], "models": entries}
    return result


if __name__ == "__main__":
    print(json.dumps(freeze(Path(sys.argv[1])), indent=2))
