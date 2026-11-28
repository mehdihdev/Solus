"""SOLUSDEV-330 P4 review round 4, V1.1: a lost run ends at its newest recorded data
(docs/api/bench-runs.md, "The crash boundary").

`_lost` sets `ended_at` to the latest of the record's last listed segment's `to_at`, its overview
rows' `last_at` and its sample's last packet time, clamped to `started_at` and now. The record's
`updated_at` moves on any write (a heartbeat through a pending final save, an Add or Remove from
graph), so it decides the end only for a record that holds no data at all. The lost judgement
itself still reads `updated_at`: any write is a sign of life for 30 s.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.livebench.runs import store
from solus_api.livebench.runs.models import RecordedPacket, RunFinding, RunManifest, RunSummary
from solus_api.livebench.runs.recording_types import (
    FindingOccurrence,
    RecordingSegment,
    RunRecording,
)
from solus_api.livebench.runs.run_recording_service import _newest_data_at
from solus_api.models import GraphEntity, utcnow
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from test_recorded_run_reader import _TRD_START, _trd_overview_row
from test_run_capture_v3 import _tcv_feed, _tcv_manager, _tcv_record, _tcv_start
from test_run_file_routes import _trf_code
from test_run_lost_close_boundary import (
    _TLB_OVERVIEW_END,
    _tlb_checkpointed,
    _tlb_closed,
    _tlb_run,
)
from test_run_lost_heartbeat import stale_checkpoint
from test_run_recording_service import _RrsRig
from test_run_recording_service import rig as rig
from test_run_subject import _lone_part


def _tld_segment(to_at: datetime) -> RecordingSegment:
    return RecordingSegment(
        artifact_id=uuid.uuid4(),
        index=0,
        from_at=_TRD_START,
        to_at=to_at,
        message_count=1,
        bytes=1,
    )


def _tld_packet(at: datetime) -> RecordedPacket:
    return RecordedPacket(device_id="servo A", timestamp=at, values={"position": 1.0}, units={})


def _tld_manifest(*, overview_s: int | None = None, packets_s: tuple[int, ...] = ()) -> RunManifest:
    rows = [] if overview_s is None else [_trd_overview_row("servo A", overview_s + 1, 1000)]
    return RunManifest(
        robot_id=uuid.uuid4(),
        started_at=_TRD_START,
        overview_bucket_ms=1000,
        overview=rows,
        packets=[_tld_packet(_TRD_START + timedelta(seconds=s)) for s in packets_s],
    )


def _tld_at(seconds: int) -> datetime:
    return _TRD_START + timedelta(seconds=seconds)


def test_the_newest_data_is_the_latest_of_segment_overview_and_sample() -> None:
    recording = RunRecording(mode="full", segments=[_tld_segment(_tld_at(30))])

    assert _newest_data_at(recording, _tld_manifest()) == _tld_at(30)
    assert _newest_data_at(recording, _tld_manifest(overview_s=40)) == _tld_at(40)
    assert _newest_data_at(recording, _tld_manifest(overview_s=40, packets_s=(50, 45))) == (
        _tld_at(50)
    )
    assert _newest_data_at(None, _tld_manifest(packets_s=(5,))) == _tld_at(5)


def test_a_record_with_no_data_has_no_newest_data() -> None:
    assert _newest_data_at(None, _tld_manifest()) is None
    assert _newest_data_at(RunRecording(mode="overview_only"), _tld_manifest()) is None


def _tld_gap(last: datetime, *, after_s: int) -> RunFinding:
    """A `stream_gap` finding raised once the devices went silent at `last`: seen a second
    later, its derived window running from `last` to `after_s` seconds after it."""
    return RunFinding(
        finding_id=uuid.uuid4(),
        rule_id="stream_gap",
        subjects=[uuid.uuid4()],
        severity="warning",
        count=1,
        first_seen=last + timedelta(seconds=1),
        last_seen=last + timedelta(seconds=1),
        occurrences=[
            FindingOccurrence(from_at=last, to_at=last + timedelta(seconds=after_s), derived=True)
        ],
    )


def test_the_newest_data_counts_the_findings_seen_and_their_windows() -> None:
    """Review round 5, X1.2: a finding's `last_seen` and each occurrence's `to_at`."""
    gap = _tld_gap(_tld_at(5), after_s=10)
    seen_last = gap.model_copy(update={"last_seen": _tld_at(40)})

    assert _newest_data_at(
        None, _tld_manifest(packets_s=(5,)).model_copy(update={"findings": [gap]})
    ) == _tld_at(15)
    assert _newest_data_at(
        None, _tld_manifest().model_copy(update={"findings": [seen_last]})
    ) == _tld_at(40)


async def _tld_lost(
    rig: _RrsRig, db: AsyncSession, started: datetime, *, checkpoint: datetime, **held: Any
) -> uuid.UUID:
    """A running record of a lone part, started at `started`, whose last checkpoint saved a
    manifest holding `held` at `checkpoint` (its `updated_at`); no capture holds it."""
    part = await _lone_part(db, rig.project, "lost board", f"usb:LOST-{uuid.uuid4().hex[:8]}")
    info = RunSummary(
        id=uuid.uuid4(),
        robot_id=part.id,
        name="Lost",
        origin="live",
        status="running",
        started_at=started,
    )
    record = store.new_record(rig.project, info, rig.alice.id)
    db.add(record)
    await db.flush()
    saved = RunManifest(robot_id=part.id, started_at=started, **held)
    await store.save(db, rig.captures.artifacts, record, info, saved, rig.alice.id, final=False)
    await db.execute(
        update(GraphEntity).where(GraphEntity.id == info.id).values(updated_at=checkpoint)
    )
    await db.commit()
    return info.id


def _tld_stale() -> datetime:
    """A last checkpoint long past `LOST_AFTER_SECONDS`, an hour into a run started an hour ago:
    after its start."""
    return utcnow() - timedelta(minutes=10)


def _tld_hour_ago() -> datetime:
    return utcnow() - timedelta(hours=1)


async def test_a_lost_run_whose_devices_went_silent_ends_at_its_gap_findings_end(
    rig: _RrsRig, db: AsyncSession
) -> None:
    """X1.2: the boards went silent at `last` and the checkpoints went on storing the
    `stream_gap` finding; the run ends at its window's end, not at the last packet."""
    started = _tld_hour_ago()
    last = started + timedelta(seconds=5)
    gap = _tld_gap(last, after_s=10)
    packets = [_tld_packet(started), _tld_packet(last)]
    run_id = await _tld_lost(
        rig, db, started, checkpoint=_tld_stale(), packets=packets, findings=[gap]
    )

    closed = await rig.stop(run_id=run_id)

    assert (closed.status, closed.ended_at) == ("interrupted", last + timedelta(seconds=10))
    assert closed.ended_at is not None and gap.first_seen <= closed.ended_at


async def test_a_lost_run_whose_only_sample_precedes_its_start_ends_at_its_start(
    rig: _RrsRig, db: AsyncSession
) -> None:
    """X1.4: packets stored as sent keep their own time, even before the start."""
    started = _tld_hour_ago()
    early = [_tld_packet(started - timedelta(minutes=m)) for m in (5, 4)]
    run_id = await _tld_lost(rig, db, started, checkpoint=_tld_stale(), packets=early)

    closed = await rig.stop(run_id=run_id)

    assert (closed.status, closed.ended_at) == ("interrupted", started)


async def test_a_lost_run_whose_overview_precedes_its_start_ends_at_its_start(
    rig: _RrsRig, db: AsyncSession
) -> None:
    """X1.4: an overview stamped by a board whose clock is behind."""
    started = _tld_hour_ago()
    behind = started - timedelta(minutes=5)
    row = _trd_overview_row("servo A", 3, 1000).model_copy(
        update={"first_at": behind, "last_at": behind + timedelta(seconds=2)}
    )
    run_id = await _tld_lost(
        rig, db, started, checkpoint=_tld_stale(), overview_bucket_ms=1000, overview=[row]
    )

    closed = await rig.stop(run_id=run_id)

    assert (closed.status, closed.ended_at) == ("interrupted", started)


async def test_a_lost_run_with_no_data_whose_last_write_precedes_its_start_ends_at_its_start(
    rig: _RrsRig, db: AsyncSession
) -> None:
    """X1.4: a writer's clock behind the start; the end is never before the start."""
    started = _tld_hour_ago()
    run_id = await _tld_lost(rig, db, started, checkpoint=started - timedelta(hours=1))

    closed = await rig.stop(run_id=run_id)

    assert (closed.status, closed.ended_at) == ("interrupted", started)


async def test_a_lost_run_whose_newest_data_lies_in_the_future_ends_no_later_than_its_close(
    rig: _RrsRig, db: AsyncSession
) -> None:
    """X1.4: a board's clock ahead of the server's."""
    started = _tld_hour_ago()
    ahead = [_tld_packet(started), _tld_packet(utcnow() + timedelta(hours=1))]
    run_id = await _tld_lost(rig, db, started, checkpoint=_tld_stale(), packets=ahead)

    before = utcnow()
    closed = await rig.stop(run_id=run_id)
    after = utcnow()

    assert closed.status == "interrupted" and closed.ended_at is not None
    assert before <= closed.ended_at <= after


async def _tld_rewrite(db: AsyncSession, run_id: uuid.UUID) -> datetime:
    """An unrelated write to the record (an Add or Remove from graph rewrites its attrs): the
    ORM moves its `updated_at`, which it returns."""
    record = await _tcv_record(db, run_id)
    aged = record.updated_at
    record.attrs = {**record.attrs, "unrelated_note": "rewritten"}
    await db.commit()
    written = (await _tcv_record(db, run_id)).updated_at
    assert written > aged
    return written


async def test_a_lost_run_written_hours_after_its_crash_ends_at_its_last_data(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """A crash (the record aged), then an unrelated write, then a pin: the write is a sign of
    life for 30 s (409); once it too is old, a pin closes the run at its data, not at the
    write nor at the record's age."""
    run = await _tlb_run(client, app, db, (alice_headers, bob_headers))
    crash = utcnow() - timedelta(hours=3)
    await _tlb_checkpointed(db, run.run, crash)  # the crash: no checkpoint for hours
    written = await _tld_rewrite(db, run.run)

    early = await client.post(run.url("pin"), headers=alice_headers)
    await stale_checkpoint(db, run.run)  # the write is more than 30 s old
    aged = (await _tcv_record(db, run.run)).updated_at
    pinned = await client.post(run.url("pin"), headers=alice_headers)

    assert _trf_code(early) == (409, "run_active")  # the write's sign of life, not the crash's
    assert pinned.status_code == 200, pinned.text
    info, _ = await _tlb_closed(db, run.run)
    assert (info.status, info.ended_at) == ("interrupted", _TLB_OVERVIEW_END)
    assert info.ended_at not in (crash, written, aged)


async def test_a_crashed_run_with_no_write_since_is_closed_by_the_first_pin(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """The sibling of the case above: without the write the crash's own age lets the first pin
    close the run."""
    run = await _tlb_run(client, app, db, (alice_headers, bob_headers))
    await stale_checkpoint(db, run.run)

    pinned = await client.post(run.url("pin"), headers=alice_headers)

    assert pinned.status_code == 200, pinned.text
    info, _ = await _tlb_closed(db, run.run)
    assert (info.status, info.ended_at) == ("interrupted", _TLB_OVERVIEW_END)


async def test_a_failed_final_save_that_kept_stamping_then_lost_ends_at_its_last_data(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Stop whose final save fails keeps the capture (K3) and its heartbeat for a while; then
    the process is gone and another manager's Stop closes the run: it ends at its last data."""
    manager = _tcv_manager(rig, tmp_path / "spool", every=0.1)
    run, session_id = await _tcv_start(rig, db, manager)
    last = _tcv_feed(manager, rig, session_id, 3)
    saved = store.save

    async def failing(*args: object, **kwargs: object) -> None:
        if kwargs["final"] and len(manager.active):
            raise RuntimeError("commit failed")
        await saved(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(store, "save", failing)
    with pytest.raises(RuntimeError):
        await manager.stop(run.id)
    await asyncio.sleep(1.0)  # K3: the capture waits for a retry, its heartbeat stamping
    capture = manager.active.pop(run.id)  # the process is gone, its heartbeat with it
    capture.left.set()
    assert capture.heartbeat is not None
    await capture.heartbeat
    stamped = (await _tcv_record(db, run.id)).updated_at

    other = _tcv_manager(rig, tmp_path / "other")
    closed = await rig.stop(run_id=run.id, deps=replace(rig.deps, captures=other))

    assert stamped > last + timedelta(seconds=0.5)
    assert (closed.status, closed.ended_at) == ("interrupted", last)
    await manager.aclose()


async def test_a_lost_run_that_holds_no_data_ends_at_its_last_checkpoint(
    rig: _RrsRig, db: AsyncSession
) -> None:
    part = await _lone_part(db, rig.project, "empty board", "usb:LOST-NO-DATA")
    started = utcnow() - timedelta(hours=1)
    info = RunSummary(
        id=uuid.uuid4(),
        robot_id=part.id,
        name="No data",
        origin="live",
        status="running",
        started_at=started,
    )
    record = store.new_record(rig.project, info, rig.alice.id)
    db.add(record)
    await db.flush()
    manifest = RunManifest(robot_id=part.id, started_at=started)
    await store.save(db, rig.captures.artifacts, record, info, manifest, rig.alice.id, final=False)
    checkpoint = utcnow() - timedelta(minutes=10)
    await db.execute(
        update(GraphEntity).where(GraphEntity.id == info.id).values(updated_at=checkpoint)
    )
    await db.commit()

    closed = await rig.stop(run_id=info.id)

    assert (closed.status, closed.ended_at) == ("interrupted", checkpoint)
