"""Linux-only inference worker. No submitted files are opened before lockdown."""
import ctypes
import errno
import os
from pathlib import Path
import resource
import socket
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from inference_worker import run

# Default deny. The only writable descriptors are the reply pipe and /dev/null.
ALLOWED = """
read write readv writev close lseek pread64 fstat newfstatat stat lstat fstatfs statfs statx
openat open access faccessat readlink readlinkat getcwd getdents64 fcntl dup dup2 dup3
brk mmap mprotect munmap mremap madvise futex sched_getaffinity sched_yield
rt_sigaction rt_sigprocmask rt_sigreturn sigaltstack clock_gettime clock_getres
gettimeofday time times getrusage uname getrandom getpid gettid getuid geteuid
getgid getegid getgroups arch_prctl getrlimit restart_syscall exit exit_group
"""


def lockdown(root):
    if sys.platform != "linux" or os.uname().machine != "x86_64" or os.geteuid() != 0:
        raise RuntimeError("linux-seccomp needs a privileged Linux x86-64 launcher")
    lib = ctypes.CDLL("libseccomp.so.2", use_errno=True)
    libc = ctypes.CDLL(None, use_errno=True)
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
    lib.seccomp_load.argtypes = lib.seccomp_release.argtypes = [ctypes.c_void_p]
    rules = lib.seccomp_init(0x50000 | errno.EPERM)  # SCMP_ACT_ERRNO
    if not rules:
        raise RuntimeError("seccomp unavailable")
    for name in ALLOWED.split():
        number = lib.seccomp_syscall_resolve_name(name.encode())
        if number < 0 or lib.seccomp_rule_add(rules, 0x7fff0000, number, 0):  # SCMP_ACT_ALLOW
            raise RuntimeError("cannot install seccomp rule")
    sys.path[:] = ["/stdlib", "/stdlib/lib-dynload"]
    sys.path_importer_cache.clear()
    os.closerange(3, os.sysconf("SC_OPEN_MAX"))
    os.chroot(root)
    os.chdir("/")
    for cap in range(64):
        if libc.prctl(24, cap, 0, 0, 0) and ctypes.get_errno() != errno.EINVAL:  # PR_CAPBSET_DROP
            raise RuntimeError("capability drop failed")
    if libc.prctl(38, 1, 0, 0, 0):  # PR_SET_NO_NEW_PRIVS
        raise RuntimeError("cannot prevent privilege gain")
    os.setgroups([])
    os.setresgid(65532, 65532, 65532)
    os.setresuid(65532, 65532, 65532)
    for which, value in ((resource.RLIMIT_CORE, 0), (resource.RLIMIT_FSIZE, 0),
                         (resource.RLIMIT_NOFILE, 128), (resource.RLIMIT_AS, 4 << 30)):
        resource.setrlimit(which, (value, value))
    if (os.getresuid() != (65532,) * 3 or os.getresgid() != (65532,) * 3 or os.getgroups()
            or libc.prctl(39, 0, 0, 0, 0) != 1 or lib.seccomp_load(rules)):
        raise RuntimeError("privilege or seccomp check failed")
    lib.seccomp_release(rules)
    if set(os.listdir("/")) != {"artifact", "stdlib"} or os.access("/", os.W_OK):
        raise RuntimeError("unexpected inference filesystem")
    try:
        socket.socket()
    except PermissionError:
        return
    raise RuntimeError("network isolation failed")


if __name__ == "__main__":
    jail, seed = sys.argv[1:]
    sys.argv[:] = ["worker"]
    lockdown(jail)
    run(Path("/artifact"), int(seed))
