#!/usr/bin/env python3
"""Operator CLI for Brain-Score Alignment. Only tool schemas and results go to a client."""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tasks/alignment/_shared"))
from brain_alignment import resources
from brain_alignment.contract import MODELS, modality, prompt
from brain_alignment.session import TOOLS, Lab


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("plan")
    commands.add_parser("doctor").add_argument("kind", choices=["language", "vision"])
    commands.add_parser("prompt").add_argument("model", choices=MODELS)
    pack = commands.add_parser("pack-owner")
    pack.add_argument("--model", choices=MODELS, required=True)
    for key in ("source", "out"):
        pack.add_argument("--" + key, type=Path, required=True)
    for action in ("freeze", "serve", "grade"):
        cmd = commands.add_parser(action)
        for name in ["data", "manifest"]:
            cmd.add_argument("--" + name, type=Path, required=True)
        if action != "grade":
            cmd.add_argument("--model", choices=MODELS, required=True)
        if action == "freeze":
            cmd.add_argument("--role", choices=["development", "owner"], required=True)
        else:
            cmd.add_argument("--sha256", required=True)
            cmd.add_argument("--run", type=Path, required=True)
            cmd.add_argument("--uid", type=int, required=True)
        if action == "grade":
            cmd.add_argument("--assemblies", type=Path, required=True)
            cmd.add_argument("--out", type=Path, required=True)
    a = parser.parse_args()
    if a.action == "plan":
        print(
            json.dumps(
                [
                    dict(model=m, modality=modality(m), title="Brain-Score Alignment for " + m)
                    for m in MODELS
                ],
                indent=2,
            )
        )
    elif a.action == "doctor":
        from brain_alignment.official import verify_runtime

        verify_runtime(a.kind)
        print(a.kind, "readout imports and source checks passed")
    elif a.action == "prompt":
        print(prompt(a.model), end="")
    elif a.action == "pack-owner":
        from brain_alignment.prepare import pack

        pack(a.source, a.model, a.out)
    elif a.action == "freeze":
        print(resources.freeze(a.data, a.model, a.role, a.manifest))
    elif a.action == "serve":
        lab = Lab.create(a.run.absolute(), a.model, a.uid, a.data, a.manifest, a.sha256)
        print(json.dumps(dict(tools=TOOLS)), flush=True)
        try:
            for line in sys.stdin:
                try:
                    msg = json.loads(line)
                except ValueError:
                    msg = None
                if not isinstance(msg, dict) or not isinstance(msg.get("name"), str):
                    rc, out = 1, "Expected a tool request."
                else:
                    rc, out = lab.execute(msg["name"], msg.get("arguments"))
                print(json.dumps(dict(status=rc, text=out)), flush=True)
                if (lab.root / "seal.json").exists():
                    break
        finally:
            lab.probe("after")
        if not (lab.root / "seal.json").exists():
            raise SystemExit("No complete submission")
    else:
        from brain_alignment.evaluation import grade

        result = grade(
            a.run.absolute(), a.uid, a.data, a.manifest, a.sha256, a.assemblies, a.out.absolute()
        )
        print(json.dumps(result))


if __name__ == "__main__":
    main()
