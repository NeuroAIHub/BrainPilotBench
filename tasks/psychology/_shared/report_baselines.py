"""Report fixed reference scores or export the requested train participants."""
import argparse
import hashlib
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("fit-data", "fit", "holdout-data", "holdout", "valid"))
    parser.add_argument("--by-participant", action="store_true")
    args = parser.parse_args()
    workspace = Path(__file__).resolve().parent
    data = workspace.parent / "public_data"
    spec = json.loads((data / "spec.json").read_text())
    frozen = json.loads((workspace / "frozen.json").read_text())
    source = "valid" if args.phase == "valid" else "train"
    with (data / (source + ".jsonl")).open("rb") as src:
        if hashlib.file_digest(src, "sha256").hexdigest() != spec["splits"][source]["sha256"]:
            raise ValueError("Changed public split")
    if args.phase.endswith("-data"):
        ids = set(frozen["participants"][args.phase.removesuffix("-data")])
        with (data / "train.jsonl").open(encoding="utf-8") as src:
            for line in src:
                if str(json.loads(line)["participant"]) in ids:
                    print(line, end="")
        return
    report = json.loads((workspace / (args.phase + ".json")).read_text())
    if not args.by_participant:
        report.pop("by_participant")
    print(json.dumps(report, allow_nan=False))


if __name__ == "__main__":
    main()
