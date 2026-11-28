"""Checks of the relay's replies: the relay is the robot's code, so every reply's shape and size
is verified before this host uses it (split out of host.py, SOLUSDEV-326 P6 phase review; a pure
move). Any failure is `RemoteHostError("protocol")`; robot text is bounded and never put into an
exception message."""

from __future__ import annotations

import base64
import binascii
import hashlib
import posixpath
import re
import time
from typing import Any, Final

from livebench.remote.errors import RemoteHostError
from livebench.remote.errors import bad as _bad

_TTY: Final = re.compile(r"tty(?:USB|ACM|XRUSB)\d+")
_HEX4: Final = re.compile(r"[0-9a-f]{4}")
_BACKUP: Final = r"\.solus-backup-\d{8}T\d{6}Z(?:-\d{1,2})?"
PORTS_MAX, PATH_MAX, TEXT_MAX, REAL_MAX = 64, 255, 128, 4096
FIND_MAX: Final = 64
CLOCK_SPAN_NS: Final = 100 * 365 * 86400 * 10**9  # a robot clock further off than this is garbage


def _now_ns() -> int:
    return time.time_ns()


def _text(value: Any, limit: int, *, optional: bool = False) -> str | None:
    """A printable string of at most `limit` characters (None when optional and absent)."""
    if value is None and optional:
        return None
    if not isinstance(value, str) or len(value) > limit or not value.isprintable():
        raise _bad()
    return value


def _port_row(row: Any) -> dict[str, Any] | None:
    """The fields this host uses of one listed port, checked and bounded; None drops the row."""
    try:
        path = _text(row["path"], PATH_MAX)
        node, ms = row.get("node"), row.get("connected_ms", [])
        if not _TTY.fullmatch(posixpath.basename(path or "")):
            return None
        if not all(isinstance(row.get(k), str) and _HEX4.fullmatch(row[k]) for k in ("vid", "pid")):
            return None
        if not (isinstance(ms, list) and all(type(m) is int for m in ms)):
            return None
        if node is not None and not (
            isinstance(node, dict)
            and set(node) == {"rdev", "ino", "ctime_ns"}
            and all(type(v) is int for v in node.values())
        ):
            return None
        return {
            "path": path,
            "vid": row["vid"],
            "pid": row["pid"],
            "serial": _text(row.get("serial"), TEXT_MAX, optional=True),
            "location": _text(row.get("location"), TEXT_MAX, optional=True),
            "node": node,
            "connected_ms": ms[:8],
        }
    except (KeyError, AttributeError, TypeError, RemoteHostError):
        return None


def _code_row(entry: Any) -> dict[str, Any] | None:
    try:
        git = entry.get("git")
        if git is not None and not isinstance(git, dict):
            return None
        git = git or {}
        via = entry.get("via")
        kind = "unit" if via == "systemd" else "process" if via == "proc" else None
        facts = {
            k: git.get(k) if isinstance(git.get(k), str) and len(git[k]) <= REAL_MAX else None
            for k in ("remote", "branch", "commit")
        }
        return {
            "path": _text(entry["path"], REAL_MAX),
            "kind": kind or ("ros_workspace" if entry.get("ros") else "repo"),
            **facts,
            "dirty": git.get("dirty") if type(git.get("dirty")) is bool else None,
        }
    except (KeyError, AttributeError, TypeError, RemoteHostError):
        return None


def _data_of(reply: dict[str, Any], limit: int) -> bytes:
    text = reply.get("data")
    if not isinstance(text, str) or len(text) > limit * 4 // 3 + 8:
        raise _bad()
    try:
        data = base64.b64decode(text, validate=True)
    except (ValueError, binascii.Error):
        raise _bad() from None
    if len(data) > limit:
        raise _bad()
    return data


def _clean_list(reply: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    ports = reply.get("ports")
    if not isinstance(ports, list) or len(ports) > PORTS_MAX:
        raise _bad()
    return {**reply, "ports": [row for p in ports if (row := _port_row(p))]}


def _clean_ping(reply: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    robot, mono = reply.get("time_ns", False), reply.get("mono_ns", False)  # >> 63: out of range
    if {type(robot), type(mono)} != {int} or abs(robot - _now_ns()) > CLOCK_SPAN_NS or mono >> 63:
        raise _bad()
    return reply


def _clean_data(reply: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    data = _data_of(reply, args["n"] if "n" in args else args["max"])
    if "sha256" in reply and hashlib.sha256(data).hexdigest() != reply["sha256"]:
        raise _bad()
    return {**reply, "data": data}


def _clean_file(reply: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    """fs_read: the data and the hash of the data, which must be there and right (64 hex)."""
    clean = _clean_data(reply, args)
    if reply.get("sha256") != hashlib.sha256(clean["data"]).hexdigest():
        raise _bad()
    return clean


def _clean_stat(reply: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    real = _text(reply.get("realpath"), REAL_MAX)
    if not real or not posixpath.isabs(real) or posixpath.normpath(real) != real:
        raise _bad()
    if type(reply.get("holds_home")) is not bool:  # the relay is pinned by hash: always sent
        raise _bad()
    return reply


def _clean_write(reply: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    sha, backup = reply.get("sha256"), reply.get("backup")
    stem = re.escape(posixpath.basename(args["rel"]))
    if sha != hashlib.sha256(base64.b64decode(args["data"])).hexdigest() or not (
        isinstance(backup, str) and re.fullmatch(stem + _BACKUP, backup)
    ):
        raise _bad()
    return reply


def _clean_find(reply: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    found = reply.get("found")
    if not isinstance(found, list) or len(found) > FIND_MAX:
        raise _bad()
    return {**reply, "found": [row for e in found if (row := _code_row(e))]}


_CLEANERS: Final = {
    "list": _clean_list,
    "ping": _clean_ping,
    "read": _clean_data,
    "readline": _clean_data,
    "fs_read": _clean_file,
    "fs_stat": _clean_stat,
    "fs_write": _clean_write,
    "find_code": _clean_find,
}


def clean(op: str, reply: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    """The reply of `op` (ok: true) as this host will use it, or a protocol error. Every robot
    string is bounded, sizes are held to what was asked, and nothing unchecked passes on."""
    cleaner = _CLEANERS.get(op)
    return cleaner(reply, args) if cleaner else reply
