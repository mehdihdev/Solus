"""The read-only command list Build may auto-run (SOLUSDEV-326).

ADR-031 amendment of 2026-11-18; THE list is docs/api/code-command-execution.md
§10.1 and a test holds these tables equal to it. User decision 2026-11-20 (D1):
`ps`, `id` and every `arduino-cli` row left the list, since an auto-run now runs
confined (§3.1) where they answer wrong or fail; they keep their card. The risk
badges are a denylist; this is the allow list in front of them, so it fails closed: exact,
case-sensitive basenames only (no prefix, version-suffix or normalised spelling;
/usr/bin/HEAD is an HTTP client), exact subcommands with no option before them,
and the options below refused.

Pure table lookups with no authority of their own: `auto_eligible` asks
`read_only` on top of every earlier condition.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Collection, Mapping
from typing import Final

#: Rule a: `[program, one of these]` and nothing else, for any program.
INFO_ONLY: Final = frozenset({"--version", "--help"})

#: Rule b: inspection programs, by exact case-sensitive basename. Not `ps` or `id`
#: (D1, 2026-11-20): confined, they describe the sandbox, not the user's session.
PROGRAMS: Final = frozenset(
    {"ls", "cat", "head", "tail", "wc", "grep", "find", "stat", "du", "df"}
    | {"md5sum", "sha1sum", "sha256sum", "sha512sum"}
    | {"uname", "nproc", "lscpu", "lsusb", "lsblk", "whoami"}
    | {"pwd", "realpath", "readlink", "basename", "dirname"}
)

_CHECK: Final = frozenset({"-c", "--check"})  # opens the files a list names
# A walk that follows every symlink it meets leaves the linked folder through a
# committed `cfg -> ../..`, and `--files0-from` takes its paths from a file: both
# are paths the argv does not carry (T33). Following only the names the argv
# carries (`find -H`, `du -D`, `ls -H`) stays: the fork's plan resolves those.
_FOLLOWS: Final = ("-L", "--dereference")
#: Arguments that write, execute, reach a network or open what the argv does not
#: name. A `--long` option is refused in any abbreviation and with `=value`; a
#: `-x` option in any single-dash cluster; anything else as the exact word.
REFUSED: Final[Mapping[str, frozenset[str]]] = {
    "find": frozenset(
        {"-exec", "-execdir", "-ok", "-okdir", "-delete"}
        | {"-fprint", "-fprint0", "-fprintf", "-fls"}
        | {"-files0-from", "-L", "-follow"}
    ),
    "du": frozenset({"--files0-from", *_FOLLOWS}),
    "ls": frozenset(_FOLLOWS),
    # -R follows symlinks into devices; -D read reads every device it meets. -S is
    # BSD grep (macOS /usr/bin/grep): with -r it follows every symlink the walk meets.
    "grep": frozenset({"-R", "--dereference-recursive", "-D", "--devices", "-S"}),
    **dict.fromkeys(("md5sum", "sha1sum", "sha256sum", "sha512sum"), _CHECK),
    "wc": frozenset({"--files0-from"}),
    # Reopens the NAME for the whole run: a link to a port that is not plugged in
    # yet is opened when it appears, which no check made before the run can see.
    "tail": frozenset({"-F", "--follow", "--retry"}),
    # Read files inside a directory the argv names (<root>/sys/...): a link there
    # to a device is never seen.
    "lscpu": frozenset({"-s", "--sysroot"}),
    "lsblk": frozenset({"--sysroot"}),
    # ros2 evaluates the expression as Python on every message (topic echo, hz).
    "ros2": frozenset({"--filter"}),
}
#: Their read subcommands take no option at all: any argument that starts with
#: `-` keeps the card. A refusal set kept losing to pip's aliases and abbreviations.
NO_OPTIONS: Final = frozenset({"pip", "pip3"})
#: A value under one of these, in any spelling and any letter case (macOS volumes
#: fold case), is refused for every program: opening a device node resets a board
#: or steals its bytes. The rule below refuses every absolute path today; this
#: stays as the device rule's own line.
REFUSED_PATHS: Final = frozenset({"/dev", "/proc"})
#: ADR-031 amendment of 2026-11-19: every path a listed program names stays inside
#: the linked folder. A path-like value (each argument, and each option value:
#: separate, attached to a short option, or after `=`) that starts with one of
#: these, or has this segment, is refused for every program. No exceptions.
OUTSIDE_PREFIXES: Final = ("/", "~")
OUTSIDE_SEGMENT: Final = ".."
#: Some suffix of a short-option cluster's tail starts with a prefix or has the segment.
_ATTACHED_OUTSIDE: Final = re.compile(r"[/~]|\.\.(/|$)")

# No group that creates a DDS participant: Fast DDS loads
# DEFAULT_FASTRTPS_PROFILES.xml from the working directory, which is the linked
# folder, and that file can name log and persistence files to write. No `bag
# info` either: it opens metadata.yaml and the storage files inside the bag
# directory, and a link there to a device is one the argv does not show.
_ROS2: Final[Mapping[str, tuple[str, ...]]] = {
    "interface": ("list", "show", "package", "packages"),
    "pkg": ("list", "prefix", "xml", "executables"),
}
#: Rule c: the leading words of a read-only invocation, matched exactly.
SUBCOMMANDS: Final = frozenset(
    {("ros2", group, name) for group, names in _ROS2.items() for name in names}
    | {(pip, name) for pip in ("pip", "pip3") for name in ("list", "show", "freeze", "check")}
)


def _spells_option(arg: str, option: str) -> bool:
    name = arg.split("=", 1)[0]
    if name == option:
        return True
    if option.startswith("--"):
        return len(name) > 2 and option.startswith(name)
    cluster = arg.startswith("-") and not arg.startswith("--")
    return len(option) == 2 and cluster and option[1] in arg


def _uses_refused_option(args: Collection[str], options: Collection[str]) -> bool:
    return any(_spells_option(arg, option) for arg in args for option in options)


def _leaves_folder(value: str) -> bool:
    return value.startswith(OUTSIDE_PREFIXES) or OUTSIDE_SEGMENT in value.split("/")


def _device_path(value: str) -> bool:
    path = posixpath.normpath(re.sub(r"/+", "/", value)).casefold()
    return any(path == root or path.startswith(root + "/") for root in REFUSED_PATHS)


def _names_refused_path(arg: str) -> bool:
    """Judged lexically on the argument, each `=`/`:`/`,` part of it, and the
    value attached to a short option (`-f/x`, `-n5f~/x`): getopt attaches a value
    to any letter, so every suffix of a single-dash cluster counts, in one scan.
    A symlink is not seen: the fork's plan answers that (`program_scope`)."""
    values = [arg, *re.split(r"[=:,]", arg)]
    if any(_leaves_folder(value) for value in values):
        return True
    if arg.startswith("-"):
        if not arg.startswith("--") and _ATTACHED_OUTSIDE.search(arg[2:]):
            return True
        if "/" in arg:
            values.append(arg[arg.index("/") :])
    return any(_device_path(value) for value in values)


def read_only(argv: object) -> bool:
    """Whether `argv` is on the §10.1 read-only list. Never raises."""
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        return False
    if len(argv) == 2 and argv[1] in INFO_ONLY:
        return True
    name = posixpath.basename(argv[0])
    listed = name in PROGRAMS or bool({(name, *argv[1:2]), (name, *argv[1:3])} & SUBCOMMANDS)
    if not listed or any(_names_refused_path(arg) for arg in argv[1:]):
        return False
    if name in NO_OPTIONS and any(arg.startswith("-") for arg in argv[1:]):
        return False
    return not _uses_refused_option(argv[1:], REFUSED.get(name, ()))
