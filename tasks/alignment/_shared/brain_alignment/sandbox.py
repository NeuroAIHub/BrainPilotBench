"""Launch one clean, offline numerical worker. No preexec_fn in the CLI server."""

import json
import os
import shutil
import stat
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path

from .contract import HERE, digest, require


class SandboxError(RuntimeError):
    pass


class InvalidProgram(ValueError):
    pass


def setup(root, uid, files):
    require(
        sys.platform == "linux" and os.geteuid() == 0 and sys.version_info[:2] == (3, 11),
        "use the Linux CPython 3.11 operator runtime",
    )
    import numpy as np

    require(np.__version__ == "1.26.4", "expected NumPy 1.26.4")
    require(type(uid) is int and 0 < uid < 2**31, "a reserved non-root uid is required")
    require(
        root.parent.resolve() == root.parent
        and root.parent.stat().st_uid == 0
        and not root.parent.stat().st_mode & 0o077,
        "private operator directory required",
    )
    root.mkdir()
    root.chmod(0o755)
    data = root / "data"
    data.mkdir()
    for name, (src, h) in files.items():
        require(Path(name).name == name and not src.is_symlink() and src.is_file(), "invalid input")
        dst = data / name
        if (
            src.stat().st_uid == 0
            and stat.S_IMODE(src.stat().st_mode) == 0o444
            and src.stat().st_dev == data.stat().st_dev
        ):
            os.link(src, dst)
        else:
            shutil.copyfile(src, dst)
            dst.chmod(0o444)
        require(digest(dst) == h, "staged data changed")
    data.chmod(0o555)
    # Only trusted standard modules, no packages, startup files or operator credentials.
    stdlib = Path(sysconfig.get_path("stdlib"))

    def ignore(folder, names):
        return [
            n
            for n in names
            if n
            in ("__pycache__", "site-packages", "dist-packages", "test", "tests", "ensurepip", "idlelib")
            or (Path(folder) / n).is_symlink()
            or not ((Path(folder) / n).is_dir() or n.endswith((".py", ".so")))
        ]

    target = root / "stdlib"
    shutil.copytree(stdlib, target, ignore=ignore)
    for p in [target, *target.rglob("*")]:
        p.chmod(0o555 if p.is_dir() else 0o444)
    for name in ("work", "tmp"):
        path = root / name
        path.mkdir(mode=0o700)
        os.chown(path, uid, uid)


def regular(path, limit=1 << 20):
    try:
        st = path.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit or st.st_nlink != 1:
            raise InvalidProgram("expected a single regular output file")
        return path.read_bytes()
    except FileNotFoundError as e:
        raise InvalidProgram("missing output") from e


def run(root, uid, operation, seconds, timeout=None, **request):
    env = dict(
        OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", HOME="/work", LANG="C.UTF-8"
    )
    limit = seconds * 2 + 15
    with tempfile.TemporaryFile() as buf:
        try:
            proc = subprocess.run(
                [
                    sys.executable,
                    "-IBu",
                    str(HERE / "worker.py"),
                    str(root),
                    str(uid),
                    operation,
                    str(seconds),
                ],
                input=json.dumps(request).encode(),
                stdout=buf,
                stderr=subprocess.STDOUT,
                env=env,
                cwd="/",
                timeout=min(timeout, limit) if timeout is not None else limit,
                close_fds=True,
            )
        except subprocess.TimeoutExpired:
            if timeout is not None and timeout < limit:
                raise TimeoutError("session expired")
            if operation == "develop":
                return 1, "TimeoutError: development deadline exceeded"
            raise InvalidProgram("worker deadline exceeded")
        buf.seek(0)
        log = buf.read(12000).decode(errors="replace")
    if not log.startswith("ISOLATED\n"):
        raise SandboxError("worker could not enter the offline runtime")
    if proc.returncode and operation != "develop":
        raise InvalidProgram("program failed in isolated " + operation)
    return proc.returncode, log.partition("\n")[2]
