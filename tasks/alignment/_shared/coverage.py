"""Rebuild the versioned coverage table or list activation jobs for one submission."""
import argparse
import csv
import json
import math
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "coverage.tsv"
MODELS = {"language": {2737: "opt-6.7b", 2710: "mistral-7b"},
          "vision": {2873: "ijepa_vith14_linhead", 2888: "vith14_supervised_linhead"}}
CATEGORIES = ("neural", "behavior", "engineering")
COLUMNS = ("modality", "category", "benchmark", "version", "activations", "readout",
           *(name for models in MODELS.values() for name in models.values()))


class DetailScores(HTMLParser):
    def __init__(self):
        super().__init__()
        self.key = None
        self.parts = []
        self.scores = {}

    def handle_starttag(self, tag, attrs):
        if tag == "td":
            self.key = dict(attrs).get("data-benchmark")
            self.parts = []

    def handle_data(self, data):
        if self.key:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == "td" and self.key:
            value = "".join(self.parts).strip()
            if self.key in self.scores or not math.isfinite(float(value)):
                raise ValueError(f"invalid score cell {self.key}: {value}")
            self.scores[self.key] = value
            self.key = None


def protocol(domain, category, benchmark):
    if category == "neural":
        reuse = benchmark.startswith(("Pereira2018.", "tong.Coggan2024_fMRI."))
        return ("reuse_fp32" if reuse else "extract", "official_neural")
    if domain == "language":
        return "extract", "native_reading_times"
    return "extract", "native_visual_task"


def audit(folder):
    for domain, models in MODELS.items():
        html = (folder / f"{domain}-tree.html").read_text()
        match = re.search(r'id="ld-row-data"[^>]*>(.*?)</script>', html, re.S)
        board = {row["id"]: row for row in json.loads(match[1])}
        details = {}
        for model_id, name in models.items():
            if board[model_id]["model"]["name"] != name:
                raise ValueError(f"wrong official submission {model_id}")
            parser = DetailScores()
            parser.feed((folder / f"{domain}-{model_id}.html").read_text())
            details[name] = parser.scores
        # The official ordered columns group each domain under three v0 section headers.
        # Positive versions in this snapshot are individual benchmarks.
        first = board[next(iter(models))]
        category = None
        leaves = set()
        for key in first:
            if key in {f"{section}_{domain}_v0" for section in CATEGORIES}:
                category = key.split("_")[0]
            versioned = re.fullmatch(r"(.+)_v([1-9]\d*)", key)
            if not versioned:
                continue
            if category is None:
                raise ValueError(f"ungrouped benchmark {key}")
            leaves.add(key)
            benchmark, version = versioned.groups()
            work, readout = protocol(domain, category, benchmark)
            row = dict(modality=domain, category=category, benchmark=benchmark,
                       version=version, activations=work, readout=readout)
            for model_id, name in models.items():
                coarse = board[model_id][key]["value"]
                detail = details[name].get(key)
                if coarse in ("", "X"):
                    if detail is not None:
                        raise ValueError(f"inconsistent missing value for {name}/{key}")
                    row[name] = coarse or "missing"
                else:
                    if detail is None or abs(float(coarse) - float(detail)) > 0.00551:
                        raise ValueError(f"inconsistent scores for {name}/{key}")
                    row[name] = detail
            yield row
        for scores in details.values():
            if any(re.fullmatch(r".+_v[1-9]\d*", key) and key not in leaves for key in scores):
                raise ValueError("model page lists a leaf absent from the leaderboard")


def jobs():
    with SNAPSHOT.open() as stream:
        for row in csv.DictReader(stream, delimiter="\t"):
            for name in MODELS[row["modality"]].values():
                value = row[name]
                state = {"missing": "missing", "X": "X"}.get(value, "published")
                job = {k: row[k] for k in COLUMNS[:6]}
                job.update(version=int(row["version"]), model=name, website_status=state,
                           website_score=float(value) if state == "published" else None)
                yield job


def key(row):
    return row["model"], row["benchmark"], row["version"]


def compare(all_jobs, records):
    available = {key(job) for job in all_jobs}
    local = {}
    for record in records:
        index = key(record)
        if index not in available or type(record["version"]) is not int or index in local:
            raise ValueError(f"unknown, unversioned or duplicate combination {index}")
        if record["scope"] != "official_full":
            raise ValueError(f"website comparison requires full official protocol: {index}")
        score = record["score"]
        if type(score) not in (float, int) or not math.isfinite(score):
            raise ValueError(f"invalid local score: {index}")
        local[index] = score
    for job in all_jobs:
        score = local.get(key(job))
        reference = job["website_score"]
        delta = None
        if score is None:
            status = "pending"
        elif reference is None:
            status = "no_numeric_reference"
        else:
            delta = score - reference
            status = "matches_display" if abs(delta) <= 0.000500000001 else "different"
        yield dict(job, local_score=score, delta=delta, comparison=status)


def replay(job):
    """Use the registered model and the benchmark's native behavior or neural readout."""
    from importlib import import_module

    upstream = import_module("brainscore_" + job["modality"])
    benchmark = upstream.load_benchmark(job["benchmark"])
    if benchmark.version != job["version"]:
        raise ValueError(f"installed benchmark v{benchmark.version} differs from snapshot v{job['version']}")
    candidate = upstream.load_model(job["model"])
    if job["modality"] == "vision":
        from brainscore_core.benchmarks import score_benchmark
        score = score_benchmark(benchmark, candidate)
    else:
        score = benchmark(candidate)
    return dict(model=job["model"], benchmark=job["benchmark"], version=job["version"],
                scope="official_full", score=float(score))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    capture = commands.add_parser("snapshot", help="read saved official HTML pages and write TSV")
    capture.add_argument("pages", type=Path)
    models = [m for domain in MODELS.values() for m in domain.values()]
    queue = commands.add_parser("queue", help="emit one JSON job per model and versioned benchmark")
    queue.add_argument("--model", choices=models)
    queue.add_argument("--needs-forward", action="store_true")
    report = commands.add_parser("compare", help="join verified full-protocol score JSONL to the entire snapshot")
    report.add_argument("scores", type=Path)
    baseline = commands.add_parser("replay", help="run a registered model's official full-protocol baseline")
    baseline.add_argument("model", choices=models)
    baseline.add_argument("benchmark")
    baseline.add_argument("output", type=Path, help="new JSONL file for the local score")
    args = parser.parse_args()
    if args.command == "snapshot":
        rows = list(audit(args.pages))
        writer = csv.DictWriter(sys.stdout, fieldnames=COLUMNS, delimiter="\t", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    elif args.command == "replay":
        job = next((j for j in jobs() if (j["model"], j["benchmark"]) == (args.model, args.benchmark)), None)
        if job is None:
            parser.error("model and benchmark must share a modality and belong to the snapshot")
        if args.output.exists():
            parser.error(f"output already exists: {args.output}")
        payload = json.dumps(replay(job), allow_nan=False)
        with args.output.open("x") as output:
            output.write(payload + "\n")
    elif args.command == "compare":
        with args.scores.open() as stream:
            for row in compare(list(jobs()), (json.loads(line) for line in stream if line.strip())):
                print(json.dumps(row, allow_nan=False))
    else:
        for job in jobs():
            if args.model and job["model"] != args.model:
                continue
            if args.needs_forward and job["activations"] != "extract":
                continue
            print(json.dumps(job, allow_nan=False))


if __name__ == "__main__":
    main()
