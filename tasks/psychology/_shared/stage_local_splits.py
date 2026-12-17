"""Build or verify an owner-only local Psych-101 dataset. Never score or publish it."""
import argparse
from collections import Counter
from contextlib import ExitStack
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import tempfile

import behavior_baselines as behavior
from prepare_public import digest
from responses import parse_transcript
from stage_public_packet import INDEX, load_index, regular_file

ROOT = INDEX.parent
REPO = ROOT.parents[1]
SPLITS = ("fit", "holdout", "valid")
MISSING = "wilson2014humans/exp2.csv"


def private_path(path, directory=False):
    metadata = path.lstat()
    expected_type = stat.S_ISDIR if directory else stat.S_ISREG
    if (not expected_type(metadata.st_mode)
            or metadata.st_uid != os.geteuid() or metadata.st_mode & 0o077
            or (not directory and metadata.st_nlink != 1)):
        raise ValueError(f"Expected an owner-only {'directory' if directory else 'file'}: {path.name}")


def task_ids():
    with (ROOT / "six-domain-selection.csv").open() as stream:
        return [item["task_id"] for item in csv.DictReader(stream)]


def partition_public(task, workspaces, target, verify):
    """Check the pinned input and preserve its exact rows and within-split order."""
    data = workspaces / task["task_id"] / "public_data"
    train = data / "train.jsonl"
    for path in (train, data / "valid.jsonl"):
        if path.is_symlink() or not path.is_file():
            raise ValueError("Invalid public data path")
    ids = (pid for pid, _ in behavior.rows(train, task, "train"))
    fit = set(behavior.partition(task["experiment_id"], ids)["fit"])
    with ExitStack() as stack:
        streams = {}
        for split in SPLITS:
            path = target / f"{split}.jsonl"
            if verify:
                private_path(path)
            streams[split] = stack.enter_context(path.open("rb" if verify else "xb"))
        for part in ("train", "valid"):
            checksum = hashlib.sha256()
            path = data / f"{part}.jsonl"
            with path.open("rb") as stream:
                for raw in stream:
                    checksum.update(raw)
                    chosen = "valid"
                    if part == "train":
                        chosen = "fit" if read_row(raw)["participant"] in fit else "holdout"
                    if verify:
                        if streams[chosen].readline() != raw:
                            raise ValueError(f"Wrong public record or order in {chosen}")
                    else:
                        streams[chosen].write(raw)
            if checksum.hexdigest() != task["splits"][part]["sha256"]:
                raise ValueError(f"Changed public {part} file")
        if verify and any(stream.read(1) for stream in streams.values()):
            raise ValueError("Extra public records")


def read_row(raw):
    try:
        row = json.loads(raw)
        if (set(row) != {"experiment", "participant", "text"} or
                not all(isinstance(x, str) and x for x in row.values())):
            raise ValueError
        return row
    except (ValueError, TypeError, AttributeError):
        raise ValueError("Invalid Psych-101 record") from None


def partition_test(source, tasks, target, verify):
    """Route only by the checked public experiment index. Preserve each input line."""
    with ExitStack() as stack:
        streams = {}
        with source.open("rb") as src:
            for raw in src:
                exp = read_row(raw)["experiment"]
                if exp not in tasks or exp == MISSING:
                    raise ValueError("Unrecognized experiment in local Test")
                if exp not in streams:
                    folder = target / tasks[exp]["task_id"]
                    if not verify:
                        folder.mkdir(mode=0o700)
                    private_path(folder, True)
                    path = folder / "test.jsonl"
                    if verify:
                        private_path(path)
                    streams[exp] = stack.enter_context(path.open("rb" if verify else "xb"))
                if verify:
                    if streams[exp].readline() != raw:
                        raise ValueError("Test does not match source order or content")
                else:
                    streams[exp].write(raw)
        if set(tasks) - set(streams) != {MISSING}:
            raise ValueError("Incomplete Test coverage")
        if verify and any(stream.read(1) for stream in streams.values()):
            raise ValueError("Unexpected additional Test records")


def audit_task(task, folder, panel):
    parts = (*SPLITS, "test") if panel else ("test",)
    if {p.name for p in folder.iterdir()} != {f"{part}.jsonl" for part in parts}:
        raise ValueError("Unexpected task directory contents")
    seen, texts, files = set(), {}, {}
    for part in parts:
        path = folder / f"{part}.jsonl"
        private_path(path)
        counts = texts[part] = Counter()
        responses = 0
        with path.open("rb") as stream:
            for raw in stream:
                row = read_row(raw)
                if row["experiment"] != task["experiment_id"] or row["participant"] in seen:
                    raise ValueError(f"Wrong experiment or repeated participant in {task['task_id']}")
                seen.add(row["participant"])
                text = row["text"]
                counts[hashlib.sha256(text.encode()).digest()] += 1
                n = len(parse_transcript(text).responses)
                if not n:
                    raise ValueError("Empty response sequence")
                responses += n
        files[part] = {"rows": counts.total(), "responses": responses, "unique_texts": len(counts),
                       "bytes": path.stat().st_size, "sha256": digest(path)}
    entry = {"experiment_id": task["experiment_id"], "splits": files}
    if panel:
        public = set().union(*(texts[k].keys() for k in SPLITS))
        test = texts["test"]
        pools = {k: texts[k] for k in SPLITS}
        pools["public"] = public
        entry["test_rows_matching"] = {k: sum(test[h] for h in test if h in pool)
                                       for k, pool in pools.items()}
        entry["text_overlap"] = bool(entry["test_rows_matching"]["public"])
    return entry


def assemble(source, workspaces, target, verify=False):
    index = load_index(INDEX)
    tasks = {row["experiment_id"]: row for row in index["tasks"]}
    panel = task_ids()
    private_path(target, True)
    partition_test(source, tasks, target, verify)
    manifest = {"schema": "psych101-local-splits/1", "source_sha256": digest(source),
                "partition_version": behavior.VERSION, "absent_experiment": MISSING, "tasks": {}}
    entries = manifest["tasks"]
    for exp, task in tasks.items():
        if exp == MISSING:
            continue
        name = task["task_id"]
        folder = target / name
        if name in panel:
            partition_public(task, workspaces, folder, verify)
        entries[name] = audit_task(task, folder, name in panel)
    table = io.StringIO()
    writer = csv.writer(table, lineterminator="\n")
    writer.writerow(["task_id", *[f"{k}_participants" for k in (*SPLITS, "test")],
                     "test_responses", "unique_test_texts", "test_rows_matching_fit",
                     "test_rows_matching_holdout", "test_rows_matching_valid", "test_rows_matching_public"])
    for name in panel:
        entry = entries[name]
        parts = entry["splits"]
        writer.writerow([name, *[parts[k]["rows"] for k in (*SPLITS, "test")],
                         parts["test"]["responses"], parts["test"]["unique_texts"],
                         *[entry["test_rows_matching"][k] for k in (*SPLITS, "public")]])
    for name, contents in (("panel.csv", table.getvalue()),
                           ("manifest.json", json.dumps(manifest, indent=2, sort_keys=True) + "\n")):
        path = target / name
        if verify:
            private_path(path)
            if path.read_bytes() != contents.encode():
                raise ValueError(f"Local {name} mismatch")
        else:
            path.write_bytes(contents.encode())
    if {p.name for p in target.iterdir()} != set(entries) | {"panel.csv", "manifest.json"}:
        raise ValueError("Unexpected local dataset contents")
    return {"tasks": len(entries), "panel_tasks": len(panel),
            "test_records": sum(item["splits"]["test"]["rows"] for item in entries.values()),
            "panel_test_responses": sum(entries[t]["splits"]["test"]["responses"] for t in panel),
            "review_text_overlap": [t for t in panel if entries[t]["text_overlap"]]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["stage", "verify"])
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--workspaces", required=True, type=Path)
    parser.add_argument("--destination", required=True, type=Path)
    args = parser.parse_args()
    source, target = args.source, args.destination
    regular_file(source)
    private_path(source)
    private_path(source.parent, True)
    private_path(target.parent, True)
    for path in (source, target):
        if not path.is_absolute() or path.resolve() != path or path.is_relative_to(REPO):
            parser.error("Use absolute, link-free private paths outside the repository")
    if target.is_relative_to(args.workspaces.resolve()):
        parser.error("Keep private files outside the public workspaces")
    os.umask(0o077)
    if args.mode == "stage":
        if target.exists():
            parser.error("Destination exists. Use verify or choose a fresh destination")
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            stage = Path(tmp) / "dataset"
            stage.mkdir(mode=0o700)
            summary = assemble(source, args.workspaces, stage)
            stage.rename(target)
    else:
        summary = assemble(source, args.workspaces, target, verify=True)
    print(json.dumps({"mode": args.mode, **summary}))


if __name__ == "__main__":
    main()
