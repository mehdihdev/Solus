"""SOLUSDEV-330 P3: the version-2 run manifest (P3 spec section 1.3; docs/api/bench-runs.md).

A run now writes `schema_version: 2` with a `clocks` table and packets that may keep their
producer's own time (`producer_at`); a version-1 manifest still loads and keeps its version. A
manifest built from plain telemetry packets (the simulator's runs, the twin's run, many tests)
lifts them into recorded packets, at construction and on assignment. A reader's copy
(`without_hidden`) drops the clock rows of every device whose packets it drops. No database.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError
from solus_api.graph.packet import TelemetryPacket
from solus_api.livebench.runs.models import (
    RecordedPacket,
    RunManifest,
    encode_manifest,
    parse_manifest,
)
from solus_api.livebench.runs.run_clock_types import MAX_RUN_CLOCKS, RunClock, RunClockSegment
from solus_api.livebench.runs.run_visibility import without_hidden

_RMV_START = datetime(2026, 11, 19, 9, 0, tzinfo=UTC)
_RMV_ROBOT = uuid.UUID(int=0x5301)
_RMV_ELBOW = uuid.UUID(int=0x5302)
_RMV_WRIST = uuid.UUID(int=0x5303)


def _rmv_packet(device: str, second: float = 0.0) -> TelemetryPacket:
    return TelemetryPacket(
        device_id=device, timestamp=_RMV_START + timedelta(seconds=second), values={"q": 1.0}
    )


def _rmv_clock(device: str) -> RunClock:
    return RunClock(
        source="usb:BOARD-0001",
        device_id=device,
        basis="since_boot",
        stamped_by="device",
        method="arrival_min",
        offset_us=1_763_542_800_000_000,
        jitter_us=800,
        modulus_us=2**32,
        wraps=1,
        resets=1,
        segments=[RunClockSegment(from_seq=0, offset_us=1_763_542_800_000_000)],
    )


def _rmv_part(entity: uuid.UUID, device: str) -> dict[str, Any]:
    return {"entity_id": str(entity), "name": f"part {device}", "device_id": device}


def _rmv_v1() -> bytes:
    """A manifest as a build before P3 stored it."""
    stored = {
        "schema_version": 1,
        "robot_id": str(_RMV_ROBOT),
        "started_at": _RMV_START.isoformat(),
        "packets": [_rmv_packet("arm/elbow").model_dump(mode="json")],
        "parts": [_rmv_part(_RMV_ELBOW, "arm/elbow")],
    }
    return json.dumps(stored).encode()


def test_a_version_1_manifest_loads_and_keeps_version_1() -> None:
    loaded = parse_manifest(_rmv_v1())

    assert loaded.schema_version == 1 and loaded.clocks == []
    assert isinstance(loaded.packets[0], RecordedPacket) and loaded.packets[0].producer_at is None
    dumped = json.loads(encode_manifest(loaded))
    assert dumped["schema_version"] == 1
    assert "producer_at" not in dumped["packets"][0]


def test_a_new_manifest_writes_version_3_with_an_empty_clock_table() -> None:
    made = RunManifest(robot_id=_RMV_ROBOT, started_at=_RMV_START)

    dumped = made.model_dump(mode="json")

    assert (dumped["schema_version"], dumped["clocks"]) == (3, [])
    # `routine` (SOLUSDEV-326 P8, merged in) follows the version-3 keys and is null here
    assert list(dumped)[-2:] == ["revisions", "routine"] and dumped["routine"] is None


def test_a_version_this_build_does_not_know_is_refused() -> None:
    stored = {**json.loads(_rmv_v1()), "schema_version": 4}

    with pytest.raises(ValidationError):
        parse_manifest(json.dumps(stored).encode())


def test_plain_packets_given_to_a_manifest_are_lifted_into_recorded_packets() -> None:
    """`sim_runs.py` and `analysis.twin_run` build manifests from telemetry packets."""
    given = [_rmv_packet("arm/elbow", 0.0), _rmv_packet("arm/elbow", 1.0)]

    made = RunManifest(robot_id=_RMV_ROBOT, started_at=_RMV_START, packets=given)

    assert all(type(packet) is RecordedPacket for packet in made.packets)
    assert [packet.timestamp for packet in made.packets] == [p.timestamp for p in given]
    assert [packet.producer_at for packet in made.packets] == [None, None]
    assert [packet.model_dump() for packet in made.packets] == [p.model_dump() for p in given]


def test_plain_packets_assigned_to_a_manifest_are_lifted_too() -> None:
    made = RunManifest(robot_id=_RMV_ROBOT, started_at=_RMV_START)
    given: list[Any] = [_rmv_packet("arm/wrist", 2.0)]  # a plain packet, lifted at runtime

    made.packets = given

    assert type(made.packets[0]) is RecordedPacket
    assert made.packets[0].model_dump() == given[0].model_dump()


def test_a_recorded_packet_dumps_producer_at_only_when_it_has_one() -> None:
    producer = datetime(1970, 1, 1, 1, 11, tzinfo=UTC)
    placed = RecordedPacket(
        device_id="usb:BOARD-0001",
        timestamp=_RMV_START,
        values={"q": 1.0},
        producer_at=producer,
    )
    host = RecordedPacket(device_id="usb:BOARD-0002", timestamp=_RMV_START, values={"q": 1.0})

    assert placed.model_dump(mode="json")["producer_at"] == "1970-01-01T01:11:00Z"
    assert "producer_at" not in host.model_dump(mode="json")
    assert "producer_at" not in host.model_dump_json()
    with pytest.raises(ValidationError):
        RecordedPacket(
            device_id="usb:BOARD-0001",
            timestamp=_RMV_START,
            values={"q": 1.0},
            producer_at=datetime(1970, 1, 1),  # not an instant: no timezone
        )


def test_a_manifest_round_trips_its_clocks_and_producer_times() -> None:
    packet = RecordedPacket(
        device_id="usb:BOARD-0001",
        timestamp=_RMV_START,
        values={"q": 1.0},
        producer_at=datetime(1970, 1, 1, tzinfo=UTC),
    )
    made = RunManifest(
        robot_id=_RMV_ROBOT,
        started_at=_RMV_START,
        packets=[packet],
        clocks=[_rmv_clock("usb:BOARD-0001")],
    )

    loaded = parse_manifest(encode_manifest(made))

    assert loaded == made and loaded.schema_version == 3


def test_the_clock_table_takes_64_rows_and_refuses_65() -> None:
    rows = [_rmv_clock(f"usb:BOARD-{index:04d}") for index in range(MAX_RUN_CLOCKS + 1)]

    kept = RunManifest(robot_id=_RMV_ROBOT, started_at=_RMV_START, clocks=rows[:MAX_RUN_CLOCKS])

    assert len(kept.clocks) == 64
    with pytest.raises(ValidationError):
        RunManifest(robot_id=_RMV_ROBOT, started_at=_RMV_START, clocks=rows)


def test_a_readers_copy_drops_the_clock_rows_of_the_devices_it_drops() -> None:
    """A hidden part's device, and a device given as the recorder's alone, leave with their
    packets; the other rows stay."""
    made = RunManifest.model_validate(
        {
            "robot_id": str(_RMV_ROBOT),
            "started_at": _RMV_START,
            "parts": [_rmv_part(_RMV_ELBOW, "arm/elbow"), _rmv_part(_RMV_WRIST, "arm/wrist")],
            "packets": [_rmv_packet(device) for device in ("arm/elbow", "arm/wrist", "raw/0")],
            "clocks": [_rmv_clock(device) for device in ("arm/elbow", "arm/wrist", "raw/0")],
        }
    )

    read = without_hidden(made, frozenset({_RMV_ELBOW}), frozenset({"raw/0"}))
    unhidden = without_hidden(made, frozenset())

    assert [row.device_id for row in read.clocks] == ["arm/wrist"]
    assert [packet.device_id for packet in read.packets] == ["arm/wrist"]
    assert [row.device_id for row in unhidden.clocks] == ["arm/elbow", "arm/wrist", "raw/0"]
    assert [row.device_id for row in made.clocks] == ["arm/elbow", "arm/wrist", "raw/0"]
