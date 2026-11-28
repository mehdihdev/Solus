"""SOLUSDEV-330 P12-04 (C2): the relay drops a write that reaches it after its `until`.

The real `Relay` over pipes and a pty, as `lb_relay_agent_test.py` drives it (its harness is
imported, never edited). `until` is the robot's `time.monotonic_ns()` after which a write is
dropped with `late`; a write without it (an old caller) is written as before.
"""

# ruff: noqa: F401, F811 — the law file's fixtures are imported into this namespace for pytest

import base64
import os
import select
import time
from pathlib import Path
from typing import Any

import pytest
from lb_relay_agent_test import Wire, port, pty, wire

PortRig = tuple[Wire, int, str, dict[str, Path]]


def _rlt_open(rig: PortRig) -> tuple[Wire, int, int]:
    w, master, dev_path, _tree = rig
    return w, master, w.call("open", path=dev_path)["h"]


def _rlt_write(w: Wire, h: int, data: bytes, **extra: Any) -> dict[str, Any]:
    return w.call("write", h=h, data=base64.b64encode(data).decode(), **extra)


def _rlt_landed(master: int, wait: float = 0.3) -> bytes:
    """What reached the robot's side of the pty within `wait` seconds."""
    if not select.select([master], [], [], wait)[0]:
        return b""
    return os.read(master, 100)


def test_a_write_whose_until_has_passed_is_late_and_writes_nothing(port: PortRig) -> None:
    w, master, h = _rlt_open(port)
    reply = _rlt_write(w, h, b"\x01\x02", until=0)
    assert reply["ok"] is False and reply["error"] == "late"
    assert _rlt_landed(master) == b""


def test_a_write_before_its_until_is_written(port: PortRig) -> None:
    w, master, h = _rlt_open(port)
    reply = _rlt_write(w, h, b"go", until=time.monotonic_ns() + 10_000_000_000)
    assert reply["ok"] is True and reply["n"] == 2
    assert _rlt_landed(master, 2.0) == b"go"


def test_a_write_without_until_is_written_as_before(port: PortRig) -> None:
    w, master, h = _rlt_open(port)
    assert _rlt_write(w, h, b"old")["ok"] is True
    assert _rlt_landed(master, 2.0) == b"old"


@pytest.mark.parametrize("until", ["1", 1.5, True, None, -1, (1 << 62) + 1])
def test_an_until_that_is_not_an_int_in_range_is_bad_args_and_writes_nothing(
    port: PortRig, until: Any
) -> None:
    w, master, h = _rlt_open(port)
    reply = _rlt_write(w, h, b"no", until=until)
    assert reply["ok"] is False and reply["error"] == "bad_args"
    assert _rlt_landed(master) == b""


def test_the_largest_until_is_accepted(port: PortRig) -> None:
    w, master, h = _rlt_open(port)
    assert _rlt_write(w, h, b"ok", until=1 << 62)["ok"] is True
    assert _rlt_landed(master, 2.0) == b"ok"
