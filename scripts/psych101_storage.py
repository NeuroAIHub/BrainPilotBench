"""Resolve the operator's private CephFS area. Shared claim folders hold only status."""

import os
import subprocess
from pathlib import Path

from scripts.psych101_runtime.protocol import need


def ceph_site(team):
    team = Path(team).absolute()
    need(team == team.resolve(strict=True), "团队根目录不能含链接")
    site = team / "04_collab/handoffs"
    need(
        site.resolve(strict=True) == site
        and not site.stat().st_mode & 7
        and not (site / "FORMAT").is_symlink()
        and (site / "FORMAT").read_bytes() == b"brainbench/team-handoff/1\n",
        "Invalid team handoff directory",
    )
    filesystem = subprocess.check_output(
        ["findmnt", "-n", "-o", "FSTYPE", "-T", str(site)], text=True
    ).strip()
    need(
        filesystem in ("ceph", "fuse.ceph", "fuse.ceph-fuse"),
        "正式实验需要真正挂载的 CephFS，不能回落到本机磁盘",
    )
    return site


def private_folder(path):
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    need(
        path == path.resolve(strict=True)
        and path.is_dir()
        and info.st_uid == os.getuid()
        and not info.st_mode & 0o077,
        "必须使用本人专用的受控目录",
    )
    return path


def controlled_runs(team):
    site = ceph_site(team)
    path = site
    for component in (f"owner-{os.getuid()}", "psychology", "runs"):
        path = private_folder(path / component)
        need(path.stat().st_dev == site.stat().st_dev, "受控目录必须位于同一挂载点")
    return path


def resolve_output(phase, out, claim, team):
    if phase == "smoke":
        need(out is not None, "离线演练请单独指定 --out")
        return out.absolute(), None
    if not team and claim and len(claim.parents) >= 5:
        team = claim.parents[4]
    need(team, "正式运行请设置 BRAINBENCH_ROOT 或提供团队根目录")
    team = Path(team).absolute()
    if claim:
        need(
            len(claim.absolute().parents) >= 5 and claim.absolute().parents[4] == team,
            "认领与交件必须在同一团队目录",
        )
    target = controlled_runs(team)
    need(out is None or out.absolute() == target, "正式运行只接受 CephFS 受控目录")
    return target, team


def trace_area(team):
    site = ceph_site(team)
    parent = private_folder(site / f"raw-{os.getuid()}")
    need(parent.stat().st_dev == site.stat().st_dev, "原件目录跨挂载点")
    return parent
