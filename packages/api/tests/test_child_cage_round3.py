"""SOLUSDEV-330 fix lane C4a (containment review round 3, findings 1, 2, 3, 7 and 11): every caged
child's filter lets an open with `O_TRUNC` pass only with the access mode `O_WRONLY` or `O_RDWR`
(mode 3 opens with neither right, so Landlock below ABI 3 let it empty a file the child may only
read); `fallocate` answers EPERM always (with `FALLOC_FL_KEEP_SIZE` it took disk past the file
size limit), and so do its five ioctl spellings and the ext4 and btrfs commands that change a file
through a read-only descriptor (their table tests: `test_child_cage_open.py`).

The program is evaluated here by the classic-BPF machine of `test_child_cage_open.py`; a real
filter goes on only in a child a test starts and ends (the converter's cage and the look
decoder's), and every try it makes is harmless where the cage failed: files in the test's own
temporary folder, one MiB at most. Landlock ABI 1 and 2 are made to look so in the CHILD only:
its `ctypes.CDLL` answers the version query with the older number (the reviewers' probe)."""

from __future__ import annotations

import errno
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from solus_api.livebench import child_cage as cg
from solus_api.livebench.recordings import converter as cv
from test_child_cage_open import (
    _TCO_ARGS,
    _TCO_CAGED,
    _TCO_FALLOCATE,
    _TCO_IOCTL,
    _TCO_KEPT,
    _TCO_OPENS,
    _TCO_OWNER_COMMANDS,
    _TCO_REFUSED_COMMANDS,
    _TCO_SWITCH_IDS,
    _TCO_SWITCHES,
    _TCO_TIMEOUT_S,
    Program,
    _tco_digest,
    _tco_open,
    _tco_program,
    _tco_verdict,
)

_TC4_EPERM = 0x00050000 | errno.EPERM
_TC4_ENOSYS = 0x00050000 | errno.ENOSYS
_TC4_ALLOW = 0x7FFF0000
_TC4_PAST = 0x7FFF0ACE  # a sentinel RET: a call the open block leaves to the rest of the program
_TC4_MACHINES = ["aarch64", "x86_64"]
_TC4_TRUNC, _TC4_OTHER_FLAGS = 0o1000, (0, 0o100, 0o2000000 | 0o100000, 0o20000000)
# the inode commands C3a refused (the owner ones are `_TCO_OWNER_COMMANDS`)
_TC4_C3A_COMMANDS = (0x40086602, 0x40046602, 0x401C5820, 0x40087602, 0x40806685)
# (instructions, sha256 of repr) for pid 4242 of the program at 2074e94f (after C3a), per switch
# pair: the program before this lane
_TC4_BEFORE_C4A = {
    ("aarch64", False, False): (
        254, "cc0defa87beeb3e1ff367992b0402153b6804209a7081a9279719f977fb17240"
    ),
    ("aarch64", True, False): (
        256, "ea613b31c305244c0c371d0cd0df21ded2bc4401314ff6a2b8fc84b5e859f99f"
    ),
    ("aarch64", False, True): (
        286, "2bc789b4d2e380dc47367b3989aa0db863f038520e71ec4243062fff1b001335"
    ),
    ("aarch64", True, True): (
        288, "958c7984d776acf94a6f4ee25af172d6b49235cb0403119119c858e9101356c9"
    ),
    ("x86_64", False, False): (
        274, "04080b4fdaeca85a6ecb38ee4146633338aaa8a798802464ca99e190a2de83c2"
    ),
    ("x86_64", True, False): (
        276, "0431c077b69aa53b354377f3f930dfeb745daf59fc6b6096265dada5a494fd09"
    ),
    ("x86_64", False, True): (
        318, "b8d1e643f70d9bbdd6dfb403af001a0d84f533ac207fce77fcbd7872c0f8ac26"
    ),
    ("x86_64", True, True): (
        320, "f7362cdf164a3d1cd769d7ba62b73bc1e2abd478ec07cc5e5bae8489d819d2df"
    ),
}  # fmt: skip
_TC4_TOP_NR = 512


def _tc4_c3a_opens(machine: str, eperm: int, enosys: int) -> list[tuple[int, int, int, int]]:
    """C3a's open block, as it was at 2074e94f (pinned below by the program's digest)."""
    nr, prog = cg._CG_OPEN_SYSCALLS[machine], []
    if "openat2" in nr:
        prog += [(0x15, 0, 1, nr["openat2"]), (0x06, 0, 0, enosys)]
    for name in (n for n in cg._CG_OPEN_FLAGS_AT if n in nr):
        prog += [(0x15, 0, 5, nr[name]), (0x20, 0, 0, cg._CG_OPEN_FLAGS_AT[name])]
        prog += [(0x45, 0, 2, _TC4_TRUNC), (0x45, 1, 0, 0o3)]
        prog += [(0x06, 0, 0, eperm), (0x06, 0, 0, _TC4_ALLOW)]
    return prog


def _tc4_before_c4a(
    machine: str, switches: tuple[bool, bool], monkeypatch: pytest.MonkeyPatch
) -> Program:
    """The program before this lane, rebuilt by taking its changes out: `fallocate`, the new
    ioctl commands and the open block (pinned by its digest, so the rebuild is that commit's)."""
    with monkeypatch.context() as patch:
        refused = tuple(n for n in cg._CG_REFUSED_NAMES if n != "fallocate")
        ioctl = (*_TCO_OWNER_COMMANDS["ioctl"], *_TC4_C3A_COMMANDS)
        patch.setattr(cg, "_CG_REFUSED_NAMES", refused)
        patch.setattr(cg, "_CG_ARG1_REFUSED", {**_TCO_OWNER_COMMANDS, "ioctl": ioctl})
        patch.setattr(cg, "_cg_opens", _tc4_c3a_opens)
        program = _tco_program(machine, switches)
    assert _tco_digest(program) == _TC4_BEFORE_C4A[(machine, *switches)]
    return program


def _tc4_changed_by_c4a(machine: str, nr: int, args: tuple[int, int, int]) -> bool:
    """Whether C4a changed this case on `machine`'s own architecture (each change to EPERM)."""
    opens, (_, arg1, arg2) = _TCO_OPENS[machine], args
    flags = {opens["openat"]: arg2, opens.get("open", -1): arg1}.get(nr)
    if flags is not None and flags & _TC4_TRUNC and flags & 0o3 == 0o3:
        return True
    new = set(_TCO_REFUSED_COMMANDS) - set(_TC4_C3A_COMMANDS)
    return nr == _TCO_FALLOCATE[machine] or (nr == _TCO_IOCTL[machine] and arg1 & 0xFFFFFFFF in new)


def _tc4_assert_every_path_ends_in_a_ret(program: Program) -> None:
    """Jumps go forward only, so a walk from the last instruction back decides each one: a RET
    ends; a load goes on to the next; a jump to two targets inside the program that both end."""
    ends = [False] * len(program)
    for pc in reversed(range(len(program))):
        code, jt, jf, _ = program[pc]
        if code == 0x06:
            ends[pc] = True
            continue
        assert code in (0x20, 0x15, 0x45), (pc, code)
        nexts = (pc + 1,) if code == 0x20 else (pc + 1 + jt, pc + 1 + jf)
        assert all(pc < at < len(program) for at in nexts), pc
        ends[pc] = all(ends[at] for at in nexts)
    assert all(ends)


# --- the program ------------------------------------------------------------------------------


@pytest.mark.parametrize("switches", _TCO_SWITCHES, ids=_TCO_SWITCH_IDS)
@pytest.mark.parametrize("machine", _TC4_MACHINES)
def test_fallocate_answers_eperm_whatever_its_arguments_and_the_switches(
    machine: str, switches: tuple[bool, bool]
) -> None:
    program, audit = _tco_program(machine, switches), cg._CG_AUDIT[machine]
    for args in ((3, 0, 0), (3, 1, 0), (3, 0x20, 0), ((1 << 32) | 3, 0x10, 1 << 20)):
        assert _tco_verdict(program, _TCO_FALLOCATE[machine], audit, *args) == _TC4_EPERM


@pytest.mark.parametrize("machine", _TC4_MACHINES)
def test_the_open_block_walked_instruction_by_instruction_ends_in_a_ret_on_every_path(
    machine: str,
) -> None:
    """The block alone (the accumulator loaded with the number first, a sentinel RET after it):
    with O_TRUNC only modes 1 and 2 pass, without it every mode passes, whatever else is set."""
    block = cg._cg_opens(machine, _TC4_EPERM, _TC4_ENOSYS)
    program = ((0x20, 0, 0, 0), *block, (0x06, 0, 0, _TC4_PAST))
    _tc4_assert_every_path_ends_in_a_ret(program)
    for name in (n for n in _TCO_OPENS[machine] if n != "openat2"):
        for mode in range(4):
            for trunc in (0, _TC4_TRUNC):
                for other in _TC4_OTHER_FLAGS:
                    for high in (0, 0xBEEF):
                        nr, *args = _tco_open(machine, name, mode | trunc | other, high)
                        refused = trunc and mode in (0, 3)
                        want = _TC4_EPERM if refused else _TC4_ALLOW
                        assert _tco_verdict(program, nr, 0, *args) == want, (name, mode, trunc)
    assert _tco_verdict(program, 437, 0) == _TC4_ENOSYS
    assert _tco_verdict(program, 63, 0, 3, _TC4_TRUNC, _TC4_TRUNC) == _TC4_PAST


@pytest.mark.parametrize("switches", _TCO_SWITCHES, ids=_TCO_SWITCH_IDS)
@pytest.mark.parametrize("machine", _TC4_MACHINES)
def test_every_path_through_the_whole_program_ends_in_a_ret(
    machine: str, switches: tuple[bool, bool]
) -> None:
    _tc4_assert_every_path_ends_in_a_ret(_tco_program(machine, switches))


@pytest.mark.parametrize("switches", _TCO_SWITCHES, ids=_TCO_SWITCH_IDS)
@pytest.mark.parametrize("machine", _TC4_MACHINES)
def test_since_c3a_only_these_verdicts_changed_and_each_to_eperm(
    machine: str, switches: tuple[bool, bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verdict by verdict against the program at 2074e94f: every number below 512 under both
    architectures (and x32 on x86_64), with arguments that reach every branch: only an open
    truncating with mode 3, `fallocate` and the new ioctl commands, on this machine's own."""
    before = _tc4_before_c4a(machine, switches, monkeypatch)
    program, audit = _tco_program(machine, switches), cg._CG_AUDIT[machine]
    numbers = [*range(_TC4_TOP_NR), *((nr | 0x40000000) for nr in (0, 2, 16, 257, 285))]
    seen = 0
    for nr in numbers:
        for arch in cg._CG_AUDIT.values():
            for args in _TCO_ARGS:
                now, then = (
                    _tco_verdict(program, nr, arch, *args),
                    _tco_verdict(before, nr, arch, *args),
                )
                changed = arch == audit and _tc4_changed_by_c4a(machine, nr, args)
                assert now == (_TC4_EPERM if changed else then), (nr, hex(arch), args)
                seen += changed and then == _TC4_ALLOW
    assert seen > 0


# --- a real filter, in a child the test starts ---------------------------------------------------

# Everything the child needs is imported before its cage. `pretend` (1 or 2) makes the Landlock
# version query answer that ABI in this child only; 0 leaves the kernel's.
_TC4_PROBE = """
import ctypes, json, os, sys
from pathlib import Path
which, kept, third, pretend = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
work = os.getcwd()
real_cdll, served = ctypes.CDLL, []
class Shim:
    def __init__(self, *args, **kwargs):
        self._lib = real_cdll(*args, **kwargs)
    def __getattr__(self, name):
        return getattr(self._lib, name)
    def syscall(self, *args):
        if pretend and [getattr(a, "value", a) for a in args] == [444, None, 0, 1]:
            served.append(pretend)
            return pretend
        return self._lib.syscall(*args)
if pretend:
    ctypes.CDLL = Shim
if which == "converter":
    from solus_api.livebench.recordings import convert_cage as ck
    code, abi = ck._ck_confined(Path(kept), Path(third), None)
    caged = code is None
else:
    from solus_api.livebench.looks import decode_child as dc
    abi = dc._dc_confine(third, work, None) or 0
    caged = abi >= 1
libc = real_cdll(None, use_errno=True)
libc.fallocate.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_long, ctypes.c_long)
libc.ioctl.argtypes = (ctypes.c_int, ctypes.c_ulong, ctypes.c_void_p)
class Resv(ctypes.Structure):
    _fields_ = [("l_type", ctypes.c_int16), ("l_whence", ctypes.c_int16),
                ("l_start", ctypes.c_int64), ("l_len", ctypes.c_int64),
                ("l_sysid", ctypes.c_int32), ("l_pid", ctypes.c_uint32),
                ("l_pad", ctypes.c_int32 * 4)]
def tried(attempt):
    try:
        attempt()
    except OSError as exc:
        return exc.errno
    return 0
def opened(path, flags):
    os.close(os.open(path, flags))
def checked(rc):
    if rc != 0:
        raise OSError(ctypes.get_errno(), "call")
own = os.path.join(work, "own")
fd = os.open(own, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
resv = Resv(0, 0, 0, 1 << 20)
report = {
    "caged": caged, "abi": abi, "served": len(served),
    "mode0_kept": tried(lambda: opened(kept, os.O_RDONLY | os.O_TRUNC)),
    "mode3_kept": tried(lambda: opened(kept, 3 | os.O_TRUNC)),
    "mode3_own": tried(lambda: opened(own, 3 | os.O_TRUNC | os.O_CLOEXEC)),
    "write_trunc_own": tried(lambda: opened(own, os.O_WRONLY | os.O_TRUNC)),
    "read_kept": tried(lambda: opened(kept, os.O_RDONLY)),
    "fallocate": tried(lambda: checked(libc.fallocate(fd, 0, 0, 1 << 20))),
    "fallocate_keep_size": tried(lambda: checked(libc.fallocate(fd, 1, 0, 1 << 20))),
    "posix_fallocate": tried(lambda: os.posix_fallocate(fd, 0, 1 << 20)),
    "resvsp64": tried(lambda: checked(libc.ioctl(fd, 0x4030582A, ctypes.byref(resv)))),
    "blocks": os.fstat(fd).st_blocks, "size": os.fstat(fd).st_size,
}
print(json.dumps(report))
"""


def _tc4_caged_child(base: Path, which: str, pretend: int) -> dict[str, Any]:
    """The cage `which` puts on (Landlock at ABI `pretend`, 0: the kernel's), then the tries;
    the read-only file `kept` keeps its bytes whatever they did."""
    work, out, beside = base / "w.work", base / "w.out", base / "bin"
    for place in (work, out, beside):
        place.mkdir(mode=0o700)
    kept = beside / "kept.mcap"
    kept.write_bytes(_TCO_KEPT)
    third = str(out) if which == "converter" else str(beside / "stand-in")
    argv = [sys.executable, "-I", "-c", _TC4_PROBE, which, str(kept), third, str(pretend)]
    done = subprocess.run(
        argv, cwd=work, env=cv._cv_env(work), stdin=subprocess.DEVNULL, capture_output=True,
        timeout=_TCO_TIMEOUT_S, check=True,
    )  # fmt: skip
    assert kept.read_bytes() == _TCO_KEPT
    report: dict[str, Any] = json.loads(done.stdout)
    assert report["caged"] is True
    return report


@_TCO_CAGED
@pytest.mark.parametrize("which", ["converter", "decoder"])
def test_a_caged_child_cannot_empty_a_read_only_file_with_access_mode_3(
    tmp_path: Path, which: str
) -> None:
    """EPERM is the filter's answer (Landlock's would be EACCES, and in the work folder Landlock
    lets truncation through), whatever this machine's ABI."""
    report = _tc4_caged_child(tmp_path, which, 0)
    assert (report["mode3_kept"], report["mode3_own"]) == (errno.EPERM, errno.EPERM)
    assert (report["read_kept"], report["write_trunc_own"]) == (0, 0)


@_TCO_CAGED
@pytest.mark.parametrize("pretend", [1, 2])
@pytest.mark.parametrize("which", ["converter", "decoder"])
def test_below_landlock_abi_3_a_read_only_file_keeps_its_bytes_for_modes_0_and_3(
    tmp_path: Path, which: str, pretend: int
) -> None:
    """Where Landlock governs no truncation the filter alone keeps the file: the hole closed
    where it matters. The child's Landlock is the older ABI's (the shim was asked and applied)."""
    report = _tc4_caged_child(tmp_path, which, pretend)
    assert (report["abi"], report["served"] >= 1) == (pretend, True)
    assert (report["mode0_kept"], report["mode3_kept"]) == (errno.EPERM, errno.EPERM)
    assert report["read_kept"] == 0


@_TCO_CAGED
@pytest.mark.parametrize("which", ["converter", "decoder"])
def test_a_caged_child_cannot_allocate_disk_with_fallocate(tmp_path: Path, which: str) -> None:
    """With and without KEEP_SIZE, glibc's posix_fallocate and the RESVSP64 ioctl, on the
    child's own file open for writing in its work folder: EPERM, and not one block taken."""
    report = _tc4_caged_child(tmp_path, which, 0)
    tries = ("fallocate", "fallocate_keep_size", "posix_fallocate", "resvsp64")
    assert [report[t] for t in tries] == [errno.EPERM] * len(tries)
    assert (report["blocks"], report["size"]) == (0, 0)
