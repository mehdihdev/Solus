"""SOLUSDEV-330 fix lane C3a (containment review round 2, findings 4 and 1): every caged child's
filter refuses an open that empties a file it may only read (`O_TRUNC` with the access mode
`O_RDONLY`; Landlock below ABI 3 governs no truncation by open), answers `openat2` ENOSYS (its
flags sit behind a pointer the filter cannot read) and refuses five ioctl commands that change a
file's inode flags, its version or its verity through a read-only descriptor.

C4a (review round 3, findings 1, 2, 3, 7 and 11): an open with `O_TRUNC` passes only with the
access mode `O_WRONLY` or `O_RDWR` (mode 3 opens with neither right, so Landlock below ABI 3 let
it empty a read-only file); ext4's own SETVERSION and MIGRATE, btrfs's subvolume commands and
`fallocate` (the call and its five ioctl spellings) answer EPERM too. Since this file compares
with the program before C3a, its expectations hold both lanes' changes; the comparison with the
program before C4a alone is `test_child_cage_round3.py`.

The program is evaluated here by a classic-BPF machine; a real filter goes on only in a child a
test starts (the converter's cage and the look decoder's, each in its own process), and every
try it makes is harmless where the cage failed: files in the test's own temporary folder, an
ioctl whose argument is a null pointer."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from solus_api.livebench import child_cage as cg
from solus_api.livebench.recordings import converter as cv

_TCO_PID = 4242
_TCO_EPERM = 0x00050000 | errno.EPERM
_TCO_ENOSYS = 0x00050000 | errno.ENOSYS
_TCO_ALLOW = 0x7FFF0000
_TCO_MACHINES = ["aarch64", "x86_64"]
_TCO_SWITCHES = [(False, False), (True, False), (False, True), (True, True)]
_TCO_SWITCH_IDS = ["off", "no_exec", "no_meta", "both"]
_TCO_TIMEOUT_S = 60
# O_TRUNC 0o1000 and O_ACCMODE 3 on both machines (include/uapi/asm-generic/fcntl.h; arm64's
# and x86's fcntl.h take them from there); O_CREAT 0o100, O_NOFOLLOW (arm64) 0o100000, O_CLOEXEC
_TCO_TRUNC, _TCO_MODE = 0o1000, 0o3
# the kernel's numbers (arm64's generated unistd_64.h; x86's syscall_64.tbl); openat2 is unified
_TCO_OPENS = {
    "aarch64": {"openat": 56, "openat2": 437}, "x86_64": {"open": 2, "openat": 257, "openat2": 437},
}  # fmt: skip
_TCO_IOCTL = {"aarch64": 29, "x86_64": 16}
# FS_IOC_SETFLAGS, FS_IOC32_SETFLAGS, FS_IOC_FSSETXATTR, FS_IOC_SETVERSION, FS_IOC_ENABLE_VERITY;
# C4a (review round 3, findings 2 and 11): EXT4_IOC_SETVERSION, EXT4_IOC_MIGRATE (uapi ext4.h
# lines 14 and 21); btrfs's SNAP_CREATE, SUBVOL_CREATE, SNAP_DESTROY, SNAP_CREATE_V2,
# SUBVOL_CREATE_V2, SUBVOL_SETFLAGS, SET_RECEIVED_SUBVOL, SNAP_DESTROY_V2 (uapi btrfs.h)
_TCO_INODE_COMMANDS = (
    0x40086602, 0x40046602, 0x401C5820, 0x40087602, 0x40806685, 0x40086604, 0x6609, 0x50009401,
    0x5000940E, 0x5000940F, 0x50009417, 0x50009418, 0x4008941A, 0xC0C89425, 0x5000943F,
)  # fmt: skip
# C4a (finding 3): fallocate by ioctl: FS_IOC_RESVSP, UNRESVSP, RESVSP64, UNRESVSP64, ZERO_RANGE
# (include/linux/falloc.h lines 22 to 26: struct space_resv is 48 bytes on both machines)
_TCO_SPACE_COMMANDS = (0x40305828, 0x40305829, 0x4030582A, 0x4030582B, 0x40305839)
_TCO_REFUSED_COMMANDS = (*_TCO_INODE_COMMANDS, *_TCO_SPACE_COMMANDS)
_TCO_FALLOCATE = {"aarch64": 47, "x86_64": 285}
# their readers (FS_IOC_GETFLAGS, FS_IOC32_GETFLAGS, FS_IOC_FSGETXATTR, FS_IOC_GETVERSION) and a
# terminal's: still allowed
_TCO_READ_COMMANDS = (0x80086601, 0x80046601, 0x801C581F, 0x80087601, 0x5401, 0x541B)
_TCO_OWNER_COMMANDS = {"fcntl": (8, 10, 15), "ioctl": (0x8901, 0x8902)}
# flags an open passes with, and flags an open is refused with (each also with a high word set);
# C4a (findings 1 and 7): O_TRUNC passes with the access mode O_WRONLY or O_RDWR only: mode 3
# (neither read nor write rights) with O_TRUNC is refused now (C3a let it pass)
_TCO_PASSING = (0, os.O_CLOEXEC, 1, 2, 3, 3 | os.O_CLOEXEC, 1 | _TCO_TRUNC, 2 | _TCO_TRUNC,
                0o101 | _TCO_TRUNC, 0o102 | _TCO_TRUNC | os.O_CLOEXEC)  # fmt: skip
_TCO_REFUSED = (_TCO_TRUNC, _TCO_TRUNC | 0o100, _TCO_TRUNC | os.O_CLOEXEC | 0o100000,
                _TCO_TRUNC | 0o4000, 3 | _TCO_TRUNC,
                3 | _TCO_TRUNC | 0o100 | os.O_CLOEXEC)  # fmt: skip
# (instructions, sha256 of repr) for pid 4242 of the program at f0486534, before this lane
_TCO_BEFORE = {
    ("aarch64", False, False): (
        241, "01cb142c31e36d78ad06f2baa237b244c2382fa86874d768676b2748861dcc92"
    ),
    ("aarch64", True, False): (
        243, "d22d0db2227615e9d3d012bd7519702c5cdb7c4359c98043ac77e1e482012274"
    ),
    ("aarch64", False, True): (
        273, "ba9e4cea94064786169c2956fae7cc1360bec31e45de279104aafa10a8a337b9"
    ),
    ("aarch64", True, True): (
        275, "5c1b4ed297aadb8b843d7341cf7ea83b480dd1e257c73b3a3d3763dbe42f3f8d"
    ),
    ("x86_64", False, False): (
        255, "7d3c9e2da0ba1c193fed1bf44145fde1ccd467cfcb8712f73c7e1f7296e5b90e"
    ),
    ("x86_64", True, False): (
        257, "1f1b5b986db5b5c4985360c329b57bebdcc00aaa1f48ef17c7312989860809ae"
    ),
    ("x86_64", False, True): (
        299, "f3dba12fca9ca4f216878d74276387f95940a4d9793429cc8955d607f039d2e7"
    ),
    ("x86_64", True, True): (
        301, "d127a3916cd0871a7ba98e0df4f8e0596567c7284edd56da3fa643f7f4ff5068"
    ),
}  # fmt: skip
# (arg0, arg1, arg2) that reach every branch, the old ones and this lane's
_TCO_ARGS = (
    (0, 0, 0), (_TCO_PID, 0, 0), (3, 0, 0), ((1 << 32) | _TCO_PID, 0, 0), (0x00010000, 0, 0),
    (3, 1, 0), (3, 8, 0), (3, 10, 0), (3, 15, 0), (3, 0x8901, 0), (3, 0x8902, 0),
    *((3, command, 0) for command in (*_TCO_REFUSED_COMMANDS, *_TCO_READ_COMMANDS)),
    *((3, flags, 0) for flags in (*_TCO_PASSING, *_TCO_REFUSED)),
    *((-100 & 0xFFFFFFFF, 0, flags) for flags in (*_TCO_PASSING, *_TCO_REFUSED)),
    (3, _TCO_TRUNC, _TCO_TRUNC), (3, 0, (1 << 32) | _TCO_TRUNC), (3, (7 << 32) | _TCO_TRUNC, 1),
)  # fmt: skip
_TCO_TOP_NR = 512
Program = tuple[tuple[int, int, int, int], ...]


def _tco_verdict(
    program: Program, nr: int, arch: int, arg0: int = 0, arg1: int = 0, arg2: int = 0
) -> int:
    """The action a classic-BPF run of `program` answers for one `seccomp_data`."""
    data = {0: nr, 4: arch, 16: arg0 & 0xFFFFFFFF, 20: arg0 >> 32}
    data |= {24: arg1 & 0xFFFFFFFF, 28: arg1 >> 32, 32: arg2 & 0xFFFFFFFF, 36: arg2 >> 32}
    acc, pc = 0, 0
    while (step := program[pc])[0] != 0x06:
        code, jt, jf, k = step
        if code == 0x20:
            acc, pc = data[k], pc + 1
            continue
        hit = acc == k if code == 0x15 else bool(acc & k)
        pc += 1 + (jt if hit else jf)
    return program[pc][3]


def _tco_program(machine: str, switches: tuple[bool, bool]) -> Program:
    return cg.cage_program(machine, _TCO_PID, no_exec=switches[0], no_meta=switches[1])


def _tco_digest(program: Program) -> tuple[int, str]:
    return len(program), hashlib.sha256(repr(program).encode()).hexdigest()


def _tco_open(machine: str, name: str, flags: int, high: int = 0) -> tuple[int, ...]:
    """(nr, arg0, arg1, arg2) of `name` opening with `flags` (open: argument 1; openat: 2)."""
    nr = _TCO_OPENS[machine][name]
    word = (high << 32) | flags
    return (nr, 3, word, 0) if name == "open" else (nr, -100 & 0xFFFFFFFF, 0x1000, word)


# --- the program ------------------------------------------------------------------------------


@pytest.mark.parametrize("switches", _TCO_SWITCHES, ids=_TCO_SWITCH_IDS)
@pytest.mark.parametrize("machine", _TCO_MACHINES)
def test_a_read_only_open_that_truncates_answers_eperm_and_every_other_open_passes(
    machine: str, switches: tuple[bool, bool]
) -> None:
    program, audit = _tco_program(machine, switches), cg._CG_AUDIT[machine]
    for name in (n for n in _TCO_OPENS[machine] if n != "openat2"):
        for high in (0, 0xBEEF):
            for flags in _TCO_REFUSED:
                nr, *args = _tco_open(machine, name, flags, high)
                assert _tco_verdict(program, nr, audit, *args) == _TCO_EPERM, (name, flags)
            for flags in _TCO_PASSING:
                nr, *args = _tco_open(machine, name, flags, high)
                assert _tco_verdict(program, nr, audit, *args) == _TCO_ALLOW, (name, flags)
    openat = _TCO_OPENS[machine]["openat"]  # the flags are argument 2: argument 1 is a path
    assert _tco_verdict(program, openat, audit, 3, _TCO_TRUNC, 0) == _TCO_ALLOW


@pytest.mark.parametrize("switches", _TCO_SWITCHES, ids=_TCO_SWITCH_IDS)
@pytest.mark.parametrize("machine", _TCO_MACHINES)
def test_openat2_answers_enosys_whatever_its_arguments(
    machine: str, switches: tuple[bool, bool]
) -> None:
    program, audit = _tco_program(machine, switches), cg._CG_AUDIT[machine]
    for args in _TCO_ARGS:
        assert _tco_verdict(program, 437, audit, *args) == _TCO_ENOSYS, args


@pytest.mark.parametrize("switches", _TCO_SWITCHES, ids=_TCO_SWITCH_IDS)
@pytest.mark.parametrize("machine", _TCO_MACHINES)
def test_the_inode_ioctls_answer_eperm_and_their_readers_still_pass(
    machine: str, switches: tuple[bool, bool]
) -> None:
    program, audit = _tco_program(machine, switches), cg._CG_AUDIT[machine]
    ioctl = _TCO_IOCTL[machine]
    for command in _TCO_REFUSED_COMMANDS:
        for arg1 in (command, (0xBEEF << 32) | command):
            assert _tco_verdict(program, ioctl, audit, 3, arg1) == _TCO_EPERM, hex(command)
    for command in _TCO_READ_COMMANDS:
        assert _tco_verdict(program, ioctl, audit, 3, command) == _TCO_ALLOW, hex(command)


def test_the_tables_hold_exactly_these_numbers() -> None:
    assert dict(cg._CG_ARG1_REFUSED) == {
        "fcntl": _TCO_OWNER_COMMANDS["fcntl"],
        "ioctl": (*_TCO_OWNER_COMMANDS["ioctl"], *_TCO_REFUSED_COMMANDS),
    }
    assert "fallocate" in cg._CG_REFUSED_NAMES
    assert {m: t["fallocate"] for m, t in cg._CG_SYSCALLS.items()} == _TCO_FALLOCATE
    assert {m: dict(t) for m, t in cg._CG_OPEN_SYSCALLS.items()} == _TCO_OPENS
    assert (cg._CG_O_TRUNC, cg._CG_O_WRONLY, cg._CG_O_RDWR) == (_TCO_TRUNC, 1, 2)
    assert (os.O_TRUNC, os.O_WRONLY, os.O_RDWR) == (_TCO_TRUNC, 1, 2)  # this machine's own
    assert os.O_ACCMODE == _TCO_MODE


def _tco_before(machine: str, switches: tuple[bool, bool], mp: pytest.MonkeyPatch) -> Program:
    """The program before this lane, rebuilt by taking its additions out (pinned by digest):
    C4a's `fallocate` too."""
    with mp.context() as patch:
        refused = tuple(n for n in cg._CG_REFUSED_NAMES if n != "fallocate")
        patch.setattr(cg, "_CG_REFUSED_NAMES", refused)
        patch.setattr(cg, "_CG_ARG1_REFUSED", _TCO_OWNER_COMMANDS)
        patch.setattr(cg, "_CG_OPEN_SYSCALLS", {m: {} for m in _TCO_MACHINES})
        program = _tco_program(machine, switches)
    assert _tco_digest(program) == _TCO_BEFORE[(machine, *switches)]
    return program


def _tco_expected(machine: str, nr: int, args: tuple[int, int, int]) -> int | None:
    """The verdict this lane gives a case on `machine`'s own architecture, None: unchanged."""
    opens, (_, arg1, arg2) = _TCO_OPENS[machine], args
    flags = {opens["openat"]: arg2, opens.get("open", -1): arg1}.get(nr)
    if nr == opens["openat2"]:
        return _TCO_ENOSYS
    if flags is not None and flags & _TCO_TRUNC and flags & _TCO_MODE in (0, _TCO_MODE):
        return _TCO_EPERM  # C4a: access mode 3 as well as 0
    refused = nr == _TCO_IOCTL[machine] and arg1 & 0xFFFFFFFF in _TCO_REFUSED_COMMANDS
    return _TCO_EPERM if refused or nr == _TCO_FALLOCATE[machine] else None


@pytest.mark.parametrize("switches", _TCO_SWITCHES, ids=_TCO_SWITCH_IDS)
@pytest.mark.parametrize("machine", _TCO_MACHINES)
def test_since_the_lane_only_these_verdicts_changed(
    machine: str, switches: tuple[bool, bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verdict by verdict against the program before: every number below 512 under both
    architectures (and x32 on x86_64), with arguments that reach every branch."""
    before = _tco_before(machine, switches, monkeypatch)
    program, audit = _tco_program(machine, switches), cg._CG_AUDIT[machine]
    numbers = [*range(_TCO_TOP_NR), *((nr | 0x40000000) for nr in (0, 2, 59, 257, 437))]
    for nr in numbers:
        for arch in cg._CG_AUDIT.values():
            for args in _TCO_ARGS:
                now, then = (
                    _tco_verdict(program, nr, arch, *args),
                    _tco_verdict(before, nr, arch, *args),
                )
                want = _tco_expected(machine, nr, args) if arch == audit else None
                assert now == (then if want is None else want), (nr, hex(arch), args)


# --- a real filter, in a child the test starts ---------------------------------------------------

# Every try is harmless where the cage failed: files in the test's temporary folder; an ioctl
# whose argument is a null pointer (EFAULT, ENOTTY or EOPNOTSUPP when it reaches the kernel); an
# openat2 that opens for reading. Everything the child needs is imported before its cage.
_TCO_PROBE = """
import ctypes, json, os, sys
from pathlib import Path
which, kept, work = sys.argv[1], sys.argv[2], os.getcwd()
mine, other = os.path.join(work, "mine"), os.path.join(work, "other")
if which == "converter":
    from solus_api.livebench.recordings import convert_cage as ck
    code = ck.confine_converter(Path(kept), Path(sys.argv[3]))
    caged = code is None
else:
    from solus_api.livebench.looks import decode_child as dc
    caged = (dc._dc_confine(sys.argv[3], work, None) or 0) >= 1
libc = ctypes.CDLL(None, use_errno=True)
libc.ioctl.argtypes = (ctypes.c_int, ctypes.c_ulong, ctypes.c_void_p)
def tried(attempt):
    try:
        attempt()
    except OSError as exc:
        return exc.errno
    return 0
def opened(path, flags):
    os.close(os.open(path, flags))
def openat2(path):
    how = (ctypes.c_uint64 * 3)(0, 0, 0)
    fd = libc.syscall(ctypes.c_long(437), ctypes.c_long(-100), ctypes.c_char_p(path.encode()),
                      ctypes.byref(how), ctypes.c_long(24))
    if fd < 0:
        raise OSError(ctypes.get_errno(), "openat2")
    os.close(fd)
def ioctl(command):
    fd = os.open(mine, os.O_RDONLY)
    try:
        if libc.ioctl(fd, command, None) < 0:
            raise OSError(ctypes.get_errno(), "ioctl")
    finally:
        os.close(fd)
with open(mine, "wb") as made:
    made.write(b"mine")
with open(other, "wb") as made:
    made.write(b"other")
report = {
    "caged": caged,
    "ro_trunc_kept": tried(lambda: opened(kept, os.O_RDONLY | os.O_TRUNC)),
    "ro_trunc_work": tried(lambda: opened(other, os.O_RDONLY | os.O_TRUNC | os.O_CLOEXEC)),
    "read_kept": tried(lambda: opened(kept, os.O_RDONLY)),
    "write_trunc_work": tried(lambda: opened(mine, os.O_WRONLY | os.O_TRUNC)),
    "openat2": tried(lambda: openat2(kept)),
    "ioctls": [tried(lambda c=c: ioctl(c)) for c in json.loads(sys.argv[4])],
    "getflags": tried(lambda: ioctl(0x80086601)),
    "sizes": [os.stat(mine).st_size, os.stat(other).st_size],
}
print(json.dumps(report))
"""
_TCO_CAGED = pytest.mark.skipif(
    sys.platform != "linux" or os.geteuid() == 0 or cg.cage_landlock_abi() < 1,
    reason="the cage needs Linux with seccomp and Landlock and a user that is not root",
)
_TCO_KEPT = b"0123456789abcdef" * 4


def _tco_caged_child(base: Path, which: str) -> dict[str, Any]:
    """The cage `which` puts on, then the tries; the read-only file `kept` beside it."""
    work, out, beside = base / "w.work", base / "w.out", base / "bin"
    for place in (work, out, beside):
        place.mkdir(mode=0o700)
    kept = beside / "kept.mcap"
    kept.write_bytes(_TCO_KEPT)
    third = str(out) if which == "converter" else str(beside / "stand-in")
    argv = [sys.executable, "-I", "-c", _TCO_PROBE, which, str(kept), third,
            json.dumps(_TCO_REFUSED_COMMANDS)]  # fmt: skip
    done = subprocess.run(
        argv, cwd=work, env=cv._cv_env(work), stdin=subprocess.DEVNULL, capture_output=True,
        timeout=_TCO_TIMEOUT_S, check=True,
    )  # fmt: skip
    assert kept.read_bytes() == _TCO_KEPT  # the read-only file keeps its bytes
    report: dict[str, Any] = json.loads(done.stdout)
    return report


@_TCO_CAGED
@pytest.mark.parametrize("which", ["converter", "decoder"])
def test_a_caged_child_cannot_empty_a_file_by_a_read_only_open(tmp_path: Path, which: str) -> None:
    """EPERM is the filter's answer (Landlock's would be EACCES, and in the work folder Landlock
    lets truncation through): so this proves the filter, whatever this machine's ABI."""
    report = _tco_caged_child(tmp_path, which)
    assert report["caged"] is True
    assert (report["ro_trunc_kept"], report["ro_trunc_work"]) == (errno.EPERM, errno.EPERM)
    assert (report["read_kept"], report["write_trunc_work"]) == (0, 0)
    assert report["sizes"] == [0, len(b"other")]  # the write-truncate emptied its own file only
    assert report["openat2"] == errno.ENOSYS


@_TCO_CAGED
@pytest.mark.parametrize("which", ["converter", "decoder"])
def test_a_caged_child_cannot_change_inode_flags_through_a_read_only_descriptor(
    tmp_path: Path, which: str
) -> None:
    report = _tco_caged_child(tmp_path, which)
    assert report["caged"] is True
    assert report["ioctls"] == [errno.EPERM] * len(_TCO_REFUSED_COMMANDS)
    assert report["getflags"] != errno.EPERM  # reading them still reaches the kernel
