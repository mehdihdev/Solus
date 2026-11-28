"""SOLUSDEV-330 fix lane C2 (the containment review's findings 1 to 3): the shared cage refuses
`memfd_create` and `memfd_secret` (memory a memfd holds is not counted by RLIMIT_AS), the watch
calls (inotify, fanotify: names of entries in folders the child cannot list) and the mount-table
calls (`listmount`, `statmount`, `open_tree_attr`) always; and `file_setattr` (inode flags by
path, past Landlock) joins the metadata group.

Never caged here: every program is evaluated by a classic-BPF machine in this process; a real
filter goes on only in a child a test started (`test_child_cage.py`, `test_convert_cage.py`)."""

from __future__ import annotations

import errno
import hashlib

import pytest
from solus_api.livebench import child_cage as cg

_TC2_PID = 4242
_TC2_EPERM = 0x00050000 | errno.EPERM
_TC2_ALLOW = 0x7FFF0000
_TC2_MACHINES = ["aarch64", "x86_64"]
_TC2_SWITCHES = [(False, False), (True, False), (False, True), (True, True)]
_TC2_SWITCH_IDS = ["off", "no_exec", "no_meta", "both"]
# refused always from now on (the kernel's numbers; `inotify_init` exists on x86_64 only;
# `statmount` 457, `listmount` 458, `open_tree_attr` 467: unified, newer than libseccomp here)
_TC2_NEW_REFUSED = {
    "aarch64": {
        "memfd_create": 279, "inotify_init1": 26, "inotify_add_watch": 27, "fanotify_init": 262,
        "fanotify_mark": 263, "statmount": 457, "listmount": 458, "open_tree_attr": 467,
        "listns": 470,
    },
    "x86_64": {
        "memfd_create": 319, "inotify_init": 253, "inotify_init1": 294, "inotify_add_watch": 254,
        "fanotify_init": 300, "fanotify_mark": 301, "statmount": 457, "listmount": 458,
        "open_tree_attr": 467, "listns": 470,
    },
}  # fmt: skip
# C2b: `listns` (kernel 7.0; unified 470) lists namespaces, a leak of the mount table's kind
_TC2_LISTNS = 470
# (instructions, sha256 of repr) for pid 4242 of the program at e593cb3d (C2), per switch pair
_TC2_C2 = {
    ("aarch64", False, False): (
        239, "4878580622462a6950542e0e84218c155c581f3fd9b0968674ba459583d51849"
    ),
    ("aarch64", True, False): (
        241, "eaec8ba0230c4bff0cf8c6245218a0273a0b536bd30bc35a4f66df0dc44280da"
    ),
    ("aarch64", False, True): (
        271, "bd04fe53ecf192276a0cd75be4aed510bdbf095f7c27c002772cc54d4c97a641"
    ),
    ("aarch64", True, True): (
        273, "57763ad83c58b744d1b737bd748a6b1a962eca130c1bb0d97f7e5af9408fd670"
    ),
    ("x86_64", False, False): (
        253, "ef1003e5e8282b43ccb2bcb190f2706012da89b0889b6b83f63f60ad97b9d28f"
    ),
    ("x86_64", True, False): (
        255, "97b92768f4b281668db0f180d4ceb44f52eabd426da6ef9d6ffe26589d1d4c30"
    ),
    ("x86_64", False, True): (
        297, "88f36f8a34e9fb98b6db92c0b366307b3a96c5218d3692d6aa604af5935cda4b"
    ),
    ("x86_64", True, True): (
        299, "3f40f67239e15ee3d70345695a25f853217f67986dfa161c1db9601836e1f46a"
    ),
}  # fmt: skip
# refused always already (ruling B names it; ruling C's mount group is all present)
_TC2_ALREADY = ("memfd_secret", "open_tree", "move_mount", "fsopen", "fsmount", "fsconfig",
                "fspick", "mount_setattr")  # fmt: skip
_TC2_FILE_SETATTR, _TC2_FILE_GETATTR = 469, 468  # the same number on both machines
# (instructions, sha256 of repr) for pid 4242 of the program at HEAD d77bb95d, per switch pair
_TC2_HEAD = {
    ("aarch64", False, False): (
        223, "4e72d6c56e39a95eda745263cdc58d56750e63c9622bc6ab991f6f4912c5bd0c"
    ),
    ("aarch64", True, False): (
        225, "4bf2840c279d8c25e139f884dac064802ab70d394f06f273df04c0bc9fa80e9c"
    ),
    ("aarch64", False, True): (
        253, "a38679bfe75508d352d9aa861a1e9145c33c6b8bd9011d508134218e6bec7aba"
    ),
    ("aarch64", True, True): (
        255, "8e7a56bf4003c738dab208091ea17c7e2f0173c1a4e687ddcbf441ce06a3031b"
    ),
    ("x86_64", False, False): (
        235, "80a379dc4476cc11ad974788c9642bf341ca960ec1a4e4017cf057b0c123ca2b"
    ),
    ("x86_64", True, False): (
        237, "c97819e5f7be50af2bf75aee5451a90ac562971598006f2376db4d0a4b599bea"
    ),
    ("x86_64", False, True): (
        277, "97d19ee10ad4dd4c2381142797dd7b4de886cc3ee7195d6b8ac9c4e1f37ca3e3"
    ),
    ("x86_64", True, True): (
        279, "86c40cdb442282b91ba44971302cb4d4e69136aa0a15fae2b25723748af49d48"
    ),
}  # fmt: skip
# the converter's program (both switches on) after C3a (the truncating read-only open, `openat2`
# and five inode ioctls); the plain and the decoder's are pinned in `test_child_cage.py` and
# `test_decode_child.py`; C4a re-recorded it: mode 3 with O_TRUNC, `fallocate` and fifteen ioctl
# commands (the program before C4a is compared in `test_child_cage_round3.py`)
_TC2_CONVERTER_GOLDEN = {
    "aarch64": (307, "305e8f6e793bd5a087364350de0034e481f439178dce6d381c564945f3da73a1"),
    "x86_64": (341, "3c1de5abb7f8c77869352aec7e4a9c6f575031901c68cc76bab75c454d98763b"),
}
# (arg0, arg1) that reach every branch: 0, the pid, another pid (and one with a high word), a
# thread clone; every owner command, a plain one
_TC2_ARGS = (
    (0, 0), (_TC2_PID, 0), (3, 0), ((1 << 32) | _TC2_PID, 0), (0x00010000, 0), (3, 1), (3, 8),
    (3, 10), (3, 15), (3, 0x8901), (3, 0x8902),
)  # fmt: skip
_TC2_TOP_NR = 512
# the refused commands before C3a (the owner-setting ones); the program before C3a, per switch
# pair: C2 and C2b are compared with it (C3a's own changes: `test_child_cage_open.py`)
_TC2_OWNER_COMMANDS = {"fcntl": (8, 10, 15), "ioctl": (0x8901, 0x8902)}
_TC2_BEFORE_C3A = {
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
Program = tuple[tuple[int, int, int, int], ...]


def _tc2_verdict(program: Program, nr: int, arch: int, arg0: int = 0, arg1: int = 0) -> int:
    """The action a classic-BPF run of `program` answers for one `seccomp_data`."""
    data = {0: nr, 4: arch, 16: arg0 & 0xFFFFFFFF, 20: arg0 >> 32}
    data |= {24: arg1 & 0xFFFFFFFF, 28: arg1 >> 32, 32: 0, 36: 0}  # C3a: openat's flags, none
    acc, pc = 0, 0
    while (step := program[pc])[0] != 0x06:
        code, jt, jf, k = step
        if code == 0x20:
            acc, pc = data[k], pc + 1
            continue
        hit = acc == k if code == 0x15 else bool(acc & k)
        pc += 1 + (jt if hit else jf)
    return program[pc][3]


def _tc2_digest(program: Program) -> tuple[int, str]:
    return len(program), hashlib.sha256(repr(program).encode()).hexdigest()


def _tc2_program(machine: str, switches: tuple[bool, bool]) -> Program:
    return cg.cage_program(machine, _TC2_PID, no_exec=switches[0], no_meta=switches[1])


def _tc2_rebuilt(
    machine: str, switches: tuple[bool, bool], monkeypatch: pytest.MonkeyPatch,
    drop: set[str], digests: dict[tuple[str, bool, bool], tuple[int, str]],
) -> Program:  # fmt: skip
    """An earlier program, rebuilt by taking `drop` out of the two lists the builder reads, and
    C3a's opens and inode ioctls and C4a's `fallocate` out (pinned by its recorded digest, so
    the rebuild is that commit's and not a guess)."""
    with monkeypatch.context() as patch:
        refused = tuple(n for n in cg._CG_REFUSED_NAMES if n not in {*drop, "fallocate"})
        meta = {m: {n: nr for n, nr in t.items() if n not in drop}
                for m, t in cg._CG_META_SYSCALLS.items()}  # fmt: skip
        patch.setattr(cg, "_CG_REFUSED_NAMES", refused)
        patch.setattr(cg, "_CG_META_SYSCALLS", meta)
        patch.setattr(cg, "_CG_ARG1_REFUSED", _TC2_OWNER_COMMANDS)
        patch.setattr(cg, "_CG_OPEN_SYSCALLS", {m: {} for m in _TC2_MACHINES})
        program = _tc2_program(machine, switches)
    assert _tc2_digest(program) == digests[(machine, *switches)]
    return program


def _tc2_head_program(
    machine: str, switches: tuple[bool, bool], monkeypatch: pytest.MonkeyPatch
) -> Program:
    """The program at d77bb95d: without C2's names, `file_setattr` and C2b's `listns`."""
    new = {name for table in _TC2_NEW_REFUSED.values() for name in table} | {"file_setattr"}
    return _tc2_rebuilt(machine, switches, monkeypatch, new, _TC2_HEAD)


def _tc2_before_c3a(
    machine: str, switches: tuple[bool, bool], monkeypatch: pytest.MonkeyPatch
) -> Program:
    """The program before C3a (f0486534): C2's and C2b's changes are compared up to it."""
    return _tc2_rebuilt(machine, switches, monkeypatch, set(), _TC2_BEFORE_C3A)


def _tc2_changed(
    before: Program, program: Program
) -> tuple[set[tuple[int, int, int, int]], list[tuple[int, int, int, int]]]:
    """The cases whose verdict differs: every number below 512 under both architectures (and x32
    on x86_64), with arguments that reach every branch; and all the cases."""
    numbers = [*range(_TC2_TOP_NR), *((nr | 0x40000000) for nr in (0, 59, 90, 280, 319))]
    cases = [
        (nr, arch, *args) for nr in numbers for arch in cg._CG_AUDIT.values() for args in _TC2_ARGS
    ]
    return {c for c in cases if _tc2_verdict(program, *c) != _tc2_verdict(before, *c)}, cases


@pytest.mark.parametrize("switches", _TC2_SWITCHES, ids=_TC2_SWITCH_IDS)
@pytest.mark.parametrize("machine", _TC2_MACHINES)
def test_every_new_always_refused_name_answers_eperm_whatever_the_switches(
    machine: str, switches: tuple[bool, bool]
) -> None:
    table, program = cg._CG_SYSCALLS[machine], _tc2_program(machine, switches)
    audit = cg._CG_AUDIT[machine]
    for name, nr in _TC2_NEW_REFUSED[machine].items():
        assert name in cg._CG_REFUSED_NAMES and table[name] == nr, name
        for arg0, arg1 in _TC2_ARGS:
            assert _tc2_verdict(program, nr, audit, arg0, arg1) == _TC2_EPERM, name
    for name in _TC2_ALREADY:
        assert name in cg._CG_REFUSED_NAMES
        assert _tc2_verdict(program, table[name], audit) == _TC2_EPERM, name


@pytest.mark.parametrize("switches", _TC2_SWITCHES, ids=_TC2_SWITCH_IDS)
@pytest.mark.parametrize("machine", _TC2_MACHINES)
def test_file_setattr_is_in_the_metadata_group_and_file_getattr_stays_allowed(
    machine: str, switches: tuple[bool, bool]
) -> None:
    assert cg._CG_META_SYSCALLS[machine]["file_setattr"] == _TC2_FILE_SETATTR
    program, audit = _tc2_program(machine, switches), cg._CG_AUDIT[machine]
    refused = _TC2_EPERM if switches[1] else _TC2_ALLOW
    for arg0, arg1 in _TC2_ARGS:
        assert _tc2_verdict(program, _TC2_FILE_SETATTR, audit, arg0, arg1) == refused
        assert _tc2_verdict(program, _TC2_FILE_GETATTR, audit, arg0, arg1) == _TC2_ALLOW


@pytest.mark.parametrize("switches", _TC2_SWITCHES, ids=_TC2_SWITCH_IDS)
@pytest.mark.parametrize("machine", _TC2_MACHINES)
def test_every_other_verdict_is_the_one_at_head(
    machine: str, switches: tuple[bool, bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verdict by verdict against the program at HEAD: every number below 512 under both
    architectures (and x32 on x86_64), with arguments that reach every branch; only the new
    names of this machine's architecture changed (and `file_setattr` where `no_meta` is on)."""
    before = _tc2_head_program(machine, switches, monkeypatch)
    program, audit = _tc2_before_c3a(machine, switches, monkeypatch), cg._CG_AUDIT[machine]
    changed, cases = _tc2_changed(before, program)
    new = {*_TC2_NEW_REFUSED[machine].values(), *((_TC2_FILE_SETATTR,) if switches[1] else ())}
    assert changed == {c for c in cases if c[0] in new and c[1] == audit}
    assert all(_tc2_verdict(program, *c) == _TC2_EPERM for c in changed)


@pytest.mark.parametrize("switches", _TC2_SWITCHES, ids=_TC2_SWITCH_IDS)
@pytest.mark.parametrize("machine", _TC2_MACHINES)
def test_since_c2_only_listns_changed_and_it_answers_eperm(
    machine: str, switches: tuple[bool, bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    """C2b, verdict by verdict against the program at e593cb3d: only 470 on this machine's own
    architecture changed, to EPERM, whatever the switches."""
    before = _tc2_rebuilt(machine, switches, monkeypatch, {"listns"}, _TC2_C2)
    program, audit = _tc2_before_c3a(machine, switches, monkeypatch), cg._CG_AUDIT[machine]
    changed, cases = _tc2_changed(before, program)
    assert changed == {c for c in cases if c[0] == _TC2_LISTNS and c[1] == audit}
    assert changed and all(_tc2_verdict(program, *c) == _TC2_EPERM for c in changed)


@pytest.mark.parametrize("machine", _TC2_MACHINES)
def test_the_converter_s_program_is_pinned(machine: str) -> None:
    """Both switches on, as `convert_cage.confine_converter` asks for."""
    assert _tc2_digest(_tc2_program(machine, (True, True))) == _TC2_CONVERTER_GOLDEN[machine]


def test_the_newest_numbers_are_the_same_on_both_machines() -> None:
    """`statmount`, `listmount`, `open_tree_attr` and `listns` share one number on every
    architecture. These literals are this file's own; the numbers are checked against the
    kernel's header for this machine in `test_child_cage_numbers.py` (C3a, finding 3)."""
    for machine in _TC2_MACHINES:
        table = cg._CG_SYSCALLS[machine]
        assert (table["statmount"], table["listmount"], table["open_tree_attr"]) == (457, 458, 467)
        assert table["listns"] == _TC2_LISTNS
        assert "inotify_init" not in table if machine == "aarch64" else table["inotify_init"] == 253
