"""SOLUSDEV-330 P3: a run's readers on placed packets (P3 spec, card P3-08; the design note's 19).

A board that stamps its packets with the time since it booted is placed on its session's time
axis before anything stores it; the run keeps the board's own time beside it (`producer_at`).
Every reader of a run reads `timestamp` only, so a run of such a board beside a host-clocked
source reads as one: the window counts both from the run's start, two runs compare on elapsed
axis time, a baseline's rate is the board's real rate across its 32-bit counter's wrap, and the
stall analysis finds the same stall as on a run with wall times. Built manifests, no database.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from solus_api.livebench.runs import analysis
from solus_api.livebench.runs.baseline_setting import _channel_band
from solus_api.livebench.runs.models import RecordedPacket, RunManifest
from solus_api.livebench.runs.run_signal_reader import ManifestSignalReader
from solus_api.models import GraphEntity

_RPR_START = datetime(2026, 11, 19, 9, 0, tzinfo=UTC)
_RPR_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_RPR_ROBOT = uuid.UUID(int=0x5401)
_RPR_ELBOW = uuid.UUID(int=0x5402)
_RPR_WRIST = uuid.UUID(int=0x5403)
_RPR_BOARD = "usb:BOARD-0001"
_RPR_HOST = "arm/wrist"
#: The board: 100 packets at 50 Hz from 100 ms after the run's start; its 32-bit `micros()`
#: reads 1 s before its wrap at the first one, so it wraps halfway.
_RPR_BOARD_PACKETS = 100
_RPR_BOARD_STEP_MS = 20
_RPR_BOARD_FIRST_MS = 100
_RPR_WRAP_US = 2**32


def _rpr_board(start: datetime, boot_us: int, position: float) -> list[RecordedPacket]:
    """The board's packets: on the axis from `start`, its own clock from `boot_us`."""
    packets = []
    for k in range(_RPR_BOARD_PACKETS):
        elapsed = timedelta(milliseconds=_RPR_BOARD_FIRST_MS + k * _RPR_BOARD_STEP_MS)
        raw_us = (boot_us + k * _RPR_BOARD_STEP_MS * 1000) % _RPR_WRAP_US
        packets.append(
            RecordedPacket(
                device_id=_RPR_BOARD,
                timestamp=start + elapsed,
                seq=k,
                values={"current": 2.1, "position": position + (k % 3) * 0.1, "command": 100.0},
                units={"current": "A", "position": "deg", "command": "deg"},
                producer_at=_RPR_EPOCH + timedelta(microseconds=raw_us),
            )
        )
    return packets


def _rpr_host(start: datetime) -> list[RecordedPacket]:
    """A host-clocked source: 20 packets at 10 Hz from 50 ms after `start`, stored as sent."""
    return [
        RecordedPacket(
            device_id=_RPR_HOST,
            timestamp=start + timedelta(milliseconds=50 + k * 100),
            values={"angle": float(k)},
            units={"angle": "deg"},
        )
        for k in range(20)
    ]


def _rpr_parts() -> list[dict[str, Any]]:
    elbow = {
        "entity_id": str(_RPR_ELBOW),
        "name": "elbow",
        "device_id": _RPR_BOARD,
        "current_signal": "current",
        "position_signal": "position",
        "command_signal": "command",
        "stall_current_a": 2.0,
        "position_min": -90,
        "position_max": 90,
        "position_unit": "deg",
    }
    return [elbow, {"entity_id": str(_RPR_WRIST), "name": "wrist", "device_id": _RPR_HOST}]


def _rpr_run(
    start: datetime = _RPR_START,
    *,
    boot_us: int = _RPR_WRAP_US - 1_000_000,
    position: float = 0.0,
    placed: bool = True,
) -> RunManifest:
    """A run of the board beside the host source. `placed=False`: the same run as if the
    board's packets had come with wall times (no `producer_at`)."""
    board = _rpr_board(start, boot_us, position)
    if not placed:
        board = [packet.model_copy(update={"producer_at": None}) for packet in board]
    return RunManifest.model_validate(
        {
            "robot_id": str(_RPR_ROBOT),
            "started_at": start,
            "parts": _rpr_parts(),
            "packets": [*board, *_rpr_host(start)],
        }
    )


def test_the_board_wraps_its_own_clock_inside_the_run() -> None:
    """The fixture is what it says: producer times in 1970, falling once (the wrap)."""
    times = [p.producer_at for p in _rpr_run().packets if p.device_id == _RPR_BOARD]

    assert all(at is not None and at.year == 1970 for at in times)
    falls = [k for k in range(1, len(times)) if times[k] < times[k - 1]]  # type: ignore[operator]
    assert falls == [50]


async def test_the_runs_window_counts_both_parts_from_its_start() -> None:
    run = _rpr_run()

    window = await ManifestSignalReader().window(
        GraphEntity(attrs={}),
        run,
        part_ids=[_RPR_ELBOW, _RPR_WRIST],
        signals=["position", "angle"],
        from_ms=None,
        to_ms=None,
        points=209,
    )

    assert window.t0 is None and window.bucket_ms == 10
    first = {series.device_id: series.t_ms[0] for series in window.series}
    last = {series.device_id: series.t_ms[-1] for series in window.series}
    assert first == {_RPR_BOARD: 100, _RPR_HOST: 50}
    assert last == {_RPR_BOARD: 100 + 99 * 20, _RPR_HOST: 50 + 19 * 100}


def test_two_runs_compare_on_elapsed_axis_time() -> None:
    """A second run an hour later, its board booted afresh (no wrap) and its position 1 deg
    higher: every board sample aligns with the first run's, and only the position differs."""
    baseline = _rpr_run()
    candidate = _rpr_run(_RPR_START + timedelta(hours=1), boot_us=3_000_000, position=1.0)

    result = analysis.compare(baseline, candidate)

    assert result["insufficient"] == []
    assert [(d["device_id"], d["signal"]) for d in result["divergences"]] == [
        (_RPR_BOARD, "position")
    ]
    moved = result["divergences"][0]
    assert moved["aligned_samples"] == _RPR_BOARD_PACKETS
    assert moved["max_difference"] == pytest.approx(1.0)


async def test_a_baseline_reads_the_boards_real_rate_across_its_wrap() -> None:
    run = _rpr_run()
    record = GraphEntity(attrs={"summary": {"status": "completed"}})

    samples = await ManifestSignalReader().channel_samples(record, run, _RPR_BOARD, "position")
    band = _channel_band(samples, uuid.uuid4())

    assert band is not None and band.n == _RPR_BOARD_PACKETS
    assert band.hz == pytest.approx(50.0)
    assert samples.first_at == _RPR_START + timedelta(milliseconds=100)


def test_the_stall_analysis_finds_the_same_stall_on_the_axis_as_on_wall_times() -> None:
    placed, walled = analysis.findings(_rpr_run()), analysis.findings(_rpr_run(placed=False))

    assert placed == walled
    (card,) = placed["findings"]
    assert card["entity_id"] == str(_RPR_ELBOW)
    started = datetime.fromisoformat(card["evidence"]["window_start"])
    assert _RPR_START <= started < _RPR_START + timedelta(seconds=3)
