"""SOLUSDEV-330 P6-27 (P6C spec 1.1): the cage a media child puts itself in before it touches a
byte from outside.

Moved from the look decoder's child (a test holds each program's digest), for every child that
parses untrusted media. It knows no binary and no format; the child decides what it may read
and write. Four parts: (1) a seccomp deny-list filter, installed with `NO_NEW_PRIVS`, in two
groups: refused always (no socket, no new process, no ptrace, no io_uring, no pidfd, namespace,
mount or mount-table, module, keyring, System V IPC, memfd, inotify, fanotify or `fallocate`
call) and self only (`kill`, `prlimit64`, `sched_set*` and the like reach the child's own pid,
baked in, or 0); by argument, always: an open that truncates without a write mode (access mode 0
or 3), an `fcntl` or `ioctl` command that sets an owner to signal, a file's inode flags, version
or verity, a btrfs subvolume, or allocates as `fallocate` does; `openat2` (and `clone3`) ENOSYS;
another architecture and an x32 call kill the process; (2) Landlock: the path-beneath rules the
child names, the TCP ports and, from ABI 6, the scopes; (3) whether the process is privileged
(root or any capability held), read from its own status; stdlib only, so a child imports nothing
more."""

from __future__ import annotations

import contextlib
import ctypes
import errno
import os
import stat
import struct
import sys
from collections.abc import Callable, Sequence
from ctypes import c_int32, c_long, c_uint8, c_uint16, c_uint32, c_uint64, c_ulong
from types import MappingProxyType
from typing import Final

# refused always (EPERM); a name a machine's table lacks is left out of that machine's program
_CG_REFUSED_NAMES: Final = (
    "socket", "socketpair", "bind", "listen", "accept", "accept4", "connect", "sendto", "sendmsg",
    "sendmmsg", "recvfrom", "recvmsg", "recvmmsg", "ptrace", "process_vm_readv",
    "process_vm_writev", "io_uring_setup", "io_uring_enter", "io_uring_register", "fork", "vfork",
    "pidfd_open", "pidfd_getfd", "pidfd_send_signal", "tkill", "kcmp", "process_madvise",
    "process_mrelease", "perf_event_open", "bpf", "userfaultfd", "keyctl", "add_key",
    "request_key", "unshare", "setns", "mount", "umount2", "pivot_root", "chroot",
    "open_by_handle_at", "name_to_handle_at", "execveat", "setpriority", "ioprio_set",
    "migrate_pages", "move_pages", "shmget", "shmat", "shmctl", "msgget", "msgsnd", "msgrcv",
    "msgctl", "semget", "semop", "semctl", "semtimedop", "mq_open", "mq_unlink", "fsopen",
    "fsconfig", "fsmount", "fspick", "move_mount", "open_tree", "mount_setattr", "kexec_load",
    "kexec_file_load", "init_module", "finit_module", "delete_module", "memfd_secret",
    "personality", "modify_ldt", "iopl", "ioperm",
    # a memfd's pages are not counted by RLIMIT_AS; a watch names entries of a folder the child
    # cannot list; the mount table is past Landlock's refusal of /proc/self/mountinfo
    "memfd_create", "inotify_init", "inotify_init1", "inotify_add_watch", "fanotify_init",
    "fanotify_mark", "statmount", "listmount", "open_tree_attr", "listns",
    "fallocate",  # with KEEP_SIZE it takes disk past the file size limit; no decode needs it
)  # fmt: skip
# allowed only when the low word of argument 0 is 0 or the child's own pid, else EPERM
_CG_SELF_NAMES: Final = (
    "prlimit64", "sched_setscheduler", "sched_setparam", "sched_setattr", "sched_setaffinity",
    "kill", "tgkill", "rt_sigqueueinfo", "rt_tgsigqueueinfo",
)  # fmt: skip
# libseccomp's numbers (a test compares them) and the kernel header's (test_child_cage_numbers)
_CG_SYSCALLS: Final = MappingProxyType({
    "aarch64": MappingProxyType({
        "socket": 198, "socketpair": 199, "bind": 200, "listen": 201, "accept": 202,
        "connect": 203, "sendto": 206, "recvfrom": 207, "sendmsg": 211, "recvmsg": 212,
        "accept4": 242, "recvmmsg": 243, "sendmmsg": 269, "ptrace": 117,
        "process_vm_readv": 270, "process_vm_writev": 271, "io_uring_setup": 425,
        "io_uring_enter": 426, "io_uring_register": 427, "clone": 220, "clone3": 435,
        "pidfd_open": 434, "pidfd_getfd": 438, "pidfd_send_signal": 424, "tkill": 130,
        "kcmp": 272, "process_madvise": 440, "process_mrelease": 448, "perf_event_open": 241,
        "bpf": 280, "userfaultfd": 282, "keyctl": 219, "add_key": 217, "request_key": 218,
        "unshare": 97, "setns": 268, "mount": 40, "umount2": 39, "pivot_root": 41, "chroot": 51,
        "open_by_handle_at": 265, "name_to_handle_at": 264, "execveat": 281, "setpriority": 140,
        "ioprio_set": 30, "migrate_pages": 238, "move_pages": 239, "shmget": 194, "shmat": 196,
        "shmctl": 195, "msgget": 186, "msgsnd": 189, "msgrcv": 188, "msgctl": 187, "semget": 190,
        "semop": 193, "semctl": 191, "semtimedop": 192, "mq_open": 180, "mq_unlink": 181,
        "fsopen": 430, "fsconfig": 431, "fsmount": 432, "fspick": 433, "move_mount": 429,
        "open_tree": 428, "mount_setattr": 442, "kexec_load": 104, "kexec_file_load": 294,
        "init_module": 105, "finit_module": 273, "delete_module": 106, "memfd_secret": 447,
        "personality": 92, "prlimit64": 261, "sched_setscheduler": 119, "sched_setparam": 118,
        "sched_setattr": 274, "sched_setaffinity": 122, "kill": 129, "tgkill": 131,
        "rt_sigqueueinfo": 138, "rt_tgsigqueueinfo": 240, "fcntl": 25, "ioctl": 29,
        "memfd_create": 279, "inotify_init1": 26, "inotify_add_watch": 27, "fanotify_init": 262,
        "fanotify_mark": 263, "statmount": 457, "listmount": 458, "open_tree_attr": 467,
        "listns": 470, "fallocate": 47,
    }),
    "x86_64": MappingProxyType({
        "socket": 41, "connect": 42, "accept": 43, "sendto": 44, "recvfrom": 45, "sendmsg": 46,
        "recvmsg": 47, "bind": 49, "listen": 50, "socketpair": 53, "clone": 56, "fork": 57,
        "vfork": 58, "ptrace": 101, "accept4": 288, "recvmmsg": 299, "sendmmsg": 307,
        "process_vm_readv": 310, "process_vm_writev": 311, "io_uring_setup": 425,
        "io_uring_enter": 426, "io_uring_register": 427, "clone3": 435,
        "pidfd_open": 434, "pidfd_getfd": 438, "pidfd_send_signal": 424, "tkill": 200,
        "kcmp": 312, "process_madvise": 440, "process_mrelease": 448, "perf_event_open": 298,
        "bpf": 321, "userfaultfd": 323, "keyctl": 250, "add_key": 248, "request_key": 249,
        "unshare": 272, "setns": 308, "mount": 165, "umount2": 166, "pivot_root": 155,
        "chroot": 161, "open_by_handle_at": 304, "name_to_handle_at": 303, "execveat": 322,
        "setpriority": 141, "ioprio_set": 251, "migrate_pages": 256, "move_pages": 279,
        "shmget": 29, "shmat": 30, "shmctl": 31, "msgget": 68, "msgsnd": 69, "msgrcv": 70,
        "msgctl": 71, "semget": 64, "semop": 65, "semctl": 66, "semtimedop": 220, "mq_open": 240,
        "mq_unlink": 241, "fsopen": 430, "fsconfig": 431, "fsmount": 432, "fspick": 433,
        "move_mount": 429, "open_tree": 428, "mount_setattr": 442, "kexec_load": 246,
        "kexec_file_load": 320, "init_module": 175, "finit_module": 313, "delete_module": 176,
        "memfd_secret": 447, "personality": 135, "modify_ldt": 154, "iopl": 172, "ioperm": 173,
        "prlimit64": 302, "sched_setscheduler": 144, "sched_setparam": 142, "sched_setattr": 314,
        "sched_setaffinity": 203, "kill": 62, "tgkill": 234, "rt_sigqueueinfo": 129,
        "rt_tgsigqueueinfo": 297, "fcntl": 72, "ioctl": 16, "memfd_create": 319,
        "inotify_init": 253, "inotify_init1": 294, "inotify_add_watch": 254, "fanotify_init": 300,
        "fanotify_mark": 301, "statmount": 457, "listmount": 458, "open_tree_attr": 467,
        "listns": 470, "fallocate": 285,
    }),
})  # fmt: skip
# libseccomp's numbers above but `statmount` 457, `listmount` 458, `open_tree_attr` 467 and
# `listns` 470 (lists namespaces): the kernel's unified ones (newer than that library). The two
# switched groups (EPERM), never merged into the table above: `no_exec` refuses `execve`
# (`execveat` is refused always); `no_meta` refuses what changes a file's size by path, mode,
# owner, extended attributes, inode flags or times, none of which Landlock governs (nor
# `truncate` below ABI 3). libseccomp's numbers but
# `setxattrat` 463, `removexattrat` 466 and `file_setattr` 469, the kernel's unified ones;
# aarch64 has no chmod, chown, lchown, utime, utimes, futimesat.
_CG_EXEC_SYSCALLS: Final = MappingProxyType({
    "aarch64": MappingProxyType({"execve": 221}), "x86_64": MappingProxyType({"execve": 59}),
})  # fmt: skip
_CG_META_SYSCALLS: Final = MappingProxyType({
    "aarch64": MappingProxyType({
        "truncate": 45, "fchmod": 52, "fchmodat": 53, "fchmodat2": 452, "fchown": 55,
        "fchownat": 54, "setxattr": 5, "lsetxattr": 6, "fsetxattr": 7, "removexattr": 14,
        "lremovexattr": 15, "fremovexattr": 16, "setxattrat": 463, "removexattrat": 466,
        "utimensat": 88, "file_setattr": 469,
    }),
    "x86_64": MappingProxyType({
        "truncate": 76, "chmod": 90, "fchmod": 91, "chown": 92, "fchown": 93, "lchown": 94,
        "fchownat": 260, "fchmodat": 268, "fchmodat2": 452, "setxattr": 188, "lsetxattr": 189,
        "fsetxattr": 190, "removexattr": 197, "lremovexattr": 198, "fremovexattr": 199,
        "setxattrat": 463, "removexattrat": 466, "utime": 132, "utimes": 235, "futimesat": 261,
        "utimensat": 280, "file_setattr": 469,
    }),
})  # fmt: skip
_CG_AUDIT: Final = MappingProxyType({"aarch64": 0xC00000B7, "x86_64": 0xC000003E})
# classic BPF: load word (absolute), jump if equal, jump if any bit set, return
_CG_LD, _CG_JEQ, _CG_JSET, _CG_RET = 0x20, 0x15, 0x45, 0x06
_CG_NR_AT, _CG_ARCH_AT, _CG_ARG0_AT = 0, 4, 16  # struct seccomp_data (low word of args[0])
_CG_ARG1_AT: Final = 24  # the low word of args[1]
_CG_ARG2_AT: Final = 32  # the low word of args[2]
# refused by its command (the low word of argument 1): one that gives a descriptor an owner the
# kernel then signals for the child, past the `kill` rule (F_SETOWN, F_SETSIG, F_SETOWN_EX;
# FIOSETOWN, SIOCSPGRP); one that changes a file's inode flags, version or verity through a
# descriptor open for reading, which Landlock governs on device files only (FS_IOC_SETFLAGS,
# FS_IOC32_SETFLAGS, FS_IOC_FSSETXATTR, FS_IOC_SETVERSION, FS_IOC_ENABLE_VERITY; ext4's own
# SETVERSION and MIGRATE; btrfs's SNAP_CREATE, SUBVOL_CREATE, SNAP_DESTROY, their V2s,
# SUBVOL_SETFLAGS, SET_RECEIVED_SUBVOL); `fallocate` by ioctl (RESVSP, UNRESVSP, their 64s,
# ZERO_RANGE). Every other command of these two calls passes.
_CG_ARG1_REFUSED: Final = MappingProxyType({
    "fcntl": (8, 10, 15),
    "ioctl": (
        0x8901, 0x8902, 0x40086602, 0x40046602, 0x401C5820, 0x40087602, 0x40806685, 0x40086604,
        0x6609, 0x50009401, 0x5000940E, 0x5000940F, 0x50009417, 0x50009418, 0x4008941A,
        0xC0C89425, 0x5000943F, 0x40305828, 0x40305829, 0x4030582A, 0x4030582B, 0x40305839,
    ),
})  # fmt: skip
# An open that empties a file the child may only read (Landlock below ABI 3 governs no
# truncation by open): O_TRUNC passes with the access mode O_WRONLY or O_RDWR only (mode 3 has
# neither right), in the low word of the flags (`open`'s argument 1, `openat`'s 2; the same
# values on both machines); every open without O_TRUNC passes. `openat2` answers ENOSYS: its
# flags sit behind a pointer.
_CG_OPEN_SYSCALLS: Final = MappingProxyType({
    "aarch64": MappingProxyType({"openat": 56, "openat2": 437}),
    "x86_64": MappingProxyType({"open": 2, "openat": 257, "openat2": 437}),
})  # fmt: skip
_CG_OPEN_FLAGS_AT: Final = MappingProxyType({"open": _CG_ARG1_AT, "openat": _CG_ARG2_AT})
_CG_O_TRUNC, _CG_O_WRONLY, _CG_O_RDWR = 0o1000, 0o1, 0o2
_CG_CAP_LINES: Final = ("CapInh:", "CapPrm:", "CapEff:", "CapAmb:")  # held; not the bounding set
_CG_KILL, _CG_ERRNO, _CG_ALLOW = 0x80000000, 0x00050000, 0x7FFF0000
_CG_X32_BIT, _CG_CLONE_THREAD = 0x40000000, 0x00010000
_CG_NO_NEW_PRIVS, _CG_SET_SECCOMP, _CG_MODE_FILTER = 38, 22, 2
_CG_LL_CREATE, _CG_LL_ADD, _CG_LL_RESTRICT, _CG_LL_VERSION, _CG_LL_BENEATH = 444, 445, 446, 1, 1
CAGE_EXEC, CAGE_WRITE, CAGE_READ, CAGE_READ_DIR, CAGE_MAKE_REG = 1, 2, 4, 8, 1 << 8
CAGE_REFER, CAGE_TRUNCATE, CAGE_IOCTL_DEV = 1 << 13, 1 << 14, 1 << 15
CAGE_REMOVE_FILE: Final = 1 << 5
_CG_FILE_RIGHTS: Final = CAGE_EXEC | CAGE_WRITE | CAGE_READ | CAGE_TRUNCATE | CAGE_IOCTL_DEV
_CG_TCP: Final = 0b11  # bind, connect (ABI 4)
_CG_SCOPES: Final = 0b11  # abstract unix sockets, signals (ABI 6)


class _CgInstr(ctypes.Structure):
    _fields_ = [("code", c_uint16), ("jt", c_uint8), ("jf", c_uint8), ("k", c_uint32)]


class _CgRuleset(ctypes.Structure):
    _fields_ = [("fs", c_uint64), ("net", c_uint64), ("scoped", c_uint64)]


class _CgBeneath(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("allowed", c_uint64), ("parent_fd", c_int32)]


def _cg_switched(machine: str, no_exec: bool, no_meta: bool) -> tuple[int, ...]:
    """The numbers the two switches refuse on `machine`: the exec group first, then metadata."""
    groups = ((_CG_EXEC_SYSCALLS, no_exec), (_CG_META_SYSCALLS, no_meta))
    return tuple(nr for table, on in groups if on for nr in table[machine].values())


def _cg_opens(machine: str, eperm: int, enosys: int) -> list[tuple[int, int, int, int]]:
    """`openat2` ENOSYS, then each open whose flags truncate in mode 0 or 3: EPERM. Exactly one
    of the two mode bits set is a write mode: bit 0, then bit 1 on each side."""
    nr, prog = _CG_OPEN_SYSCALLS[machine], []
    if "openat2" in nr:
        prog += [(_CG_JEQ, 0, 1, nr["openat2"]), (_CG_RET, 0, 0, enosys)]
    for name in (n for n in _CG_OPEN_FLAGS_AT if n in nr):  # no O_TRUNC, or mode 1 or 2: allow
        prog += [(_CG_JEQ, 0, 7, nr[name]), (_CG_LD, 0, 0, _CG_OPEN_FLAGS_AT[name])]
        prog += [(_CG_JSET, 0, 4, _CG_O_TRUNC), (_CG_JSET, 0, 1, _CG_O_WRONLY)]
        prog += [(_CG_JSET, 1, 2, _CG_O_RDWR), (_CG_JSET, 1, 0, _CG_O_RDWR)]
        prog += [(_CG_RET, 0, 0, eperm), (_CG_RET, 0, 0, _CG_ALLOW)]
    return prog


def cage_program(
    machine: str, pid: int, *, no_exec: bool, no_meta: bool
) -> tuple[tuple[int, int, int, int], ...]:
    """The filter for `machine` with the child's own `pid` baked in: another architecture (and an
    x32 call) kills the process. Jumps are relative to the next instruction. Each switch adds its
    group (EPERM) after the refused-always one; both off is the program as it was before them."""
    nr = _CG_SYSCALLS[machine]
    eperm, enosys = _CG_ERRNO | errno.EPERM, _CG_ERRNO | errno.ENOSYS
    prog = [(_CG_LD, 0, 0, _CG_ARCH_AT), (_CG_JEQ, 1, 0, _CG_AUDIT[machine])]
    prog += [(_CG_RET, 0, 0, _CG_KILL), (_CG_LD, 0, 0, _CG_NR_AT)]
    if machine == "x86_64":
        prog += [(_CG_JSET, 0, 1, _CG_X32_BIT), (_CG_RET, 0, 0, _CG_KILL)]
    for name in (n for n in _CG_REFUSED_NAMES if n in nr):
        prog += [(_CG_JEQ, 0, 1, nr[name]), (_CG_RET, 0, 0, eperm)]
    for number in _cg_switched(machine, no_exec, no_meta):
        prog += [(_CG_JEQ, 0, 1, number), (_CG_RET, 0, 0, eperm)]
    prog += [(_CG_JEQ, 0, 1, nr["clone3"]), (_CG_RET, 0, 0, enosys)]
    prog += _cg_opens(machine, eperm, enosys)
    for name in _CG_SELF_NAMES:  # arg 0 is 0 or this pid; the accumulator stays the number
        prog += [(_CG_JEQ, 0, 5, nr[name]), (_CG_LD, 0, 0, _CG_ARG0_AT), (_CG_JEQ, 2, 0, 0)]
        prog += [(_CG_JEQ, 1, 0, pid), (_CG_RET, 0, 0, eperm), (_CG_RET, 0, 0, _CG_ALLOW)]
    for name, commands in _CG_ARG1_REFUSED.items():  # a command that names an owner to signal
        last = len(commands)
        prog += [(_CG_JEQ, 0, last + 3, nr[name]), (_CG_LD, 0, 0, _CG_ARG1_AT)]
        prog += [(_CG_JEQ, last - at, 0, command) for at, command in enumerate(commands)]
        prog += [(_CG_RET, 0, 0, _CG_ALLOW), (_CG_RET, 0, 0, eperm)]
    prog += [(_CG_JEQ, 0, 4, nr["clone"]), (_CG_LD, 0, 0, _CG_ARG0_AT)]
    prog += [(_CG_JSET, 0, 1, _CG_CLONE_THREAD), (_CG_RET, 0, 0, _CG_ALLOW)]
    return (*prog, (_CG_RET, 0, 0, eperm), (_CG_RET, 0, 0, _CG_ALLOW))


def cage_seccomp(prctl: Callable[..., int], *, no_exec: bool, no_meta: bool) -> bool:
    """Whether `NO_NEW_PRIVS` and the filter installed (an unknown machine: no)."""
    machine = os.uname().machine
    if machine not in _CG_SYSCALLS:
        return False
    program = cage_program(machine, os.getpid(), no_exec=no_exec, no_meta=no_meta)  # same pid
    array = (_CgInstr * len(program))(*(_CgInstr(*i) for i in program))
    prog = ctypes.create_string_buffer(struct.pack("@HP", len(program), ctypes.addressof(array)))
    if prctl(_CG_NO_NEW_PRIVS, c_ulong(1), c_ulong(0), c_ulong(0), c_ulong(0)) != 0:
        return False
    where, mode = c_ulong(ctypes.addressof(prog)), c_ulong(_CG_MODE_FILTER)
    return prctl(_CG_SET_SECCOMP, mode, where, c_ulong(0), c_ulong(0)) == 0


def _cg_rule(libc: ctypes.CDLL, ruleset: int, path: str, access: int) -> None:
    """One path-beneath rule; a missing path makes none, which only refuses more (a descriptor a
    failure leaves open is O_CLOEXEC: the exec closes it)."""
    with contextlib.suppress(OSError):
        fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
        if not stat.S_ISDIR(os.fstat(fd).st_mode):
            access &= _CG_FILE_RIGHTS
        attr = _CgBeneath(access, fd)
        libc.syscall(c_long(_CG_LL_ADD), c_long(ruleset), c_long(_CG_LL_BENEATH),
                     ctypes.byref(attr), c_long(0))  # fmt: skip
        os.close(fd)


def cage_landlock(libc: ctypes.CDLL, rules: Sequence[tuple[str, int]]) -> int:
    """The Landlock ABI the ruleset was applied with, or 0 where the kernel offers none."""
    abi = int(libc.syscall(c_long(_CG_LL_CREATE), None, c_long(0), c_long(_CG_LL_VERSION)))
    if abi < 1:
        return 0
    fs = (1 << 13) - 1 | (CAGE_REFER if abi >= 2 else 0) | (CAGE_TRUNCATE if abi >= 3 else 0)
    fs |= CAGE_IOCTL_DEV if abi >= 5 else 0
    attr = _CgRuleset(fs, _CG_TCP if abi >= 4 else 0, _CG_SCOPES if abi >= 6 else 0)
    size = c_long(ctypes.sizeof(attr))
    ruleset = int(libc.syscall(c_long(_CG_LL_CREATE), ctypes.byref(attr), size, c_long(0)))
    if ruleset < 0:
        return 0
    try:
        for path, access in rules:
            _cg_rule(libc, ruleset, path, access & fs)
        restricted = libc.syscall(c_long(_CG_LL_RESTRICT), c_long(ruleset), c_long(0)) == 0
    finally:
        os.close(ruleset)
    return abi if restricted else 0


def cage_landlock_abi() -> int:
    """The Landlock ABI the kernel offers (asking has no effect), 0 on any error or off Linux."""
    if sys.platform != "linux":
        return 0
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        abi = int(libc.syscall(c_long(_CG_LL_CREATE), None, c_long(0), c_long(_CG_LL_VERSION)))
    except (AttributeError, OSError):
        return 0
    return max(abi, 0)


def cage_status() -> str:
    """This process's `/proc/self/status` ("" when it cannot be read: then it counts as root)."""
    with contextlib.suppress(OSError), open("/proc/self/status") as status:
        return status.read()
    return ""


def cage_privileged(euid: int, status: str) -> bool:
    """Root, or any capability held (inheritable, permitted, effective or ambient: each survives
    the exec); the bounding set is not held. A status that does not say so counts as held."""
    held = [line.split()[1:2] for line in status.splitlines() if line.startswith(_CG_CAP_LINES)]
    try:
        clear = len(held) == len(_CG_CAP_LINES) and not any(int(word[0], 16) for word in held)
    except (IndexError, ValueError):
        clear = False
    return euid == 0 or not clear
