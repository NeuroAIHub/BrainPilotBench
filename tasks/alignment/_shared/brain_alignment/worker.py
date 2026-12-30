"""Single-purpose guest. Read the candidate only after dropping privileges."""

import ctypes as c
import errno
import json
import math
import os
import resource
import socket
import sys
import types
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from brain_alignment.contract import (
    LANGUAGE,
    VISION,
    WidthError,
    features,
    read,
    require,
)
from brain_alignment.lab import environment

DATA = Path("/data")


def lockdown(root, uid, seconds, op):
    require(
        0 < uid < 2**31 and os.geteuid() == 0 and 0 < seconds <= 600,
        "invalid worker identity or CPU limit",
    )
    require(len(os.listdir("/proc/self/task")) == 1, "worker must start single-threaded")
    lib = c.CDLL("libseccomp.so.2", use_errno=True)
    lib.seccomp_init.restype = c.c_void_p
    lib.seccomp_syscall_resolve_name.argtypes = [c.c_char_p]
    lib.seccomp_rule_add.argtypes = [c.c_void_p, c.c_uint32, c.c_int, c.c_uint]
    lib.seccomp_load.argtypes = [c.c_void_p]
    libc = c.CDLL(None, use_errno=True)
    ctx = lib.seccomp_init(0x00050000 | errno.EPERM)
    require(ctx, "seccomp unavailable")
    calls = """read write readv writev pread64 pwrite64 open openat close close_range stat lstat fstat
        newfstatat statx statfs fstatfs lseek access faccessat faccessat2 readlink readlinkat getdents64
        getcwd chdir fchdir mkdir mkdirat unlink unlinkat rename renameat renameat2 rmdir truncate
        ftruncate fsync fdatasync chmod fchmod umask dup dup2 dup3 fcntl ioctl mmap munmap mremap
        mprotect madvise brk arch_prctl set_tid_address set_robust_list rseq futex futex_waitv
        rt_sigaction rt_sigprocmask rt_sigreturn sigaltstack getpid gettid getppid getuid getgid
        geteuid getegid getgroups getrandom clock_gettime clock_nanosleep nanosleep gettimeofday
        time times sysinfo sched_getaffinity sched_yield getcpu uname getrusage getrlimit prlimit64
        poll ppoll select pselect6 fadvise64 exit exit_group restart_syscall"""
    for name in calls.split():
        nr = lib.seccomp_syscall_resolve_name(name.encode())
        if nr >= 0:
            require(lib.seccomp_rule_add(ctx, 0x7FFF0000, nr, 0) == 0, "seccomp rule failed")
    os.closerange(3, 1048576)
    os.chroot(root)
    os.chdir("/work")
    os.umask(0o077)
    sys.path[:] = ["/stdlib", "/stdlib/lib-dynload", "/work"]
    sys.argv[:] = ["worker"]
    for cap in range(64):
        if libc.prctl(24, cap, 0, 0, 0) and c.get_errno() != errno.EINVAL:
            raise OSError("cap drop")
    require(libc.prctl(38, 1, 0, 0, 0) == 0, "no_new_privs")
    os.setgroups([])
    os.setresgid(uid, uid, uid)
    os.setresuid(uid, uid, uid)
    for tag, n in [
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_CPU, seconds),
        (resource.RLIMIT_AS, 24 << 30),
        (resource.RLIMIT_FSIZE, 3 << 30 if op == "infer" else 64 << 20),
        (resource.RLIMIT_NOFILE, 256),
    ]:
        resource.setrlimit(tag, (n, n))
    require(
        os.geteuid() == uid and not os.getgroups() and lib.seccomp_load(ctx) == 0, "isolation failed"
    )
    try:
        socket.socket()
    except PermissionError:
        pass
    else:
        raise RuntimeError("network not isolated")
    require(
        set(os.listdir("/")) == {"data", "work", "tmp", "stdlib"}
        and not os.access(DATA, os.W_OK)
        and all(not os.access(p, os.W_OK) for p in DATA.iterdir()),
        "unexpected mounts",
    )
    print("ISOLATED", flush=True)


def module(source):
    obj = types.ModuleType("solution")
    sys.modules["solution"] = obj
    exec(compile(source, "solution.py", "exec"), obj.__dict__)
    return obj


def save(name, data):
    with open(name, "x") as f:
        json.dump(data, f, allow_nan=False, default=lambda v: v.item())


def validate(model, mod):
    meta = read(DATA / "model.json")
    if model in LANGUAGE:
        x = np.load(DATA / "states.npy", mmap_mode="r", allow_pickle=False)

        def load(n):
            return [np.ascontiguousarray(x[:n, j]) for j in range(x.shape[1])]

        sizes = [32, 7, 1]
    else:

        # Open each layer once. Reopening all 143 ResNet-50 files while the
        # preceding batch still holds its views exceeds the 256-descriptor limit.
        maps = [
            np.load(DATA / f"layer-{j}.npy", mmap_mode="r", allow_pickle=False)
            for j in range(len(meta["names"]))
        ]

        def load(n):
            return [layer[:n] for layer in maps]

        sizes = [8, 3, 1]
    require(callable(mod.reproduce) and callable(mod.represent), "both functions required")
    dims = None
    for size in sizes:
        layers = load(size)
        for layer in layers:
            layer.flags.writeable = False
        try:
            out = features(mod.represent(layers, meta.copy()), model, size, dims)
        except WidthError as e:
            save("check.json", {"width_error": e.width})
            return
        dims = {k: v.shape[1] for k, v in out.items()}
    save("check.json", dict(dims=dims, batches=sizes))


def infer(model, mod, rows):
    meta = read(DATA / "model.json")
    if model in LANGUAGE:
        x = np.load(DATA / "input.npy", mmap_mode="r", allow_pickle=False)

        def load(ix):
            return [np.ascontiguousarray(x[ix, j]) for j in range(x.shape[1])]

        bs = 32
    else:
        # Use bounded reads, even for archives larger than the address-space limit.
        shapes = meta.pop("shapes")
        width = sum(math.prod(s) for s in shapes)
        stream = open(DATA / "input.npy", "rb")
        version = np.lib.format.read_magic(stream)
        require(version in ((1, 0), (2, 0)), "unsupported array format")
        header = (
            np.lib.format.read_array_header_1_0
            if version == (1, 0)
            else np.lib.format.read_array_header_2_0
        )
        shape, fortran, dtype = header(stream)
        offset = stream.tell()
        require(shape == (rows, width) and not fortran and dtype == np.dtype("<f4"), "visual archive")

        def load(ix):
            x = np.empty((len(ix), width), dtype="<f4")
            for i, j in enumerate(ix):
                stream.seek(offset + int(j) * width * 4)
                require(stream.readinto(x[i]) == width * 4, "truncated archive")
            parts = []
            start = 0
            for shape in shapes:
                end = start + math.prod(shape)
                parts.append(np.ascontiguousarray(x[:, start:end].reshape(len(ix), *shape)))
                start = end
            return parts

        bs = 20

    def apply(ix):
        layers = load(ix)
        for layer in layers:
            layer.flags.writeable = False
        return features(mod.represent(layers, meta.copy()), model, len(ix), dims)

    dims = None
    for start in range(0, rows, bs):
        values = apply(np.arange(start, min(start + bs, rows)))
        dims = {k: v.shape[1] for k, v in values.items()}
        for k, v in values.items():
            with open(k + ".bin", "ab") as f:
                v.tofile(f)
    errors = {k: 0.0 for k in dims}
    for ix in [np.array([rows - 17, 1, rows // 2, bs + 7, rows - 1, bs - 1, 0]), np.array([bs + 1])]:
        for k, v in apply(ix).items():
            prev = np.memmap(k + ".bin", dtype="<f4", mode="r", shape=(rows, dims[k]))[ix].astype(float)
            err = np.linalg.norm(v - prev, axis=1) / np.maximum(np.linalg.norm(prev, axis=1), 1.0e-14)
            require(np.isfinite(err).all(), "invalid comparison")
            errors[k] = max(errors[k], float(err.max()))
    save("check.json", dict(dims=dims, relative=errors))


def main():
    root, uid, op, seconds = sys.argv[1:]
    # Load the numerical backend before restricting the module search path.
    np.linalg.solve(np.eye(2), np.ones(2))
    np.random.default_rng(0)
    lockdown(root, int(uid), int(seconds), op)
    request = json.load(sys.stdin)
    model = request["model"]
    if op == "probe":
        require(all(not os.path.exists(p) for p in request["peers"]), "visible peer")
        print(
            json.dumps(
                dict(
                    uid=os.geteuid(),
                    offline=True,
                    files=len(list(DATA.iterdir())),
                    denied=len(request["peers"]),
                )
            )
        )
    elif op == "develop":
        scope = environment(model, None if model in LANGUAGE else VISION[model][0])
        exec(compile(request["source"], "development.py", "exec"), dict(scope, __name__="__main__"))
    else:

        class Silent:
            def write(self, text):
                if text:
                    raise ValueError("stdout disabled for submissions")

            def flush(self):
                pass

        sys.stdout = Silent()
        mod = module(request["source"])
        if op == "check":
            validate(model, mod)
        elif op == "infer":
            infer(model, mod, request["rows"])
        elif op == "reproduce":
            answers = []
            for factor in [1.0, 0.9]:
                records = read(DATA / "records.json")
                for r in records:
                    r["raw"] *= factor
                answers.append(mod.reproduce(records))
            save("answer.json", answers)
        else:
            raise ValueError("unknown worker operation")


if __name__ == "__main__":
    main()
