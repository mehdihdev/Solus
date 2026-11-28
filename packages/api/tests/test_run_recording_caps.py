"""SOLUSDEV-330 P4-13: the recording caps (decision 21; P4 spec 1.7 C4 and K5).

512 MiB a session: past it the segments stop, the overview and the sample go on, and the run
reads `truncated` with `stopped_at`, `stop_reason` and the messages no segment holds; the cap is
announced once (`bench.recording_cap_reached`). 20 GiB a project, summed from the live run
records' `recording.bytes`: a Record at the cap starts overview-only, says so in its start answer
and its `recording`, and announces it with `bench.run_started`. Nothing is deleted.
"""

from __future__ import annotations

import asyncio
import random
import uuid
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from solus_api.graph.packet import MAX_SIGNALS_PER_PACKET, TelemetryPacket
from solus_api.graph.telemetry import IngestedPacket
from solus_api.livebench.runs import run_recorder, store
from solus_api.livebench.runs.capture import RunCaptureManager
from solus_api.livebench.runs.models import RunManifest, RunSummary
from solus_api.livebench.runs.recording_types import PROJECT_RECORDING_CAP, RunRecording
from solus_api.livebench.runs.run_recorder import RECORDING_CAP_REACHED
from solus_api.livebench.runs.run_recording_service import RUN_STARTED_EVENT
from solus_api.models import GraphEntity, utcnow
from sqlalchemy.ext.asyncio import AsyncSession
from test_run_recording_service import _events, _loaded, _part_session, _RrsRig, _stream
from test_run_recording_service import rig as rig
from test_run_subject import _lone_part

_TCP_REF = "usb:CAPS-0013"
_TCP_PACKETS = 4000


async def _tcp_session(rig: _RrsRig, db: AsyncSession) -> uuid.UUID:
    part = await _lone_part(db, rig.project, "caps board", _TCP_REF)
    return (await _part_session(rig, part)).id


def _tcp_item(rig: _RrsRig, session_id: uuid.UUID, n: int, noise: random.Random) -> IngestedPacket:
    """A packet of 64 signals of noise (zstd cannot shrink it much), 10 ms after the last."""
    values = {f"s{k:02d}": noise.random() for k in range(MAX_SIGNALS_PER_PACKET)}
    at = utcnow() + timedelta(milliseconds=10 * n)
    packet = TelemetryPacket(device_id=_TCP_REF, timestamp=at, values=values, units={})
    return IngestedPacket(rig.project, session_id, packet, None, uuid.uuid4(), None)


async def _tcp_record(db: AsyncSession, run_id: uuid.UUID) -> GraphEntity:
    record = await db.get(GraphEntity, run_id, populate_existing=True)
    assert record is not None
    return record


async def test_the_session_cap_stops_the_segments_and_the_run_goes_on(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_recorder, "SESSION_RECORDING_CAP", 1024 * 1024)
    manager = RunCaptureManager(rig.maker, rig.captures.artifacts, rig.manager, spool_dir=tmp_path)
    session_id = await _tcp_session(rig, db)
    run = await rig.start([session_id], "Capped", deps=replace(rig.deps, captures=manager))
    capture = manager.active[run.id]
    assert capture.recorder is not None
    noise = random.Random(13)
    for n in range(_TCP_PACKETS):
        manager.ingest(_tcp_item(rig, session_id, n, noise))
        if n % 500 == 499:
            await asyncio.sleep(0.05)  # a board's pace: the writer keeps up

    async with asyncio.timeout(30):
        while (totals := capture.recorder.totals) is None or totals.stop_reason is None:
            await asyncio.sleep(0.05)
    await manager.persist(capture, final=False)  # the checkpoint that sees the cap
    await manager.persist(capture, final=False)  # and one more: announced once
    stopped = await manager.stop(run.id)

    recording = RunRecording.model_validate((await _tcp_record(db, run.id)).attrs["recording"])
    assert (recording.stop_reason, recording.stopped_at is not None) == ("session_cap", True)
    assert recording.segments and recording.bytes >= 1024 * 1024
    assert recording.dropped > 0 and recording.written + recording.dropped == _TCP_PACKETS
    assert stopped is not None and stopped.status == "truncated"
    assert (stopped.drop_count, stopped.recorded_count) == (recording.dropped, _TCP_PACKETS)
    manifest = await _loaded(db, rig, run.id)
    assert manifest.overview[0].count == _TCP_PACKETS  # the overview went on
    assert recording.stopped_at is not None
    assert manifest.packets[-1].timestamp > recording.stopped_at  # and so did the sample
    reached = await _events(db, rig, RECORDING_CAP_REACHED)
    assert reached == [{"run_id": str(run.id), "cap": "session", "bytes": reached[0]["bytes"]}]
    assert reached[0]["bytes"] >= 1024 * 1024


async def _tcp_seeded(db: AsyncSession, rig: _RrsRig, used: int) -> GraphEntity:
    """A finished run of the project whose segments hold `used` bytes."""
    info = RunSummary(
        id=uuid.uuid4(),
        robot_id=uuid.uuid4(),
        name="Earlier",
        origin="live",
        status="completed",
        started_at=utcnow() - timedelta(days=1),
    )
    record = store.new_record(rig.project, info, rig.alice.id)
    db.add(record)
    await db.flush()
    manifest = RunManifest(robot_id=info.robot_id, started_at=info.started_at)
    recording = RunRecording(mode="full", bytes=used)
    await store.save(
        db,
        rig.captures.artifacts,
        record,
        info,
        manifest,
        rig.alice.id,
        final=True,
        recording=recording,
    )
    return record


async def test_a_project_at_its_cap_records_overview_only_and_says_so(
    rig: _RrsRig, db: AsyncSession
) -> None:
    half = PROJECT_RECORDING_CAP // 2
    earlier = [await _tcp_seeded(db, rig, half), await _tcp_seeded(db, rig, half)]
    session_id = await _tcp_session(rig, db)

    run = await rig.start([session_id], "Over")

    assert run.recording_mode == "overview_only"
    recording = RunRecording.model_validate((await _tcp_record(db, run.id)).attrs["recording"])
    assert (recording.mode, recording.overview_only_reason) == ("overview_only", "project_cap")
    reached = await _events(db, rig, RECORDING_CAP_REACHED)
    assert reached == [{"run_id": str(run.id), "cap": "project", "bytes": PROJECT_RECORDING_CAP}]
    started = await _events(db, rig, RUN_STARTED_EVENT)
    assert [event["run_id"] for event in started] == [str(run.id)]
    for n in range(3):
        await _stream(rig, session_id, _TCP_REF, None, **{"board.position": float(n)})

    stopped = await rig.stop(run_id=run.id)

    assert (stopped.status, stopped.drop_count, stopped.recorded_count) == ("truncated", 3, 3)
    final = RunRecording.model_validate((await _tcp_record(db, run.id)).attrs["recording"])
    assert final.segments == [] and final.dropped == 3 and len(final.gaps) == 1
    assert len((await _loaded(db, rig, run.id)).overview) == 1
    for record in earlier:  # nothing is deleted
        kept = await _tcp_record(db, record.id)
        assert kept.deleted_at is None and kept.attrs["recording"]["bytes"] == half


async def test_a_project_under_its_cap_records_full(rig: _RrsRig, db: AsyncSession) -> None:
    await _tcp_seeded(db, rig, PROJECT_RECORDING_CAP - 1)
    session_id = await _tcp_session(rig, db)

    run = await rig.start([session_id], "Under")

    assert run.recording_mode == "full"
    assert await _events(db, rig, RECORDING_CAP_REACHED) == []
    await rig.stop(run_id=run.id)
