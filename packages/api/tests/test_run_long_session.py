"""SOLUSDEV-330 P4-13: a long session is recorded whole (P4 spec 1.6, 1.7; decision 21).

Ten minutes at 100 Hz on 14 parts (840,000 packets of six signals each) go through a real
session's tap and the telemetry plumbing, on an arrival clock that follows the packets, into a
real spool. The test paces the feed the way a board's link would: every 10,000 packets it waits
until the writer has taken what it was handed, so the 16,384-message queue is never outrun by a
loop that feeds faster than any board. The run is never cut short: its manifest (the sample and
the overview) stays under 8 MiB with at most 10,000 packets, and its segments hold every one of
the 840,000 messages.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fixtures.session_clocks import FrameArrivalClock
from solus_api.graph.packet import TelemetryPacket
from solus_api.livebench.runs import run_overview
from solus_api.livebench.runs.models import MAX_BYTES, MAX_PACKETS, encode_manifest
from solus_api.livebench.runs.recording_reader import ReadTally, iter_segment
from solus_api.livebench.runs.recording_types import RunRecording
from solus_api.models import GraphEntity, utcnow
from sqlalchemy.ext.asyncio import AsyncSession
from test_run_recording_service import _loaded, _RrsRig, _session, _stream
from test_run_recording_service import rig as rig
from test_run_subject import _lone_part

_TLS_PARTS = [f"servo-{n:02d}" for n in range(1, 15)]
_TLS_SIGNALS = {
    "position": "deg",
    "velocity": "deg/s",
    "current": "A",
    "voltage": "V",
    "temperature": "C",
    "load": "%",
}
_TLS_HZ = 100
_TLS_SECONDS = 600
_TLS_TOTAL = len(_TLS_PARTS) * _TLS_HZ * _TLS_SECONDS
_TLS_PACE = 10_000
_TLS_PACE_LIMIT = 30.0


async def _tls_drained(rig: _RrsRig, run_id: uuid.UUID) -> None:
    """Wait until the writer has taken everything it was handed (a board's link pace)."""
    capture = rig.captures.active[run_id]
    assert capture.recorder is not None
    async with asyncio.timeout(_TLS_PACE_LIMIT):
        while True:
            totals = capture.recorder.totals
            assert totals is not None
            if totals.queued == totals.written + totals.dropped:
                return
            await asyncio.sleep(0.01)


def _tls_packet(device: str, at: datetime, k: int) -> TelemetryPacket:
    values = {name: float((k + index) % 1000) / 10 for index, name in enumerate(_TLS_SIGNALS)}
    return TelemetryPacket(
        device_id=device,
        timestamp=at,
        seq=k,
        values=values,
        units=_TLS_SIGNALS,
    )


def _tls_wall(frame: FrameArrivalClock) -> datetime:
    """The arrival clock's wall time: what the overview's span ends at (O5)."""
    return datetime.fromtimestamp(0, UTC) + timedelta(microseconds=frame.clock.wall_ns() // 1000)


async def _tls_parts_session(rig: _RrsRig, db: AsyncSession) -> uuid.UUID:
    """One session of 14 lone parts, each streaming on its own device, every device resolved."""
    session = await _session(rig, None, provider="serial")
    for device in _TLS_PARTS:
        part = await _lone_part(db, rig.project, f"long {device}", device)
        await _stream(rig, session.id, device, part.id, **{"board.position": 0.0})
    assert len(rig.manager.get(rig.project, session.id).part_ids) == len(_TLS_PARTS)
    return session.id


async def test_ten_minutes_at_100_hz_on_14_parts_are_recorded_whole(
    rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    began = time.monotonic()
    wall_at = utcnow()
    frame = FrameArrivalClock(wall_at)
    rig.manager.clock = frame.clock
    monkeypatch.setattr(run_overview, "_ro_wall_now", lambda: _tls_wall(frame))
    session_id = await _tls_parts_session(rig, db)
    run = await rig.start([session_id], "Long")
    capture = rig.captures.active[run.id]
    assert capture.start_bytes > 0
    tap = rig.conns[session_id].tap

    fed = 0
    for k in range(_TLS_HZ * _TLS_SECONDS):
        offset = (k + 1) / _TLS_HZ
        frame.move_to(offset)
        at = wall_at + timedelta(seconds=offset)
        for device in _TLS_PARTS:
            await tap(_tls_packet(device, at, k))
            fed += 1
            if fed % _TLS_PACE == 0:
                await _tls_drained(rig, run.id)

    stopped = await rig.stop(run_id=run.id)
    record = await db.get(GraphEntity, run.id, populate_existing=True)
    assert record is not None
    recording = RunRecording.model_validate(record.attrs["recording"])
    manifest = await _loaded(db, rig, run.id)

    encoded = len(encode_manifest(manifest))
    assert encoded < MAX_BYTES and len(manifest.packets) <= MAX_PACKETS
    parts = {part.entity_id for part in manifest.parts}
    assert len(parts) == 14 and {part.device_id for part in manifest.parts} == set(_TLS_PARTS)
    assert parts <= {snapshot.entity_id for snapshot in manifest.snapshots}
    assert parts <= {revision.subject_id for revision in manifest.revisions}
    assert set(manifest.devices) == set(_TLS_PARTS)  # every device maps to a part
    assert len(manifest.overview) == 14 * 6
    assert {row.device_id for row in manifest.overview} == set(_TLS_PARTS)
    assert capture.overview.beyond_span == 0
    assert (stopped.status, stopped.recorded_count, stopped.drop_count) == (
        "completed",
        _TLS_TOTAL,
        0,
    )
    held = 0
    everyone = frozenset(_TLS_PARTS)
    for segment in recording.segments:
        data = await rig.captures.artifacts.get(str(segment.artifact_id))
        tally = ReadTally()
        held += sum(
            1 for _ in iter_segment(data, devices=everyone, placed=frozenset(), tally=tally)
        )
    assert held == recording.written == _TLS_TOTAL
    took = time.monotonic() - began
    print(  # noqa: T201 - the live proof compares these numbers (P4 spec section 5, step 14)
        f"long session: segments={len(recording.segments)} bytes={recording.bytes} "
        f"bytes_per_message={recording.bytes / _TLS_TOTAL:.2f} manifest={encoded} "
        f"sample_cell_ms={manifest.sample_cell_ms} seconds={took:.1f}"
    )
    assert took < 240
