"""One-way privilege drop before loading any agent source. Python 3.12, Linux x86_64."""

# The trusted scientific stack is preloaded before entering the jail.
# ruff: noqa: F401
import bisect
import collections
import contextlib
import copy
import ctypes
import ctypes.util
import dataclasses
import errno
import functools
import hashlib
import heapq
import io
import itertools
import json
import math
import os
import random
import re
import resource
import statistics
import struct
import sys
import traceback
import types
import typing
from collections import Counter, defaultdict
from pathlib import Path


def restrict(root, uid, gid, is_train):
    lib = ctypes.CDLL("libseccomp.so.2", use_errno=True)
    libc = ctypes.CDLL(None, use_errno=True)
    ptr = ctypes.c_void_p
    lib.seccomp_init.restype = ptr
    lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    lib.seccomp_rule_add.argtypes = [ptr, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
    lib.seccomp_load.argtypes = [ptr]
    lib.seccomp_release.argtypes = [ptr]
    rules = lib.seccomp_init(0x50000 | errno.EPERM)
    if not rules:
        raise RuntimeError("seccomp unavailable")
    allow = """read write readv writev close lseek pread64 fstat newfstatat stat lstat fstatfs statfs statx
             openat open access faccessat readlink readlinkat getcwd getdents64 fcntl dup dup2 dup3
             brk mmap mprotect munmap mremap madvise futex sched_getaffinity sched_yield
             rt_sigaction rt_sigprocmask rt_sigreturn sigaltstack clock_gettime clock_getres
             gettimeofday time times getrusage sysinfo uname getrandom getpid gettid getuid geteuid
             getgid getegid getgroups arch_prctl getrlimit prlimit64 restart_syscall exit exit_group"""
    for name in allow.split():
        nr = lib.seccomp_syscall_resolve_name(name.encode())
        if nr < 0 or lib.seccomp_rule_add(rules, 0x7FFF0000, nr, 0) != 0:
            raise RuntimeError(name)
    for n in (0, 1, 2):
        os.fstat(n)
    os.closerange(3, 1048576)
    os.chroot(root)
    os.chdir("/")
    # Set the caps bounding set to empty and prohibit privilege gain across exec.
    for cap in range(64):
        if libc.prctl(24, cap, 0, 0, 0) and ctypes.get_errno() != errno.EINVAL:
            raise RuntimeError("cap drop")
    if libc.prctl(38, 1, 0, 0, 0):
        raise RuntimeError("no_new_privs")
    os.setgroups([])
    os.setresgid(gid, gid, gid)
    os.setresuid(uid, uid, uid)
    for which, val in (
        (resource.RLIMIT_AS, (6 if is_train else 3) << 30),
        (resource.RLIMIT_CPU, 1800 if is_train else 2400),
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_FSIZE, 0),
        (resource.RLIMIT_NOFILE, 128),
    ):
        resource.setrlimit(which, (val, val))
    if os.geteuid() != uid or os.getegid() != gid or os.getgroups() or libc.prctl(39, 0, 0, 0, 0) != 1:
        raise RuntimeError("privilege check")
    if lib.seccomp_load(rules):
        raise RuntimeError("seccomp load")
    lib.seccomp_release(rules)
    try:
        __import__("socket").socket()
    except PermissionError:
        pass
    else:
        raise RuntimeError("socket check")
    if (
        os.access("/", os.W_OK)
        or os.path.exists("/root")
        or os.path.exists("/proc")
        or os.path.exists("/srv")
    ):
        raise RuntimeError("filesystem check")
    expected = {"stdlib", "site"} | ({"fit.jsonl"} if is_train else set())
    if set(os.listdir("/")) != expected or any(
        os.path.islink("/" + name) or os.access("/" + name, os.W_OK) for name in expected
    ):
        raise RuntimeError("unexpected sandbox contents or writable path")
    if is_train and not os.access("/fit.jsonl", os.R_OK):
        raise RuntimeError("missing read-only Fit input")


def main():
    mode, root, uid, gid = sys.argv[1:]
    if mode not in ("debug", "fit", "score"):
        raise ValueError("unknown mode")
    train = mode in ("debug", "fit")
    # Preload trusted numerical libraries. Submitted code is read only after lockdown.
    import socket

    import numpy
    import safetensors
    import scipy
    import scipy.linalg
    import scipy.optimize
    import scipy.sparse
    import scipy.spatial
    import scipy.special
    import sklearn
    import sklearn.ensemble
    import sklearn.linear_model
    import sklearn.neural_network
    import sklearn.preprocessing
    import torch
    import torch.nn
    import torch.optim

    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    if train:
        torch.optim.Adam([torch.nn.Parameter(torch.zeros(1))])
    for mod in tuple(sys.modules.values()):
        paths = getattr(mod, "__path__", None)
        if isinstance(paths, list):
            for i, path in enumerate(paths):
                if "/site-packages/" in path:
                    paths[i] = "/site/" + path.split("/site-packages/", 1)[1]
                elif "/lib/python3.12/" in path:
                    paths[i] = "/stdlib/" + path.split("/lib/python3.12/", 1)[1]
    src = sys.stdin.buffer
    out = sys.stdout.buffer
    sys.path[:] = ["/stdlib", "/stdlib/lib-dynload", "/site"]
    sys.path_importer_cache.clear()
    sys.argv[:] = ["worker"]
    if len(os.listdir("/proc/self/task")) != 1:
        raise RuntimeError("unexpected thread before lockdown")
    restrict(root, int(uid), int(gid), train)
    job = json.loads(src.readline())
    if mode == "debug":

        def load_model():
            source = job.get("model")
            if source is None:
                raise ValueError("Write model.py first")
            module = types.ModuleType("model")
            sys.modules[module.__name__] = module
            exec(compile(source, "model.py", "exec"), module.__dict__)
            return module

        scope = {"__name__": "__main__", "FIT_PATH": "/fit.jsonl", "load_model": load_model}
        exec(compile(job["code"], "fit_debug.py", "exec"), scope)
        return
    module = types.ModuleType("submission")
    sys.modules[module.__name__] = module
    sys.stdout = io.StringIO()
    exec(compile(job["code"], "model.py", "exec"), module.__dict__)
    if train:
        weights, count = module.fit("/fit.jsonl", job["seed"])
        out.write(json.dumps([weights, count], allow_nan=False, separators=(",", ":")).encode())
        out.flush()
        return
    model = None
    prefix = ""
    fmt = struct.Struct("<257d")
    # No current answer enters the child. Only after the distribution for one
    # byte returns can the controller provide that byte for the next step.
    out.write(b"OK")
    out.flush()
    while True:
        op = src.read(1)
        if not op:
            break
        if op == b"N":
            model = module.Model(dict(job["config"]), job["weights"])
            prefix = ""
            out.write(b"N")
        elif op == b"P":
            size = int.from_bytes(src.read(4), "little")
            prefix += src.read(size).decode("utf-8")
            prior = b""
            dist = model.predict_next(prefix, prior)
            evt = model.event()
            if evt is not None and (
                not isinstance(evt, (list, tuple)) or not all(isinstance(x, str) for x in evt)
            ):
                raise ValueError("event")
            meta = json.dumps(evt, allow_nan=False, separators=(",", ":")).encode()
            out.write(len(meta).to_bytes(4, "little") + meta + fmt.pack(*dist))
        elif op == b"B":
            prior += src.read(1)
            dist = model.predict_next(prefix, prior)
            out.write(fmt.pack(*dist))
        else:
            raise ValueError("op")
        out.flush()


if __name__ == "__main__":
    main()
