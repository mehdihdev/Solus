"""SOLUSDEV-330 P3-02: the link row's clock and the session clock's frozen shapes (sections
1.1 to 1.3 of the P3 spec; docs/api/bench-sessions.md section 7, `links`).

Five `SessionLinkOut` rows are built here by hand from fixed ids and dumped as the session
route answers them in `links`: a host-stamped wall row, a since-boot row aligned after a wrap and
a reset, a recorded row still estimating, a device-stamped wall row taken as sent, and an
unresolved row with no clock. They must equal `tests/fixtures/bench_wire/session_links.json`,
which the desktop's link decoder reads too, so a change of the wire shows on both sides.

To rewrite the file after a deliberate change, run this module as a script (pytest strips the
ambient `SOLUS_*` environment before a test can read it), from `packages/api`:

    SOLUS_WRITE_FIXTURES=1 uv run --no-sync python tests/test_session_clock_wire.py
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from solus_api.graph.packet import MAX_SAFE_INT
from solus_api.livebench import session_clock_types as sct
from solus_api.livebench.runs.run_clock_types import (
    MAX_CLOCK_SEGMENTS,
    MAX_RUN_CLOCKS,
    RunClock,
)
from solus_api.livebench.session_clock_types import Arrival, ArrivalClock
from solus_api.livebench.session_link_types import SessionLinkClock, SessionLinkOut

_SCW_FILE = Path(__file__).parent / "fixtures" / "bench_wire" / "session_links.json"
_SCW_WRITE = "SOLUS_WRITE_FIXTURES"
_SCW_SEEN = datetime(2026, 11, 19, 9, 0, tzinfo=UTC)
_SCW_MEASURED = datetime(2026, 11, 19, 8, 59, 58, 250000, tzinfo=UTC)
_SCW_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_SCW_CLOCK_KEYS = [
    "state",
    "basis",
    "stamped_by",
    "offset_ms",
    "jitter_ms",
    "method",
    "measured_at",
]
_SCW_LINK_KEYS = [
    "source",
    "device_ref",
    "brain_id",
    "label",
    "carrier",
    "status",
    "error",
    "rate_hz",
    "packets",
    "dropped",
    "lost_pct",
    "out_of_order",
    "resets",
    "wraps",
    "delay_ms",
    "last_at",
    "clock",
    "resolved",
]


def _scw_id(number: int) -> uuid.UUID:
    return uuid.UUID(f"00000000-0000-4000-8000-{number:012x}")


def _scw_host_row() -> SessionLinkOut:
    """A host-stamped wall source of a presented session: a brain and its name."""
    return SessionLinkOut(
        source="arm",
        device_ref="arm",
        brain_id=_scw_id(1),
        label="bench computer",
        carrier="serial",
        status="connected",
        rate_hz=50.0,
        packets=500,
        dropped=0,
        lost_pct=0.0,
        delay_ms=1.25,
        last_at=_SCW_SEEN,
        clock=SessionLinkClock(
            state="host", basis="wall", stamped_by="host", offset_ms=0.0, jitter_ms=0.75
        ),
        resolved=True,
    )


def _scw_aligned_row() -> SessionLinkOut:
    """A since-boot source placed on the session's axis, after one wrap and one restart."""
    return SessionLinkOut(
        source="usb:BOARD-0001",
        device_ref="usb:BOARD-0001",
        carrier="serial",
        status="connected",
        rate_hz=100.0,
        packets=6000,
        dropped=3,
        lost_pct=0.05,
        resets=1,
        wraps=1,
        delay_ms=4.5,
        last_at=_SCW_SEEN,
        clock=SessionLinkClock(
            state="aligned",
            basis="since_boot",
            stamped_by="device",
            offset_ms=1794128400123.5,
            jitter_ms=2.5,
            method=sct.ARRIVAL_METHOD,
            measured_at=_SCW_MEASURED,
        ),
        resolved=True,
    )


def _scw_estimating_row() -> SessionLinkOut:
    """A recorded source whose first packets are still held: nothing placed yet."""
    return SessionLinkOut(
        source="logger",
        device_ref="logger",
        carrier="udp",
        status="connected",
        packets=12,
        last_at=_SCW_SEEN,
        clock=SessionLinkClock(state="estimating", basis="recorded", stamped_by="unknown"),
        resolved=True,
    )


def _scw_as_sent_row() -> SessionLinkOut:
    """A device-stamped wall source, taken as sent, whose packets arrive 3 s late."""
    return SessionLinkOut(
        source="imu",
        device_ref="imu",
        carrier="bus",
        status="connected",
        rate_hz=20.0,
        packets=240,
        delay_ms=3012.5,
        last_at=_SCW_SEEN,
        clock=SessionLinkClock(
            state="as_sent", basis="wall", stamped_by="device", offset_ms=0.0, jitter_ms=1.5
        ),
        resolved=True,
    )


def _scw_unresolved_row() -> SessionLinkOut:
    """A source no packet of which resolved to a part: no clock is stated."""
    return SessionLinkOut(
        source="servo A",
        status="stale",
        packets=4,
        last_at=_SCW_SEEN,
    )


def _scw_rows() -> list[SessionLinkOut]:
    return [
        _scw_host_row(),
        _scw_aligned_row(),
        _scw_estimating_row(),
        _scw_as_sent_row(),
        _scw_unresolved_row(),
    ]


def _scw_value() -> list[dict[str, Any]]:
    """The fixture's value: the rows dumped as `BenchSessionOut.links` holds them."""
    dumped = [row.model_dump(mode="json") for row in _scw_rows()]
    normal: list[dict[str, Any]] = json.loads(json.dumps(dumped, allow_nan=False))
    return normal


def _scw_write() -> Path:
    _SCW_FILE.parent.mkdir(parents=True, exist_ok=True)
    _SCW_FILE.write_text(json.dumps(_scw_value(), indent=2) + "\n", encoding="utf-8")
    return _SCW_FILE


def _scw_file() -> list[dict[str, Any]]:
    value: list[dict[str, Any]] = json.loads(_SCW_FILE.read_text(encoding="utf-8"))
    return value


def _scw_clock(**fields: Any) -> SessionLinkClock:
    return SessionLinkClock.model_validate(
        {"state": "host", "basis": "wall", "stamped_by": "host", **fields}
    )


def _scw_run_clock(**fields: Any) -> RunClock:
    return RunClock.model_validate(
        {
            "source": "usb:BOARD-0001",
            "device_id": "usb:BOARD-0001",
            "basis": "since_boot",
            "stamped_by": "device",
            **fields,
        }
    )


def test_the_fixture_equals_the_rows_built_here() -> None:
    assert _scw_file() == _scw_value(), (
        "session_links.json is stale. Rewrite it: SOLUS_WRITE_FIXTURES=1 uv run --no-sync python "
        "tests/test_session_clock_wire.py"
    )


def test_the_fixture_loads_back_through_the_strict_row() -> None:
    value = _scw_file()

    assert [SessionLinkOut.model_validate(row).model_dump(mode="json") for row in value] == value


def test_the_link_row_keeps_its_key_order_and_the_clock_states_seven_keys() -> None:
    value = _scw_file()

    assert list(SessionLinkOut.model_fields) == _SCW_LINK_KEYS
    assert list(SessionLinkClock.model_fields) == _SCW_CLOCK_KEYS
    for row in value:
        assert list(row) == _SCW_LINK_KEYS
        assert row["clock"] is None or list(row["clock"]) == _SCW_CLOCK_KEYS


def test_the_five_rows_state_the_five_clock_cases() -> None:
    host, aligned, estimating, as_sent, unresolved = _scw_file()

    assert (host["brain_id"], host["label"], host["delay_ms"]) == (
        str(_scw_id(1)),
        "bench computer",
        1.25,
    )
    assert (host["clock"]["state"], host["clock"]["offset_ms"]) == ("host", 0.0)
    assert aligned["clock"] == {
        "state": "aligned",
        "basis": "since_boot",
        "stamped_by": "device",
        "offset_ms": 1794128400123.5,
        "jitter_ms": 2.5,
        "method": "arrival_min",
        "measured_at": "2026-11-19T08:59:58.250000Z",
    }
    assert (aligned["wraps"], aligned["resets"]) == (1, 1)
    assert estimating["clock"] == {**dict.fromkeys(_SCW_CLOCK_KEYS), **_scw_head(estimating)}
    assert estimating["delay_ms"] is None
    assert (as_sent["clock"]["state"], as_sent["clock"]["stamped_by"]) == ("as_sent", "device")
    assert as_sent["delay_ms"] == 3012.5
    assert (unresolved["clock"], unresolved["resolved"]) == (None, False)


def _scw_head(row: dict[str, Any]) -> dict[str, Any]:
    clock: dict[str, Any] = row["clock"]
    assert (clock["state"], clock["basis"], clock["stamped_by"]) == (
        "estimating",
        "recorded",
        "unknown",
    )
    return {key: clock[key] for key in ("state", "basis", "stamped_by")}


@pytest.mark.parametrize(
    "fields",
    [
        {"state": "drifting"},
        {"basis": "gps"},
        {"stamped_by": "board"},
        {"measured_at": "2026-11-19T09:00:00"},
        {"jitter_ms": -0.5},
        {"offset_ms": float("inf")},
        {"method": "m" * 33},
        {"method": ""},
        {"skew_ms": 1.0},
    ],
    ids=str,
)
def test_a_link_clock_refuses_a_value_outside_its_shape(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _scw_clock(**fields)


def test_a_link_row_refuses_a_malformed_clock() -> None:
    with pytest.raises(ValidationError):
        SessionLinkOut.model_validate(
            {"source": "arm", "status": "connected", "packets": 0, "clock": {"offset_ms": 4}}
        )


def test_a_link_clock_takes_a_32_character_method_and_an_aware_instant() -> None:
    clock = _scw_clock(method="m" * 32, measured_at="2026-11-19T09:00:00+01:00")

    assert clock.method == "m" * 32
    assert clock.measured_at == datetime(2026, 11, 19, 8, 0, tzinfo=UTC)


def _scw_segments(count: int) -> list[dict[str, int]]:
    return [{"from_seq": n, "offset_us": n} for n in range(count)]


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"segments": _scw_segments(MAX_CLOCK_SEGMENTS + 1)}, id="segment-9"),
        pytest.param({"modulus_us": 3_000_000}, id="modulus-not-a-power"),
        pytest.param({"modulus_us": 2**41}, id="modulus-2^41"),
        pytest.param({"modulus_us": 2**19}, id="modulus-2^19"),
        pytest.param({"wraps": -1}, id="negative-wraps"),
        pytest.param({"resets": -1}, id="negative-resets"),
        pytest.param({"offset_us": MAX_SAFE_INT + 1}, id="offset-past-safe"),
        pytest.param({"jitter_us": -1}, id="negative-jitter"),
        pytest.param({"source": "s" * 257}, id="source-257"),
        pytest.param({"device_id": "d" * 513}, id="device-513"),
        pytest.param({"basis": "gps"}, id="basis"),
        pytest.param({"segments": [{"offset_us": 1, "seq": 2}]}, id="segment-extra-key"),
        pytest.param({"segments": [{"from_seq": -1, "offset_us": 1}]}, id="segment-seq"),
        pytest.param({"skew_us": 1}, id="extra-key"),
    ],
)
def test_a_run_clock_refuses_a_value_outside_its_shape(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _scw_run_clock(**fields)


@pytest.mark.parametrize("modulus", [2**20, 2**30, 2**32, 2**40, None], ids=str)
def test_a_run_clock_takes_a_power_of_two_modulus_from_2_20_to_2_40(modulus: int | None) -> None:
    assert _scw_run_clock(modulus_us=modulus).modulus_us == modulus


def test_a_run_clock_states_every_field_and_its_defaults() -> None:
    clock = _scw_run_clock(segments=_scw_segments(MAX_CLOCK_SEGMENTS)).model_dump(mode="json")

    assert list(clock) == [
        "source",
        "device_id",
        "basis",
        "stamped_by",
        "method",
        "offset_us",
        "jitter_us",
        "modulus_us",
        "wraps",
        "resets",
        "segments",
    ]
    assert (clock["wraps"], clock["resets"], clock["offset_us"]) == (0, 0, None)
    assert clock["segments"][0] == {"from_seq": 0, "offset_us": 0}
    assert (MAX_RUN_CLOCKS, MAX_CLOCK_SEGMENTS) == (64, 8)


def test_an_arrival_reads_its_wall_as_an_aware_utc_instant_exact_to_the_microsecond() -> None:
    at = datetime(2026, 11, 19, 9, 0, 0, 123457, tzinfo=UTC)
    wall_us = (at - _SCW_EPOCH) // timedelta(microseconds=1)
    arrival = Arrival(wall_us=wall_us, mono_ns=1_234_567_891)

    assert arrival.wall == at
    assert arrival.wall.utcoffset() == timedelta(0)
    assert arrival.mono_s == 1_234_567_891 / 1e9


def test_an_arrival_clock_reads_the_system_clocks_by_default() -> None:
    clock = ArrivalClock()

    assert (clock.wall_ns, clock.mono_ns) == (time.time_ns, time.monotonic_ns)


def test_the_session_clock_thresholds_are_the_frozen_values() -> None:
    assert (sct.WALL_WITHIN_US, sct.SINCE_BOOT_BEFORE_US, sct.HOST_STAMP_WITHIN_US) == (
        5_000_000,
        978_307_200_000_000,
        50_000,
    )
    assert datetime(2001, 1, 1, tzinfo=UTC) == _SCW_EPOCH + timedelta(
        microseconds=sct.SINCE_BOOT_BEFORE_US
    )
    assert (sct.SETTLE_PACKETS, sct.SETTLE_MIN_US, sct.SETTLE_MAX_US) == (8, 500_000, 2_000_000)
    assert (sct.SETTLE_MAX_PACKETS, sct.SESSION_HELD_MAX) == (256, 1024)
    assert (sct.ENVELOPE_SECONDS, sct.SLEW_DIVISOR, sct.JUMP_US) == (10, 100, 1_000_000)
    assert (sct.WRAP_MIN_BITS, sct.WRAP_MAX_BITS, sct.WRAP_TOLERANCE_US) == (20, 40, 50_000)
    assert (sct.RESTART_SEQ_BELOW, sct.MAX_CLOCK_DEVICES, sct.DELAY_SAMPLES) == (16, 256, 256)
    assert sct.ARRIVAL_METHOD == "arrival_min"


def test_the_clock_types_import_no_session_manager() -> None:
    code = (
        "import sys, solus_api.livebench.session_clock_types, "
        "solus_api.livebench.runs.run_clock_types; "
        "assert 'solus_api.livebench.sessions' not in sys.modules"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=60)

    assert done.returncode == 0, done.stderr.decode()


if __name__ == "__main__":
    if os.environ.get(_SCW_WRITE) != "1":
        raise SystemExit(f"set {_SCW_WRITE}=1 to rewrite the fixture file")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("session_clock_wire").info("wrote %s", _scw_write())
