"""SOLUSDEV-330 P6-27 (P6C spec 1.1, amendment G1): the shared cage of the media children.

The filter program is evaluated here without a process (a small classic-BPF machine); the one
case that installs a real filter starts a child process for it (argv only, its own timeout).
Nothing here installs a filter or a Landlock ruleset in the test runner: an in-process case hands
the module a fake `prctl` or a fake libc."""

import ctypes
import ctypes.util
import errno
import hashlib
import json
import os
import re
import struct
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest
from solus_api.livebench import child_cage as cg

_TCG_PID = 4242
_TCG_KILL = 0x80000000
_TCG_ERRNO = 0x00050000
_TCG_ALLOW = 0x7FFF0000
_TCG_THREAD = 0x00010000
_TCG_EPERM = _TCG_ERRNO | errno.EPERM
_TCG_AUDIT = {"aarch64": 0xC00000B7, "x86_64": 0xC000003E}
_TCG_TIMEOUT_S = 30
_TCG_LOADED = ("solus_api.core.db", "solus_api.core.config", "asyncpg", "httpx", "anthropic")
# The x86_64 numbers (arch/x86/entry/syscalls/syscall_64.tbl); aarch64 is checked against the
# installed asm-generic header when there is one.
_TCG_X86 = {
    "socket": 41, "connect": 42, "accept": 43, "sendto": 44, "recvfrom": 45, "sendmsg": 46,
    "recvmsg": 47, "bind": 49, "listen": 50, "socketpair": 53, "clone": 56, "fork": 57,
    "vfork": 58, "ptrace": 101, "accept4": 288, "recvmmsg": 299, "sendmmsg": 307,
    "process_vm_readv": 310, "process_vm_writev": 311, "io_uring_setup": 425,
    "io_uring_enter": 426, "io_uring_register": 427, "clone3": 435,
}  # fmt: skip
_TCG_HEADER = Path("/usr/include/asm-generic/unistd.h")
# B10 (b): the names the filter must refuse always, and those it allows on the child itself only
_TCG_REFUSED_B10 = (
    "pidfd_open", "pidfd_getfd", "pidfd_send_signal", "tkill", "kcmp", "process_madvise",
    "process_mrelease", "perf_event_open", "bpf", "userfaultfd", "keyctl", "add_key",
    "request_key", "unshare", "setns", "mount", "umount2", "pivot_root", "chroot",
    "open_by_handle_at", "name_to_handle_at", "execveat", "setpriority", "ioprio_set",
    "migrate_pages", "move_pages", "shmget", "shmat", "shmctl", "msgget", "msgsnd", "msgrcv",
    "msgctl", "semget", "semop", "semctl", "semtimedop", "mq_open", "mq_unlink", "fsopen",
    "fsconfig", "fsmount", "fspick", "move_mount", "open_tree", "mount_setattr", "kexec_load",
    "kexec_file_load", "init_module", "finit_module", "delete_module", "memfd_secret",
    "personality", "modify_ldt", "iopl", "ioperm",
    # C2 (findings 2, 3): memory outside RLIMIT_AS; watches and the mount table
    "memfd_create", "inotify_init", "inotify_init1", "inotify_add_watch", "fanotify_init",
    "fanotify_mark", "statmount", "listmount", "open_tree_attr", "listns",  # C2b: listns
)  # fmt: skip
_TCG_SELF_B10 = (
    "prlimit64", "sched_setscheduler", "sched_setparam", "sched_setattr", "sched_setaffinity",
    "kill", "tgkill", "rt_sigqueueinfo", "rt_tgsigqueueinfo",
)  # fmt: skip
_TCG_X86_ONLY = frozenset({"fork", "vfork", "modify_ldt", "iopl", "ioperm", "inotify_init"})
# the kernel's unified numbers in the main table, newer than libseccomp (and, for
# `open_tree_attr`, than the asm-generic header) installed here
_TCG_UNIFIED_BASE = {"statmount": 457, "listmount": 458, "open_tree_attr": 467, "listns": 470}
_TCG_ORDINARY = {"aarch64": (63, 64, 56, 222, 98, 221), "x86_64": (0, 1, 257, 9, 202, 59)}
_TCG_EXECVE = {"aarch64": 221, "x86_64": 59}
#: B11: the commands that give a descriptor an owner the kernel then signals (F_SETOWN 8,
#: F_SETSIG 10, F_SETOWN_EX 15; FIOSETOWN 0x8901, SIOCSPGRP 0x8902), and commands that stay allowed
#: (C3a added five inode ioctls to the refused ones: `test_child_cage_open.py` holds them)
_TCG_OWNER_COMMANDS = {"fcntl": (8, 10, 15), "ioctl": (0x8901, 0x8902)}
_TCG_PLAIN_COMMANDS = {"fcntl": (0, 1, 2, 3, 4, 9, 11, 16, 1030), "ioctl": (0x5401, 0x5452, 0x541B)}
_TCG_STATUS = (
    "Name:\tpython\nCapInh:\t{inh}\nCapPrm:\t{prm}\nCapEff:\t{eff}\n"
    "CapBnd:\t000001ffffffffff\nCapAmb:\t{amb}\n"
)
_TCG_NO_CAP = "0000000000000000"
# P6C 1.1: SHA-256 of `repr(program)` for pid 4242, both switches off, computed at 73c07ce2 and
# re-recorded by C2 (memfd, watch and mount-table calls refused always; the program at HEAD
# d77bb95d is compared verdict by verdict in `test_child_cage_newest.py`)
_TCG_GOLDEN = {
    "aarch64": (273, "d520ebb437c4346f982fd37832fa8ba1eefc63f0970476a9787c6d36d1192961"),
    "x86_64": (295, "829b5609b3f76cb43c1ce9dd6eb5563a7b8b4c8d718af4f889baa1e7d5de16b2"),
}  # C2b: `listns` refused always (e593cb3d compared verdict by verdict in the newest file); C3a:
# the truncating read-only open, `openat2` and five inode ioctls (test_child_cage_open.py); C4a:
# mode 3 with O_TRUNC, `fallocate` and fifteen ioctl commands (test_child_cage_round3.py)
# G1: the exec group and the metadata group (P6C 1.1's numbers; aarch64 has no chmod, chown,
# lchown, utime, utimes or futimesat)
_TCG_EXEC_TABLE = {"aarch64": {"execve": 221}, "x86_64": {"execve": 59}}
_TCG_META_TABLE = {
    "aarch64": {
        "truncate": 45, "fchmod": 52, "fchmodat": 53, "fchmodat2": 452, "fchown": 55,
        "fchownat": 54, "setxattr": 5, "lsetxattr": 6, "fsetxattr": 7, "removexattr": 14,
        "lremovexattr": 15, "fremovexattr": 16, "setxattrat": 463, "removexattrat": 466,
        "utimensat": 88, "file_setattr": 469,
    },
    "x86_64": {
        "truncate": 76, "chmod": 90, "fchmod": 91, "chown": 92, "fchown": 93, "lchown": 94,
        "fchownat": 260, "fchmodat": 268, "fchmodat2": 452, "setxattr": 188, "lsetxattr": 189,
        "fsetxattr": 190, "removexattr": 197, "lremovexattr": 198, "fremovexattr": 199,
        "setxattrat": 463, "removexattrat": 466, "utime": 132, "utimes": 235, "futimesat": 261,
        "utimensat": 280, "file_setattr": 469,
    },
}  # fmt: skip
# the kernel's unified numbers, newer than this machine's libseccomp and asm-generic header
_TCG_UNIFIED = {"setxattrat": 463, "removexattrat": 466, "file_setattr": 469}
_TCG_SWITCHES = [(False, False), (True, False), (False, True), (True, True)]
_TCG_SWITCH_IDS = ["off", "no_exec", "no_meta", "both"]


def _tcg_has_seccomp() -> bool:
    try:
        return "Seccomp:" in Path("/proc/self/status").read_text()
    except OSError:
        return False


def _tcg_has_landlock() -> bool:
    try:
        return "landlock" in Path("/sys/kernel/security/lsm").read_text()
    except OSError:
        return False


_TCG_SANDBOX = pytest.mark.skipif(
    sys.platform != "linux" or not _tcg_has_seccomp(), reason="no seccomp on this platform"
)


def _tcg_program(machine: str, no_exec: bool, no_meta: bool) -> tuple[tuple[int, ...], ...]:
    return cg.cage_program(machine, _TCG_PID, no_exec=no_exec, no_meta=no_meta)


def _tcg_eval(program: tuple[tuple[int, ...], ...], data: dict[int, int]) -> int:
    """A classic-BPF machine for the program's four opcodes: the action it answers."""
    acc, pc = 0, 0
    while True:
        code, jt, jf, k = program[pc]
        if code == 0x06:
            return k
        if code == 0x20:
            acc, pc = data[k], pc + 1
            continue
        hit = acc == k if code == 0x15 else bool(acc & k)
        pc += 1 + (jt if hit else jf)


def _tcg_verdict(
    machine: str,
    nr: int,
    arg0: int = 0,
    arch: int | None = None,
    arg1: int = 0,
    switches: tuple[bool, bool] = (False, False),
) -> int:
    """Each argument is split as `seccomp_data` holds it: `arg0`'s low word at 16 and its high
    word at 20, `arg1`'s at 24 and 28."""
    seen = _TCG_AUDIT[machine] if arch is None else arch
    data = {0: nr, 4: seen, 16: arg0 & 0xFFFFFFFF, 20: arg0 >> 32}
    data |= {24: arg1 & 0xFFFFFFFF, 28: arg1 >> 32, 32: 0, 36: 0}  # C3a: openat's flags, none
    return _tcg_eval(_tcg_program(machine, *switches), data)


# --- the program, moved from the decoder's tests: every switch leaves these verdicts alone -----


@pytest.mark.parametrize("switches", _TCG_SWITCHES, ids=_TCG_SWITCH_IDS)
@pytest.mark.parametrize("machine", ["aarch64", "x86_64"])
def test_no_command_gives_a_descriptor_an_owner_to_signal(
    machine: str, switches: tuple[bool, bool]
) -> None:
    """B11: `kill` is pinned to the child, so the kernel must not be made to signal for it: a
    descriptor's owner (and the signal sent to it) cannot be set, whatever the first argument
    and whatever sits above the command's low word; every other command still passes."""
    table = cg._CG_SYSCALLS[machine]
    for name, commands in _TCG_OWNER_COMMANDS.items():  # C3a: and five inode ioctls (their file)
        assert set(commands) <= set(cg._CG_ARG1_REFUSED[name]), name
    high = 0xBEEF << 32
    for name, commands in _TCG_OWNER_COMMANDS.items():
        for command in commands:
            for arg0 in (0, 3, _TCG_PID):
                for arg1 in (command, high | command):
                    seen = _tcg_verdict(machine, table[name], arg0, arg1=arg1, switches=switches)
                    assert seen == _TCG_EPERM, (name, command)
        for command in _TCG_PLAIN_COMMANDS[name]:
            seen = _tcg_verdict(machine, table[name], 3, arg1=command, switches=switches)
            assert seen == _TCG_ALLOW, (name, command)


@pytest.mark.parametrize(
    ("euid", "held", "privileged"),
    [(10001, {}, False), (0, {}, True), (10001, {"amb": "0000000000000400"}, True),
     (10001, {"inh": "0000000000000001"}, True), (10001, {"prm": "00000000a80425fb"}, True),
     (10001, {"eff": "0000000000000020"}, True)],
)  # fmt: skip
def test_a_child_that_is_root_or_holds_a_capability_is_privileged(
    euid: int, held: dict[str, str], privileged: bool
) -> None:
    """B11: an unprivileged uid can still hold capabilities (ambient or inherited), and they
    survive the exec. Any one held is refused as root is; the bounding set is not a held one."""
    words = {"inh": _TCG_NO_CAP, "prm": _TCG_NO_CAP, "eff": _TCG_NO_CAP, "amb": _TCG_NO_CAP}
    assert cg.cage_privileged(euid, _TCG_STATUS.format(**(words | held))) is privileged


@pytest.mark.parametrize("status", ["", "Name:\tpython\n", "CapEff:\tnot-hex\nCapPrm:\t0\n"])
def test_a_status_that_cannot_be_read_counts_as_privileged(status: str) -> None:
    assert cg.cage_privileged(10001, status) is True


@pytest.mark.skipif(sys.platform != "linux", reason="/proc/self/status is Linux's")
def test_the_status_is_this_process_s_own() -> None:
    status = cg.cage_status()
    assert all(line in status for line in ("CapInh:", "CapPrm:", "CapEff:", "CapAmb:"))


@pytest.mark.parametrize("switches", _TCG_SWITCHES, ids=_TCG_SWITCH_IDS)
@pytest.mark.parametrize("machine", ["aarch64", "x86_64"])
def test_every_refused_name_the_machine_has_answers_eperm(
    machine: str, switches: tuple[bool, bool]
) -> None:
    table = cg._CG_SYSCALLS[machine]
    names = {*cg._CG_REFUSED_NAMES, *_TCG_REFUSED_B10} & set(table)
    assert set(_TCG_REFUSED_B10) - _TCG_X86_ONLY <= names
    for name in names:
        for arg0 in (0, _TCG_PID):
            assert _tcg_verdict(machine, table[name], arg0, switches=switches) == _TCG_EPERM, name


@pytest.mark.parametrize("switches", _TCG_SWITCHES, ids=_TCG_SWITCH_IDS)
@pytest.mark.parametrize("machine", ["aarch64", "x86_64"])
def test_a_self_only_call_reaches_the_child_itself_only(
    machine: str, switches: tuple[bool, bool]
) -> None:
    table = cg._CG_SYSCALLS[machine]
    high = 0xDEAD << 32
    for name in _TCG_SELF_B10:
        for arg0 in (0, _TCG_PID, high, high | _TCG_PID):
            seen = _tcg_verdict(machine, table[name], arg0, switches=switches)
            assert seen == _TCG_ALLOW, (name, arg0)
        for arg0 in (_TCG_PID + 1, 1, 0xFFFFFFFF, high | (_TCG_PID + 1)):
            seen = _tcg_verdict(machine, table[name], arg0, switches=switches)
            assert seen == _TCG_EPERM, (name, arg0)


@pytest.mark.parametrize("machine", ["aarch64", "x86_64"])
def test_ordinary_calls_are_still_allowed(machine: str) -> None:
    assert set(_TCG_ORDINARY[machine]).isdisjoint(cg._CG_SYSCALLS[machine].values())
    for nr in _TCG_ORDINARY[machine]:
        for arg0 in (0, _TCG_PID + 1):
            assert _tcg_verdict(machine, nr, arg0) == _TCG_ALLOW, nr


@pytest.mark.parametrize("switches", _TCG_SWITCHES, ids=_TCG_SWITCH_IDS)
@pytest.mark.parametrize("machine", ["aarch64", "x86_64"])
def test_ordinary_calls_but_execve_are_allowed_whatever_the_switches(
    machine: str, switches: tuple[bool, bool]
) -> None:
    for nr in set(_TCG_ORDINARY[machine]) - {_TCG_EXECVE[machine]}:
        for arg0 in (0, _TCG_PID + 1):
            assert _tcg_verdict(machine, nr, arg0, switches=switches) == _TCG_ALLOW, nr


@pytest.mark.parametrize("switches", _TCG_SWITCHES, ids=_TCG_SWITCH_IDS)
@pytest.mark.parametrize("machine", ["aarch64", "x86_64"])
def test_the_program_is_bounded_and_every_jump_lands_inside_it(
    machine: str, switches: tuple[bool, bool]
) -> None:
    program = _tcg_program(machine, *switches)
    assert len(program) <= 4096
    assert program[-1] == (0x06, 0, 0, _TCG_ALLOW)
    for at, (code, jt, jf, _) in enumerate(program):
        if code in (0x15, 0x45):
            assert 0 <= jt <= 255 and 0 <= jf <= 255
            assert at + 1 + max(jt, jf) < len(program), at


def test_every_listed_name_is_in_both_tables_but_the_x86_64_only_ones() -> None:
    listed = {*cg._CG_REFUSED_NAMES, *cg._CG_SELF_NAMES, *cg._CG_ARG1_REFUSED}
    assert {*_TCG_REFUSED_B10, *_TCG_SELF_B10, *_TCG_OWNER_COMMANDS} <= listed
    assert set(cg._CG_SELF_NAMES).isdisjoint(cg._CG_REFUSED_NAMES)
    assert set(cg._CG_ARG1_REFUSED).isdisjoint({*cg._CG_REFUSED_NAMES, *cg._CG_SELF_NAMES})
    for name in listed:
        assert name in cg._CG_SYSCALLS["x86_64"], name
        assert (name in cg._CG_SYSCALLS["aarch64"]) is (name not in _TCG_X86_ONLY), name


def _tcg_resolver() -> Callable[[int, bytes], int]:
    found = ctypes.util.find_library("seccomp")
    if found is None:
        pytest.skip("libseccomp is not installed")
    resolve = ctypes.CDLL(found).seccomp_syscall_resolve_name_arch
    resolve.argtypes, resolve.restype = (ctypes.c_uint32, ctypes.c_char_p), ctypes.c_int
    return cast(Callable[[int, bytes], int], resolve)


def test_both_tables_are_libseccomp_s() -> None:
    resolve = _tcg_resolver()
    for machine, table in cg._CG_SYSCALLS.items():
        assert {n: table[n] for n in _TCG_UNIFIED_BASE} == _TCG_UNIFIED_BASE, machine
        for name, nr in table.items():
            if name not in _TCG_UNIFIED_BASE:
                assert resolve(_TCG_AUDIT[machine], name.encode()) == nr, (machine, name)
    for name in _TCG_X86_ONLY:
        assert resolve(_TCG_AUDIT["aarch64"], name.encode()) < 0, name


@pytest.mark.parametrize("switches", _TCG_SWITCHES, ids=_TCG_SWITCH_IDS)
@pytest.mark.parametrize("machine", ["aarch64", "x86_64"])
def test_a_clone_makes_a_thread_but_never_a_process(
    machine: str, switches: tuple[bool, bool]
) -> None:
    clone = cg._CG_SYSCALLS[machine]["clone"]
    seen = _tcg_verdict(machine, clone, _TCG_THREAD | 0x3D0F00, switches=switches)
    assert seen == _TCG_ALLOW
    assert _tcg_verdict(machine, clone, 0x01200011, switches=switches) == _TCG_EPERM
    clone3 = cg._CG_SYSCALLS[machine]["clone3"]
    assert _tcg_verdict(machine, clone3, switches=switches) == (_TCG_ERRNO | errno.ENOSYS)


@pytest.mark.parametrize(
    ("machine", "nr"),
    [("aarch64", 63), ("aarch64", 221), ("x86_64", 0), ("x86_64", 59)],
    ids=["read", "execve-aarch64", "read-x86", "execve-x86"],
)
def test_reads_and_the_one_exec_are_allowed(machine: str, nr: int) -> None:
    assert _tcg_verdict(machine, nr) == _TCG_ALLOW


@pytest.mark.parametrize("switches", _TCG_SWITCHES, ids=_TCG_SWITCH_IDS)
@pytest.mark.parametrize("machine", ["aarch64", "x86_64"])
def test_another_architecture_kills_the_process(machine: str, switches: tuple[bool, bool]) -> None:
    other = _TCG_AUDIT["x86_64" if machine == "aarch64" else "aarch64"]
    assert _tcg_verdict(machine, 63, arch=other, switches=switches) == _TCG_KILL
    assert _tcg_verdict(machine, 63, arch=0x40000003, switches=switches) == _TCG_KILL


@pytest.mark.parametrize("switches", _TCG_SWITCHES, ids=_TCG_SWITCH_IDS)
def test_an_x32_syscall_kills_the_process_on_x86_64(switches: tuple[bool, bool]) -> None:
    assert _tcg_verdict("x86_64", 0x40000000 | 41, switches=switches) == _TCG_KILL


def test_the_x86_64_table_keeps_the_kernel_s_numbers() -> None:
    assert _TCG_X86.items() <= cg._CG_SYSCALLS["x86_64"].items()


def _tcg_header_has(text: str, name: str, nr: int) -> bool:
    # a call with a 32-bit twin is numbered as `__NR3264_<name>` (fcntl, truncate are)
    return re.search(rf"^#define __NR(?:3264)?_{name}\s+{nr}$", text, re.MULTILINE) is not None


def test_the_aarch64_table_is_the_kernel_s() -> None:
    if not _TCG_HEADER.is_file():
        pytest.skip("no asm-generic/unistd.h installed here")
    text = _TCG_HEADER.read_text()
    for name, nr in cg._CG_SYSCALLS["aarch64"].items():
        if name not in _TCG_UNIFIED_BASE or f"__NR_{name} " in text:
            assert _tcg_header_has(text, name, nr), name
    assert {"fork", "vfork"}.isdisjoint(cg._CG_SYSCALLS["aarch64"])


def test_the_audit_arch_of_each_machine() -> None:
    assert dict(cg._CG_AUDIT) == _TCG_AUDIT


# --- G1: the two switches ----------------------------------------------------------------------


@pytest.mark.parametrize("machine", ["aarch64", "x86_64"])
def test_both_switches_off_is_the_decoder_s_program_unchanged(machine: str) -> None:
    """P6C 1.1: the golden digest of the decoder's program as it was before the move."""
    program = cg.cage_program(machine, _TCG_PID, no_exec=False, no_meta=False)
    size, digest = _TCG_GOLDEN[machine]
    assert len(program) == size
    assert hashlib.sha256(repr(program).encode()).hexdigest() == digest


@pytest.mark.parametrize("switches", _TCG_SWITCHES, ids=_TCG_SWITCH_IDS)
@pytest.mark.parametrize("machine", ["aarch64", "x86_64"])
def test_each_switch_refuses_its_own_group_only(machine: str, switches: tuple[bool, bool]) -> None:
    no_exec, no_meta = switches
    groups = ((_TCG_EXEC_TABLE[machine], no_exec), (_TCG_META_TABLE[machine], no_meta))
    for table, refused in groups:
        for name, nr in table.items():
            for arg0 in (0, _TCG_PID, 3):
                seen = _tcg_verdict(machine, nr, arg0, switches=switches)
                assert seen == (_TCG_EPERM if refused else _TCG_ALLOW), (name, refused)


@pytest.mark.parametrize("switches", _TCG_SWITCHES, ids=_TCG_SWITCH_IDS)
@pytest.mark.parametrize("machine", ["aarch64", "x86_64"])
def test_a_switch_adds_its_group_after_the_refused_group_and_before_clone3(
    machine: str, switches: tuple[bool, bool]
) -> None:
    """Exec first, then the metadata group, each one EPERM pair a name; the rest is the plain
    program, instruction for instruction."""
    plain = _tcg_program(machine, False, False)
    clone3 = plain.index((0x15, 0, 1, cg._CG_SYSCALLS[machine]["clone3"]))
    no_exec, no_meta = switches
    names = [*(_TCG_EXEC_TABLE[machine] if no_exec else {})]
    names += [*(_TCG_META_TABLE[machine] if no_meta else {})]
    table = _TCG_EXEC_TABLE[machine] | _TCG_META_TABLE[machine]
    added = tuple(p for n in names for p in ((0x15, 0, 1, table[n]), (0x06, 0, 0, _TCG_EPERM)))
    assert _tcg_program(machine, *switches) == (*plain[:clone3], *added, *plain[clone3:])


@pytest.mark.parametrize("machine", ["aarch64", "x86_64"])
def test_the_two_switch_tables_are_their_own(machine: str) -> None:
    exec_table, meta_table = cg._CG_EXEC_SYSCALLS[machine], cg._CG_META_SYSCALLS[machine]
    assert dict(exec_table) == _TCG_EXEC_TABLE[machine]
    assert dict(meta_table) == _TCG_META_TABLE[machine]
    base = cg._CG_SYSCALLS[machine]
    for one, other in ((exec_table, base), (meta_table, base), (exec_table, meta_table)):
        assert set(one).isdisjoint(other)
        assert set(one.values()).isdisjoint(other.values())
    assert set(cg._CG_EXEC_SYSCALLS) == set(cg._CG_META_SYSCALLS) == set(cg._CG_SYSCALLS)


def test_the_switch_tables_are_libseccomp_s_but_the_two_newest() -> None:
    resolve = _tcg_resolver()
    for machine in ("aarch64", "x86_64"):
        table = {**cg._CG_EXEC_SYSCALLS[machine], **cg._CG_META_SYSCALLS[machine]}
        assert {n: table[n] for n in _TCG_UNIFIED} == _TCG_UNIFIED, machine
        for name, nr in table.items():
            if name not in _TCG_UNIFIED:
                assert resolve(_TCG_AUDIT[machine], name.encode()) == nr, (machine, name)


def test_the_aarch64_switch_tables_are_the_kernel_s_but_the_two_newest() -> None:
    if not _TCG_HEADER.is_file():
        pytest.skip("no asm-generic/unistd.h installed here")
    text = _TCG_HEADER.read_text()
    table = {**cg._CG_EXEC_SYSCALLS["aarch64"], **cg._CG_META_SYSCALLS["aarch64"]}
    for name, nr in table.items():
        if name not in _TCG_UNIFIED:
            assert _tcg_header_has(text, name, nr), name


# --- the real filter, in a child process the test starts ----------------------------------------

# the tries are harmless even unfiltered: a mode and times set to their own values, an exec and a
# truncate of a path that does not exist
_TCG_PROBE = """
import ctypes, json, os, sys
from solus_api.livebench import child_cage as cg
folder, no_exec, no_meta = sys.argv[1], sys.argv[2] == "1", sys.argv[3] == "1"
mark = os.path.join(folder, "mark")
absent = os.path.join(folder, "absent")
mode, times = os.stat(mark).st_mode & 0o7777, os.stat(mark).st_mtime_ns
libc = ctypes.CDLL(None, use_errno=True)
installed = cg.cage_seccomp(libc.prctl, no_exec=no_exec, no_meta=no_meta)
def tried(attempt):
    try:
        attempt()
    except OSError as exc:
        return exc.errno
    return 0
def inotify():
    fd = libc.inotify_init1(0)
    if fd < 0:
        raise OSError(ctypes.get_errno(), "inotify_init1")
    os.close(fd)
print(json.dumps({
    "installed": installed,
    "chmod": tried(lambda: os.chmod(mark, mode)),
    "utime": tried(lambda: os.utime(mark, ns=(times, times))),
    "truncate": tried(lambda: os.truncate(absent, 0)),
    "execve": tried(lambda: os.execv(absent, [absent])),
    "memfd": tried(lambda: os.close(os.memfd_create("probe"))),
    "inotify": tried(inotify),
    "getpid": os.getpid() > 0,
}))
"""


def _tcg_probe(folder: Path, no_exec: bool, no_meta: bool) -> dict[str, object]:
    (folder / "mark").write_bytes(b"")
    done = subprocess.run(
        [sys.executable, "-I", "-c", _TCG_PROBE, str(folder), str(int(no_exec)),
         str(int(no_meta))],
        cwd=folder, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}, stdin=subprocess.DEVNULL,
        capture_output=True, timeout=_TCG_TIMEOUT_S, check=True,
    )  # fmt: skip
    return cast(dict[str, object], json.loads(done.stdout))


@_TCG_SANDBOX
@pytest.mark.parametrize("switches", _TCG_SWITCHES, ids=_TCG_SWITCH_IDS)
def test_a_real_filter_refuses_what_its_switches_name(
    tmp_path: Path, switches: tuple[bool, bool]
) -> None:
    no_exec, no_meta = switches
    report = _tcg_probe(tmp_path, no_exec, no_meta)
    meta = errno.EPERM if no_meta else 0
    assert report["installed"] is True and report["getpid"] is True
    assert (report["chmod"], report["utime"]) == (meta, meta)
    assert report["truncate"] == (errno.EPERM if no_meta else errno.ENOENT)
    assert report["execve"] == (errno.EPERM if no_exec else errno.ENOENT)
    assert (report["memfd"], report["inotify"]) == (errno.EPERM, errno.EPERM)  # C2: always


# --- the installer and Landlock, with fakes ----------------------------------------------------


class _TcgPrctl:
    """A fake `prctl`: answers each call in turn and keeps what the filter call pointed at."""

    def __init__(self, *answers: int) -> None:
        self.answers, self.length = list(answers), -1
        self.calls: list[int] = []

    def __call__(self, option: int, *args: ctypes.c_ulong) -> int:
        self.calls.append(option)
        if option == 22:  # PR_SET_SECCOMP: the sock_fprog's length, read while it is alive
            raw = ctypes.string_at(args[1].value, struct.calcsize("@HP"))
            self.length = struct.unpack("@HP", raw)[0]
        return self.answers.pop(0)


@pytest.mark.parametrize("switches", _TCG_SWITCHES, ids=_TCG_SWITCH_IDS)
def test_the_installer_sets_no_new_privs_then_the_switched_filter(
    switches: tuple[bool, bool],
) -> None:
    machine = os.uname().machine
    if machine not in cg._CG_SYSCALLS:
        pytest.skip("not a machine the cage knows")
    prctl = _TcgPrctl(0, 0)
    no_exec, no_meta = switches
    assert cg.cage_seccomp(prctl, no_exec=no_exec, no_meta=no_meta) is True
    assert prctl.calls == [38, 22]
    expected = cg.cage_program(machine, os.getpid(), no_exec=no_exec, no_meta=no_meta)
    assert prctl.length == len(expected)


def test_the_installer_stops_when_no_new_privs_is_refused() -> None:
    if os.uname().machine not in cg._CG_SYSCALLS:
        pytest.skip("not a machine the cage knows")
    prctl = _TcgPrctl(-1)
    assert cg.cage_seccomp(prctl, no_exec=True, no_meta=True) is False
    assert prctl.calls == [38]


def test_the_installer_refuses_a_machine_it_does_not_know(monkeypatch: pytest.MonkeyPatch) -> None:
    unknown = os.uname_result(("Linux", "h", "7", "v", "riscv64"))
    monkeypatch.setattr(os, "uname", lambda: unknown)
    prctl = _TcgPrctl()
    assert cg.cage_seccomp(prctl, no_exec=False, no_meta=False) is False
    assert prctl.calls == []


class _TcgLibc:
    """A fake libc for Landlock: the version, then a ruleset (a real descriptor the code closes),
    then the add and restrict calls, answered as told."""

    def __init__(self, abi: int, ruleset_ok: bool = True, restrict: int = 0) -> None:
        self.abi, self.ruleset_ok, self.restrict = abi, ruleset_ok, restrict
        self.added = 0

    def syscall(self, number: ctypes.c_long, *args: object) -> int:
        if number.value == 444:  # landlock_create_ruleset: the version, or a new ruleset
            if args[0] is None:
                return self.abi
            return os.open(os.devnull, os.O_RDONLY | os.O_CLOEXEC) if self.ruleset_ok else -1
        if number.value == 445:
            self.added += 1
            return 0
        return self.restrict


@pytest.mark.parametrize(
    ("abi", "ruleset_ok", "restrict", "applied"),
    [(0, True, 0, 0), (-1, True, 0, 0), (8, False, 0, 0), (8, True, -1, 0), (3, True, 0, 3)],
    ids=["no-landlock", "error", "ruleset-refused", "restrict-refused", "applied"],
)
def test_landlock_reports_the_abi_it_applied_with_or_zero(
    tmp_path: Path, abi: int, ruleset_ok: bool, restrict: int, applied: int
) -> None:
    libc = _TcgLibc(abi, ruleset_ok, restrict)
    rules = [(str(tmp_path), cg.CAGE_READ | cg.CAGE_READ_DIR), (str(tmp_path / "gone"), 1)]
    assert cg.cage_landlock(cast(ctypes.CDLL, libc), rules) == applied
    assert libc.added == (1 if applied else libc.added)


def test_the_landlock_abi_is_a_number_of_zero_or_more() -> None:
    abi = cg.cage_landlock_abi()
    assert isinstance(abi, int) and abi >= 0
    if sys.platform == "linux" and _tcg_has_landlock():
        assert abi >= 1


def test_the_landlock_abi_is_zero_off_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    assert cg.cage_landlock_abi() == 0


def test_the_access_rights_are_landlock_s() -> None:
    rights = (cg.CAGE_EXEC, cg.CAGE_WRITE, cg.CAGE_READ, cg.CAGE_READ_DIR, cg.CAGE_REMOVE_FILE)
    assert rights == (1, 2, 4, 8, 1 << 5)
    assert (cg.CAGE_MAKE_REG, cg.CAGE_REFER) == (1 << 8, 1 << 13)
    assert (cg.CAGE_TRUNCATE, cg.CAGE_IOCTL_DEV) == (1 << 14, 1 << 15)


def test_the_cage_s_import_loads_no_database_http_model_or_settings_module() -> None:
    probe = (
        "import json, sys\n"
        "import solus_api.livebench.child_cage\n"
        f"print(json.dumps([m for m in {_TCG_LOADED!r} if m in sys.modules]))\n"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-c", probe], capture_output=True, timeout=_TCG_TIMEOUT_S,
        check=True, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
    )  # fmt: skip
    assert json.loads(done.stdout) == []
