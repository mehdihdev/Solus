"""SOLUSDEV-330 P4-13: the recorder in the capture (P4 spec 1.7, K0 to K6; 1.3).

A recorded run takes every packet at full rate into MCAP segments; its manifest (version 3) is
the run's sample, its overview, its device list and the segments the record lists. A run is
never ended by a size: a loss is counted (`drop_count`, `recording.gaps`) and decides
`truncated` at the final save, after `interrupted`. A stop finishes the recorder before the
final save and pops the capture after its commit; a failed checkpoint closes the writer,
uploads what closed and deletes the spool files. `on_stopped` is called once per stop of a
recorded session, never for a simulator's run.

The bench is the recording service's own rig (a real session manager, the test database, no
device opened); captures that need a short checkpoint use their own manager over its sessions,
and every manager here spools under the test's own directory.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from solus_api.graph import codec
from solus_api.graph.packet import MAX_SIGNALS_PER_PACKET, TelemetryPacket
from solus_api.graph.telemetry import IngestedPacket
from solus_api.livebench.runs import capture as capture_module
from solus_api.livebench.runs import recording_writer, run_recorder, run_recording_service, store
from solus_api.livebench.runs.capture import (
    _SAMPLE_BUDGET,
    DEVICES_RESERVE,
    Capture,
    RunCaptureManager,
)
from solus_api.livebench.runs.models import (
    MAX_BYTES,
    RunFinding,
    RunManifest,
    RunSummary,
    SimRunInfo,
    encode_manifest,
)
from solus_api.livebench.runs.recording_reader import ReadTally, iter_segment
from solus_api.livebench.runs.recording_types import (
    MAX_OCCURRENCES,
    FindingOccurrence,
    RunRecording,
)
from solus_api.livebench.runs.run_clock_types import RunClock
from solus_api.models import Artifact, GraphEntity, utcnow
from sqlalchemy.ext.asyncio import AsyncSession
from test_run_recording_service import _loaded, _part_session, _RrsRig, _stream
from test_run_recording_service import rig as rig
from test_run_subject import _lone_part

_TCV_REF = "usb:CAPTURE-V3-0013"
_TCV_OTHER = "usb:CAPTURE-V3-OTHER-0013"


# ── the bench ────────────────────────────────────────────────────────────────────────────────


def _tcv_manager(rig: _RrsRig, spool: Path, *, every: float = 2) -> RunCaptureManager:
    """A capture manager over the rig's sessions with its own checkpoint interval and spool."""
    return RunCaptureManager(
        rig.maker, rig.captures.artifacts, rig.manager, checkpoint_seconds=every, spool_dir=spool
    )


async def _tcv_start(
    rig: _RrsRig, db: AsyncSession, manager: RunCaptureManager | None = None, **options: Any
) -> tuple[store.RunRead, uuid.UUID]:
    """Alice records her lone part's session: the start answer and the session's id."""
    part = await _lone_part(db, rig.project, "v3 board", _TCV_REF)
    session = await _part_session(rig, part)
    deps = rig.deps if manager is None else replace(rig.deps, captures=manager)
    return await rig.start([session.id], "V3", deps=deps, **options), session.id


def _tcv_item(
    rig: _RrsRig,
    session_id: uuid.UUID,
    at: datetime,
    *,
    device: str = _TCV_REF,
    values: dict[str, float] | None = None,
) -> IngestedPacket:
    packet = TelemetryPacket(
        device_id=device, timestamp=at, values=values or {"board.position": 1.0}, units={}
    )
    return IngestedPacket(rig.project, session_id, packet, None, uuid.uuid4(), None)


def _tcv_feed(
    manager: RunCaptureManager, rig: _RrsRig, session_id: uuid.UUID, count: int, **kw: Any
) -> datetime:
    """`count` packets 10 ms apart from now; the time of the last."""
    at = utcnow()
    for n in range(count):
        manager.ingest(_tcv_item(rig, session_id, at + timedelta(milliseconds=10 * n), **kw))
    return at + timedelta(milliseconds=10 * (count - 1))


async def _tcv_record(db: AsyncSession, run_id: uuid.UUID) -> GraphEntity:
    record = await db.get(GraphEntity, run_id, populate_existing=True)
    assert record is not None
    return record


async def _tcv_recording(db: AsyncSession, run_id: uuid.UUID) -> RunRecording:
    return RunRecording.model_validate((await _tcv_record(db, run_id)).attrs["recording"])


async def _tcv_messages(db: AsyncSession, rig: _RrsRig, recording: RunRecording) -> list[str]:
    """The device of every message the run's segments hold, read back from the store."""
    devices: list[str] = []
    for segment in recording.segments:
        artifact = await db.get(Artifact, segment.artifact_id)
        assert artifact is not None
        data = await rig.captures.artifacts.get(str(artifact.id))
        everyone = frozenset({_TCV_REF, _TCV_OTHER, *(f"usb:{n}" for n in range(4096))})
        tally = ReadTally()
        devices += [
            p.device_id
            for p in iter_segment(data, devices=everyone, placed=frozenset(), tally=tally)
        ]
    return devices


async def _tcv_until(condition: Any, seconds: float = 10) -> None:
    async with asyncio.timeout(seconds):
        while not condition():
            await asyncio.sleep(0.02)


# ── version 3 ────────────────────────────────────────────────────────────────────────────────


async def test_a_run_writes_version_3_with_devices_overview_sample_and_segments(
    rig: _RrsRig, db: AsyncSession
) -> None:
    run, session_id = await _tcv_start(rig, db)
    for n in range(5):
        await _stream(rig, session_id, _TCV_REF, None, **{"board.position": float(n)})

    stopped = await rig.stop(run_id=run.id)
    manifest = await _loaded(db, rig, run.id)
    recording = await _tcv_recording(db, run.id)

    assert manifest.schema_version == 3
    assert manifest.devices == [_TCV_REF]
    (row,) = manifest.overview
    assert (row.device_id, row.signal, row.count, row.min, row.max) == (
        _TCV_REF,
        "board.position",
        5,
        0.0,
        4.0,
    )
    assert manifest.overview_bucket_ms > 0 and manifest.sample_cell_ms == 0
    assert [p.values["board.position"] for p in manifest.packets] == [0.0, 1.0, 2.0, 3.0, 4.0]
    assert manifest.segments and manifest.segments == recording.segments
    assert (recording.mode, recording.written, recording.dropped) == ("full", 5, 0)
    assert (stopped.status, stopped.recorded_count, stopped.drop_count) == ("completed", 5, 0)
    assert await _tcv_messages(db, rig, recording) == [_TCV_REF] * 5


async def test_recorded_count_counts_every_packet_taken_past_the_sample(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path
) -> None:
    manager = _tcv_manager(rig, tmp_path)
    run, session_id = await _tcv_start(rig, db, manager)
    capture = manager.active[run.id]
    capture.sample = type(capture.sample)(capture.info.started_at, 700)  # room for one packet

    _tcv_feed(manager, rig, session_id, 40)
    stopped = await manager.stop(run.id)

    assert stopped is not None
    assert (stopped.recorded_count, stopped.packet_count) == (40, 1)
    assert (stopped.status, stopped.drop_count) == ("completed", 0)
    await manager.aclose()


async def test_a_stop_finishes_the_recorder_before_the_final_save_and_pops_after_it(
    rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, session_id = await _tcv_start(rig, db)
    await _stream(rig, session_id, _TCV_REF, None, **{"board.position": 1.0})
    seen: list[tuple[bool, int]] = []
    saved = store.save

    async def watched(*args: Any, **kwargs: Any) -> None:
        if kwargs["final"]:
            recording: RunRecording = kwargs["recording"]
            seen.append((rig.captures.contains(run.id), len(recording.segments)))
        await saved(*args, **kwargs)

    monkeypatch.setattr(store, "save", watched)
    await rig.stop(run_id=run.id)

    assert seen == [(True, 1)]  # the segments uploaded, the capture still held
    assert not rig.captures.contains(run.id)


async def test_a_failed_checkpoint_closes_the_writer_uploads_and_clears_the_spool(
    rig: _RrsRig,
    db: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    manager = _tcv_manager(rig, tmp_path, every=0.05)
    run, session_id = await _tcv_start(rig, db, manager)
    _tcv_feed(manager, rig, session_id, 3)

    async def broken(*args: Any) -> list[RunFinding]:
        raise RuntimeError("graph went away")

    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(capture_module, "findings_during", broken)
    await _tcv_until(lambda: not manager.contains(run.id))

    said = [record.getMessage() for record in caplog.records]
    assert f"run checkpoint failed: run={run.id} error=RuntimeError" in said
    assert not list(tmp_path.glob(f"{run.id}-*.mcap"))
    recording = await _tcv_recording(db, run.id)
    assert len(recording.segments) == 1 and recording.written == 3
    # `_lost` closes the run with the segments its record lists
    lost = await rig.stop(run_id=run.id, deps=replace(rig.deps, captures=manager))
    assert lost.status == "interrupted"
    assert (await _tcv_recording(db, run.id)).segments == recording.segments


async def test_a_finding_raised_25_times_keeps_its_first_occurrence(
    rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, _ = await _tcv_start(rig, db)
    capture = rig.captures.active[run.id]
    finding_id, at = uuid.uuid4(), capture.info.started_at
    raised: list[int] = []  # one entry a raise so far

    def window(n: int) -> FindingOccurrence:
        return FindingOccurrence(
            from_at=at + timedelta(seconds=n), to_at=at + timedelta(seconds=n, milliseconds=500)
        )

    async def found(*args: Any) -> list[RunFinding]:
        # the graph keeps only the latest window; the run keeps its first
        n = len(raised)
        raised.append(n)
        return [
            RunFinding(
                finding_id=finding_id,
                rule_id="sensor_frozen",
                subjects=[],
                severity="warning",
                count=n + 1,
                first_seen=at,
                last_seen=at + timedelta(seconds=n),
                occurrences=[window(n)],
            )
        ]

    monkeypatch.setattr(capture_module, "findings_during", found)
    while len(raised) < 24:
        await rig.captures.persist(capture, final=False)
    await rig.stop(run_id=run.id)  # the 25th

    assert len(raised) == 25

    (finding,) = (await _loaded(db, rig, run.id)).findings
    assert len(finding.occurrences) == MAX_OCCURRENCES
    assert finding.occurrences[0] == window(0)
    assert finding.occurrences[1:] == [window(n) for n in range(10, 25)]


def test_a_headline_of_4000_characters_is_kept_cut_to_512() -> None:
    session_id = uuid.uuid4()
    info = RunSummary(
        id=uuid.uuid4(),
        robot_id=uuid.uuid4(),
        session_id=session_id,
        name="Long",
        origin="live",
        status="running",
        started_at=utcnow() - timedelta(minutes=1),
    )
    row = GraphEntity(
        id=uuid.uuid4(),
        attrs={
            "rule_id": "sensor_frozen",
            "subjects": [],
            "severity": "warning",
            "count": 1,
            "first_seen": utcnow().isoformat(),
            "last_seen": utcnow().isoformat(),
            "headline": "h" * 4000,
            "evidence": {"session_id": str(session_id)},
        },
    )

    item = capture_module._run_finding(row, info, utcnow())

    assert item is not None and item.headline == "h" * 512


# ── who is told of a stop ───────────────────────────────────────────────────────────────────


class _TcvStops:
    def __init__(self) -> None:
        self.calls: list[tuple[uuid.UUID, uuid.UUID]] = []

    def __call__(self, project_id: uuid.UUID, run_id: uuid.UUID) -> None:
        self.calls.append((project_id, run_id))


async def test_on_stopped_is_called_once_per_stop_path_and_never_for_a_sim_run(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path
) -> None:
    told = _TcvStops()
    rig.captures.on_stopped = told
    # the stop call (the route and both stop tools go through `stop_recording`)
    stopped, session_id = await _tcv_start(rig, db)
    await rig.stop(run_id=stopped.id)
    await rig.stop(run_id=stopped.id)  # a second stop changes nothing
    # a simulator's run
    sim = await rig.start([session_id], "Sim", origin="sim", sim=SimRunInfo(provider="scripted"))
    await rig.stop(run_id=sim.id)
    # the sessions ending
    rig.captures.interval = 0.02
    ended = await rig.start([session_id], "Ended")
    ending = rig.captures.active[ended.id]
    await rig.manager.stop(rig.project, session_id)
    assert ending.task is not None
    await asyncio.wait_for(ending.task, timeout=10)
    # shutdown
    other = await _part_session(rig, await _lone_part(db, rig.project, "other", _TCV_OTHER))
    shut = await rig.start([other.id], "Shut")
    await rig.captures.aclose()
    # `_lost`: a record still running with no capture behind it
    lost = await rig.start([other.id], "Lost")
    gone = rig.captures.active.pop(lost.id)
    assert gone.task is not None
    gone.task.cancel()
    await rig.stop(run_id=lost.id)

    project = rig.project
    assert told.calls == [
        (project, stopped.id),
        (project, ended.id),
        (project, shut.id),
        (project, lost.id),
    ]


async def test_a_raising_on_stopped_is_logged_and_the_stop_stands(
    rig: _RrsRig, db: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(project_id: uuid.UUID, run_id: uuid.UUID) -> None:
        raise RuntimeError("writer is gone")

    rig.captures.on_stopped = broken
    run, _ = await _tcv_start(rig, db)

    stopped = await rig.stop(run_id=run.id)

    assert stopped.status == "completed"
    assert any(
        str(run.id) in r.getMessage() and "on_stopped" in r.getMessage() for r in caplog.records
    )


# ── losses ───────────────────────────────────────────────────────────────────────────────────


async def test_a_full_writer_queue_never_blocks_ingest_and_counts_the_gap(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_recorder, "WRITER_QUEUE_MAX", 4)
    held = threading.Event()
    encode = codec.encode_json

    def slow(packet: TelemetryPacket) -> str:
        held.wait(10)
        return encode(packet)

    monkeypatch.setattr(recording_writer, "encode_json", slow)
    manager = _tcv_manager(rig, tmp_path)
    run, session_id = await _tcv_start(rig, db, manager)
    capture = manager.active[run.id]

    loop = asyncio.get_running_loop()
    began = loop.time()
    _tcv_feed(manager, rig, session_id, 200)
    took = loop.time() - began
    held.set()
    stopped = await manager.stop(run.id)

    assert took < 2.0  # 200 puts never waited on the held writer
    assert capture.recorded == 200
    recording = await _tcv_recording(db, run.id)
    assert recording.dropped >= 190 and recording.dropped + recording.written == 200
    assert recording.gaps and sum(gap.count for gap in recording.gaps) == recording.dropped
    assert stopped is not None and stopped.status == "truncated"
    assert stopped.drop_count == recording.dropped


async def test_the_signal_bound_drops_a_packet_and_the_run_goes_on(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path
) -> None:
    manager = _tcv_manager(rig, tmp_path)
    run, session_id = await _tcv_start(rig, db, manager)
    capture = manager.active[run.id]
    at = utcnow()
    per = MAX_SIGNALS_PER_PACKET
    for n in range(4096 // per):
        names = {f"s{n}-{k}": 1.0 for k in range(per)}
        manager.ingest(_tcv_item(rig, session_id, at, values=names))

    manager.ingest(_tcv_item(rig, session_id, at, values={"one.more": 1.0}))
    manager.ingest(_tcv_item(rig, session_id, at, values={"s0-0": 2.0}))

    assert capture.info.status == "running"
    assert capture.recorded == 4096 // per + 1
    stopped = await manager.stop(run.id)
    assert stopped is not None and (stopped.status, stopped.drop_count) == ("truncated", 1)


async def test_the_clock_row_of_a_device_out_of_the_sample_is_kept(
    rig: _RrsRig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    session_id = uuid.uuid4()
    info = RunSummary(
        id=uuid.uuid4(),
        robot_id=uuid.uuid4(),
        session_ids=[session_id],
        name="Out",
        origin="live",
        status="running",
        started_at=utcnow(),
    )
    manifest = RunManifest(robot_id=info.robot_id, started_at=info.started_at)
    capture = Capture(rig.project, rig.alice.id, info, manifest, _SAMPLE_BUDGET)  # no sample room
    capture.calls_at_start = {session_id: {}}
    manager = _tcv_manager(rig, tmp_path)
    manager.active[info.id] = capture
    row = RunClock(source=_TCV_REF, device_id=_TCV_REF, basis="wall", stamped_by="host")
    monkeypatch.setattr(rig.manager, "clocks_of", lambda project_id, session_id: [row])

    manager.ingest(_tcv_item(rig, session_id, utcnow()))

    assert capture.sample.packets() == [] and list(capture.devices) == [_TCV_REF]
    assert manager._run_clocks(capture, 64 * 1024) == [row]


async def test_a_writer_failing_mid_run_stops_the_recording_and_ingest_goes_on(
    rig: _RrsRig,
    db: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    encode = codec.encode_json
    calls = 0

    def once(packet: TelemetryPacket) -> str:
        nonlocal calls
        calls += 1
        if calls == 3:
            raise ValueError("encoder broke")
        return encode(packet)

    monkeypatch.setattr(recording_writer, "encode_json", once)
    manager = _tcv_manager(rig, tmp_path)
    run, session_id = await _tcv_start(rig, db, manager)
    capture = manager.active[run.id]
    first = utcnow()
    for n in range(10):
        manager.ingest(_tcv_item(rig, session_id, first + timedelta(milliseconds=n)))
        await asyncio.sleep(0.01)  # one at a time through the writer

    stopped = await manager.stop(run.id)

    recording = await _tcv_recording(db, run.id)
    assert recording.stop_reason == "writer_failed"
    assert recording.written + recording.dropped == 10 and recording.dropped >= 8
    assert recording.gaps
    assert capture.recorded == 10 and len(capture.sample.packets()) == 10
    assert capture.overview.rows()[0].count == 10
    assert stopped is not None and stopped.status == "truncated"
    said = [record.getMessage() for record in caplog.records]
    assert f"run recording stopped: run={run.id} reason=writer_failed" in said


async def test_a_lost_run_that_dropped_reads_interrupted_with_its_drop_count(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_recording_service, "PROJECT_RECORDING_CAP", 0)  # overview-only
    manager = _tcv_manager(rig, tmp_path)
    run, session_id = await _tcv_start(rig, db, manager)
    capture = manager.active[run.id]
    _tcv_feed(manager, rig, session_id, 7)
    await manager.persist(capture, final=False)
    manager.active.pop(run.id)
    assert capture.task is not None
    capture.task.cancel()

    lost = await rig.stop(run_id=run.id, deps=replace(rig.deps, captures=manager))

    assert (lost.status, lost.drop_count) == ("interrupted", 7)


async def test_a_capture_built_without_a_recording_mode_records_as_before(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path
) -> None:
    manager = _tcv_manager(rig, tmp_path)
    run, session_id = await _tcv_start(rig, db, manager)
    capture = manager.active.pop(run.id)
    assert capture.task is not None
    capture.task.cancel()
    bare = Capture(capture.project_id, capture.user_id, capture.info, capture.manifest, 100)
    assert bare.recorder is None and bare.recording_mode is None
    manager.active[run.id] = bare
    record = await _tcv_record(db, run.id)
    record.attrs = {k: v for k, v in record.attrs.items() if k != "recording"}
    await db.commit()

    _tcv_feed(manager, rig, session_id, 3)
    stopped = await manager.stop(run.id)

    assert stopped is not None and (stopped.status, stopped.drop_count) == ("completed", 0)
    assert "recording" not in (await _tcv_record(db, run.id)).attrs
    assert len((await _loaded(db, rig, run.id)).packets) == 3


async def test_a_hostile_board_lists_devices_only_within_the_reserve(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path
) -> None:
    manager = _tcv_manager(rig, tmp_path)
    run, session_id = await _tcv_start(rig, db, manager)
    capture = manager.active[run.id]
    devices = [f"usb:{n}".ljust(512, "x") for n in range(4096)]
    at = utcnow()
    for device in devices:
        manager.ingest(_tcv_item(rig, session_id, at, device=device))
    await manager.persist(capture, final=False)
    checkpoint = await _loaded(db, rig, run.id)

    stopped = await manager.stop(run.id)
    manifest = await _loaded(db, rig, run.id)

    listed = len(capture.devices)
    assert 0 < listed < 4096 and capture.devices_bytes <= DEVICES_RESERVE
    assert listed == DEVICES_RESERVE // (len(json.dumps(devices[0])) + 1)
    assert manifest.devices == devices[:listed]
    assert {row.device_id for row in manifest.overview} == set(devices[:listed])
    assert {p.device_id for p in manifest.packets} == set(devices[:listed])
    recording = await _tcv_recording(db, run.id)
    assert recording.dropped == 4096 - listed
    assert stopped is not None and stopped.recorded_count == listed
    for saved in (checkpoint, manifest):
        assert len(encode_manifest(saved)) < MAX_BYTES


async def test_an_overview_only_start_says_so(
    rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_recording_service, "PROJECT_RECORDING_CAP", 0)

    run, _ = await _tcv_start(rig, db)

    assert run.recording_mode == "overview_only"
    assert rig.captures.active[run.id].recorder is not None
    assert (await _tcv_recording(db, run.id)).overview_only_reason == "project_cap"
    await rig.stop(run_id=run.id)


async def test_a_full_start_says_full(rig: _RrsRig, db: AsyncSession) -> None:
    run, _ = await _tcv_start(rig, db)

    assert run.recording_mode == "full"
    assert store.summary(await _tcv_record(db, run.id)).recording_mode == "full"
    await rig.stop(run_id=run.id)


def test_the_sample_budget_leaves_every_reserve() -> None:
    assert _SAMPLE_BUDGET == 5_258_240  # P5: SENSORS_RESERVE (1,048,576) kept back too
    assert datetime(2026, 1, 1, tzinfo=UTC).tzinfo is UTC
