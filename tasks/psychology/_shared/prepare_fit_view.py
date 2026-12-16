"""Publish only pinned public fitting rows to a local Linux group. Probe access as that UID/GID."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import behavior_baselines as behavior
from prepare_public import digest
from stage_local_splits import ROOT, REPO, private_path, task_ids


def fit_rows(workspaces, task):
    spec = json.loads((ROOT / task / "contract.json").read_text())
    path = workspaces / task / "public_data/train.jsonl"
    ids = (pid for pid, _ in behavior.rows(path, spec, "train"))
    fit = set(behavior.partition(spec["experiment_id"], ids)["fit"])
    checksum = hashlib.sha256()
    with path.open("rb") as source:
        for raw in source:
            checksum.update(raw)
            if str(json.loads(raw)["participant"]) in fit:
                yield raw
    if checksum.hexdigest() != spec["splits"]["train"]["sha256"]:
        raise ValueError("Public train changed during export")


def stage(workspaces, target, uid):
    if target.exists() or target.is_symlink():
        raise ValueError("Use a fresh directory or run verify")
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        root = Path(tmp) / "fit"
        root.mkdir()
        for task in task_ids():
            folder = root / task
            folder.mkdir()
            path = folder / "fit.jsonl"
            with path.open("xb") as stream:
                stream.writelines(fit_rows(workspaces, task))
            os.chown(path, 0, uid)
            path.chmod(0o440)
            os.chown(folder, 0, uid)
            folder.chmod(0o750)
        os.chown(root, 0, uid)
        root.chmod(0o750)
        root.rename(target)


# This fixed diagnostic runs before any Agent code. No file contents leave the child.
PROBE = """
import hashlib, json, os, sys
data = json.load(sys.stdin)
if os.getuid() != data['uid'] or os.getgid() != data['uid'] or os.getgroups():
    raise SystemExit('Unexpected child identity')
status = dict(line.strip().split(':', 1) for line in open('/proc/self/status') if ':' in line)
if int(status['NoNewPrivs']) != 1 or any(int(status[k], 16) for k in ('CapInh','CapPrm','CapEff','CapBnd','CapAmb')):
    raise SystemExit('Child privileges not cleared')
for path, expected in data['allow'].items():
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1048576), b''):
            h.update(chunk)
    if h.hexdigest() != expected or os.access(path, os.W_OK):
        raise SystemExit('Wrong or writable fit input')
for path in data['deny']:
    try:
        fd = os.open(path, os.O_RDONLY)
    except PermissionError:
        continue
    os.close(fd)
    raise SystemExit('Unexpected access to protected data')
print(json.dumps({'uid': os.getuid(), 'read_only_fit': len(data['allow']), 'denied': len(data['deny'])}))
"""


def verify(workspaces, target, uid, dataset, source):
    private_path(dataset, True)
    private_path(source)
    private_path(dataset / "manifest.json")
    manifest = json.loads((dataset / "manifest.json").read_text())
    if digest(source) != manifest["source_sha256"]:
        raise ValueError("Source differs from the local receipt")
    allow = {}
    deny = [source, dataset / "manifest.json", dataset / "panel.csv", REPO]
    deny.extend(dataset.glob("*/test.jsonl"))
    if len(deny) != 4 + len(manifest["tasks"]):
        raise ValueError("Incomplete Test inventory")
    tasks = task_ids()
    if {p.name for p in target.iterdir()} != set(tasks):
        raise ValueError("Unexpected entry in fit view")
    for task in tasks:
        folder = target / task
        path = folder / "fit.jsonl"
        if set(folder.iterdir()) != {path}:
            raise ValueError("Unexpected file in fit view")
        for node, mode in ((target, 0o750), (folder, 0o750), (path, 0o440)):
            meta = node.lstat()
            if (node.is_symlink() or meta.st_uid or meta.st_gid != uid or meta.st_mode & 0o7777 != mode
                    or (node == path and (not node.is_file() or meta.st_nlink != 1))):
                raise ValueError("Wrong permissions or linked fit input")
        expected = hashlib.sha256()
        for raw in fit_rows(workspaces, task):
            expected.update(raw)
        if expected.hexdigest() != manifest["tasks"][task]["splits"]["fit"]["sha256"]:
            raise ValueError("Fit partition differs from the private inventory")
        allow[str(path)] = expected.hexdigest()
        deny.extend(dataset / task / f"{split}.jsonl" for split in ("holdout", "valid"))
        deny.extend(workspaces / task / "public_data" / f"{split}.jsonl" for split in ("train", "valid"))
    if not all(p.exists() for p in deny):
        raise ValueError("A required probe target is missing")
    checks = {"allow": allow, "deny": [str(p.absolute()) for p in deny], "uid": uid}
    subprocess.run(["/usr/bin/setpriv", f"--reuid={uid}", f"--regid={uid}", "--clear-groups",
                    "--no-new-privs", "--bounding-set=-all", "--inh-caps=-all", "--ambient-caps=-all",
                    "/usr/bin/python3", "-IBS", "-c", PROBE], check=True, cwd="/", close_fds=True,
                   env={"PATH": "/usr/bin:/bin"}, input=json.dumps(checks), text=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["stage", "verify"])
    parser.add_argument("--uid", required=True, type=int, help="Reserved non-root UID and matching GID")
    parser.add_argument("--workspaces", required=True, type=Path)
    parser.add_argument("--dataset", required=True, type=Path)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--destination", required=True, type=Path)
    args = parser.parse_args()
    dest = args.destination
    if os.geteuid() != 0 or not 0 < args.uid < 2**31 or not shutil.which("setpriv", path="/usr/bin"):
        parser.error("Use a trusted Linux owner process with setpriv and a non-root UID")
    if (dest.resolve() != dest or dest.is_relative_to(REPO) or dest.is_relative_to(args.dataset.resolve())
            or any(p.stat().st_uid != 0 or p.stat().st_mode & 0o022 for p in dest.parents)):
        parser.error("Use an absolute path under a trusted root-owned directory outside the repository")
    os.umask(0o077)
    if args.mode == "stage":
        stage(args.workspaces, dest, args.uid)
    verify(args.workspaces, dest, args.uid, args.dataset, args.source)


if __name__ == "__main__":
    main()
