"""SOLUSDEV-330 fix lane C3a (containment review round 2, finding 3): every syscall number the
cage's tables name for THIS machine's architecture is the kernel's own, read from the kernel
header installed here: the generated `unistd_64.h` of the running kernel's headers (else of the
newest installed), else `/usr/include/asm-generic/unistd.h` (aarch64's table). Unlike the
libseccomp comparisons in `test_child_cage.py`, this one covers the numbers newer than libseccomp
(`statmount`, `listmount`, `setxattrat`, `removexattrat`, `open_tree_attr`, `file_setattr`,
`listns`). A name the header lacks must be numbered at or past the header's `__NR_syscalls` (a
call newer than that header); none is skipped otherwise. Nothing here is caged."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path

import pytest
from solus_api.livebench import child_cage as cg

_TCN_ARCH_DIRS = {"aarch64": "arm64", "x86_64": "x86"}
_TCN_GENERATED = "arch/{arch}/include/generated/uapi/asm/unistd_64.h"
_TCN_SOURCES = Path("/usr/src")
_TCN_GENERIC = Path("/usr/include/asm-generic/unistd.h")
_TCN_DEFINE = re.compile(r"^#define __NR(?:3264)?_(\w+)\s+(\d+)\s*$", re.MULTILINE)
_TCN_COUNT = re.compile(r"^#define __NR_syscalls\s+(\d+)\s*$", re.MULTILINE)
# anchors any kernel header of these architectures has (a parser that reads nothing fails here)
_TCN_ANCHORS = {"aarch64": {"openat": 56, "ioctl": 29}, "x86_64": {"openat": 257, "ioctl": 16}}


def _tcn_header(machine: str) -> Path | None:
    """The kernel's own header for `machine`: the running kernel's, the newest installed, or the
    asm-generic one (aarch64 only)."""
    if machine not in _TCN_ARCH_DIRS:
        return None
    relative = _TCN_GENERATED.format(arch=_TCN_ARCH_DIRS[machine])
    running = _TCN_SOURCES / f"linux-headers-{os.uname().release}" / relative
    if running.is_file():
        return running
    installed = sorted(_TCN_SOURCES.glob(f"linux-headers-*/{relative}"), key=str)
    if installed:
        return installed[-1]
    return _TCN_GENERIC if machine == "aarch64" and _TCN_GENERIC.is_file() else None


def _tcn_numbers(text: str) -> tuple[dict[str, int], int | None]:
    """Each `__NR_<name>` (or `__NR3264_<name>`) of the header, and its `__NR_syscalls`."""
    numbers = {name: int(nr) for name, nr in _TCN_DEFINE.findall(text) if name != "syscalls"}
    count = _TCN_COUNT.search(text)
    return numbers, int(count.group(1)) if count else None


def _tcn_tables(machine: str) -> dict[str, int]:
    """Every name the cage's tables give `machine` a number for."""
    tables: tuple[Mapping[str, Mapping[str, int]], ...] = (
        cg._CG_SYSCALLS, cg._CG_EXEC_SYSCALLS, cg._CG_META_SYSCALLS, cg._CG_OPEN_SYSCALLS,
    )  # fmt: skip
    return {name: nr for table in tables for name, nr in table[machine].items()}


def _tcn_mismatches(tables: Mapping[str, int], text: str) -> list[tuple[str, int, int | None]]:
    """(name, ours, the header's) for each name the header numbers otherwise, or lacks while
    ours is below the header's count."""
    numbers, count = _tcn_numbers(text)
    wrong = []
    for name, nr in tables.items():
        theirs = numbers.get(name)
        if theirs is None and count is not None and nr >= count:
            continue  # newer than the header
        if theirs != nr:
            wrong.append((name, nr, theirs))
    return wrong


def test_every_number_of_this_machine_s_tables_is_the_kernel_header_s() -> None:
    machine = os.uname().machine
    header = _tcn_header(machine)
    if header is None:
        pytest.skip(f"no kernel header with the syscall numbers of {machine} is installed")
    text = header.read_text()
    numbers, _ = _tcn_numbers(text)
    assert _TCN_ANCHORS[machine].items() <= numbers.items(), header
    assert _tcn_mismatches(_tcn_tables(machine), text) == [], header


def test_a_typo_in_a_table_would_be_caught() -> None:
    """The check itself: a number swapped, a name missing below the count, one past it."""
    text = "#define __NR_file_setattr 469\n#define __NR_ioctl 29\n#define __NR_syscalls 471\n"
    assert _tcn_mismatches({"file_setattr": 496}, text) == [("file_setattr", 496, 469)]
    assert _tcn_mismatches({"listns": 470}, text) == [("listns", 470, None)]
    assert _tcn_mismatches({"newer": 471, "ioctl": 29}, text) == []
    assert _tcn_numbers("#define __NR3264_fcntl 25\n") == ({"fcntl": 25}, None)
