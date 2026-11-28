"""SOLUSDEV-330 P4 review round 3, U1.6 (entry 401, the server half): a lost run says where its
recording stopped (docs/api/bench-runs.md, "Full-rate recording", "The crash boundary").

`_lost` closes a running record with `ended_at` at the newest data it holds (round 4, V1.1: its
last segment's `to_at`, its overview's `last_at`, its sample's last packet; at least `started_at`),
not at the close nor at its last write. A recording whose
`stopped_at` is not set takes `stopped_at` at the `to_at` of its last filed segment (its
`started_at` when none was filed) and `stop_reason` `interrupted`: a window past it reads
`truncated`. A recording already stopped (the session cap) keeps its own stop. An explicit Stop
of a record no local capture holds closes it the same way.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.livebench.runs import store
from solus_api.livebench.runs.capture import LOST_AFTER_SECONDS
from solus_api.livebench.runs.recording_types import RunRecording
from solus_api.livebench.runs.run_signal_types import SignalWindow
from solus_api.models import GraphEntity, User, utcnow
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from test_in_graph import _team
from test_recorded_run_reader import _TRD_START
from test_run_file_routes import _trf_recorded, _TrfRun

#: the newest data `_trf_recorded` holds: its overview rows' `last_at` (20 buckets of 1 s)
_TLB_OVERVIEW_END = _TRD_START + timedelta(seconds=19)


async def _tlb_checkpointed(
    db: AsyncSession, run_id: uuid.UUID, at: datetime, recording: RunRecording | None = None
) -> None:
    """The record's last checkpoint at `at` (and its `recording` attr, when given)."""
    if recording is not None:
        record = await db.get(GraphEntity, run_id, populate_existing=True)
        assert record is not None
        record.attrs = {**record.attrs, store.RECORDING: recording.model_dump(mode="json")}
        await db.flush()
    await db.execute(update(GraphEntity).where(GraphEntity.id == run_id).values(updated_at=at))
    await db.commit()


async def _tlb_run(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    headers: tuple[dict[str, str], dict[str, str]],
    segments: int = 1,
) -> _TrfRun:
    team = await _team(client, *headers)
    await db.execute(update(User).values(data_collection_consent=True))
    return await _trf_recorded(db, app, team, segments=segments, running=True)


async def _tlb_closed(db: AsyncSession, run_id: uuid.UUID) -> tuple[Any, RunRecording]:
    record = await db.get(GraphEntity, run_id, populate_existing=True)
    assert record is not None
    return store.summary(record), RunRecording.model_validate(record.attrs[store.RECORDING])


async def _tlb_window(
    client: AsyncClient, run: _TrfRun, headers: dict[str, str], from_ms: int, to_ms: int
) -> SignalWindow:
    params: dict[str, Any] = {
        "part_ids": [str(run.elbow)],
        "points": 16,
        "from_ms": from_ms,
        "to_ms": to_ms,
    }
    response = await client.get(run.url("window"), params=params, headers=headers)
    assert response.status_code == 200, response.text
    return SignalWindow.model_validate(response.json()["data"])


@pytest.mark.parametrize("route", ["pin", "stop"])
async def test_a_lost_run_ends_at_its_last_data_and_its_recording_at_its_last_segment(
    route: str,
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """The crash check's shape: segment 0 filed, the open segment lost with the process. The
    overview (19 s) is the newest data, newer than segment 0 (9.9 s)."""
    run = await _tlb_run(client, app, db, (alice_headers, bob_headers))
    checkpoint = utcnow() - timedelta(seconds=LOST_AFTER_SECONDS + 5)
    await _tlb_checkpointed(db, run.run, checkpoint)

    closed = await client.post(run.url(route), headers=alice_headers)

    assert closed.status_code == 200, closed.text
    info, recording = await _tlb_closed(db, run.run)
    (segment,) = run.segments
    assert (info.status, info.ended_at) == ("interrupted", _TLB_OVERVIEW_END)
    assert (recording.stopped_at, recording.stop_reason) == (segment.to_at, "interrupted")
    assert recording.segments == [segment]
    past = await _tlb_window(client, run, alice_headers, 12_000, 19_000)
    within = await _tlb_window(client, run, alice_headers, 1000, 5000)
    assert (past.truncated, within.truncated) == (True, False)


async def test_a_lost_recording_already_stopped_at_the_session_cap_keeps_its_stop(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    run = await _tlb_run(client, app, db, (alice_headers, bob_headers))
    capped = _TRD_START + timedelta(seconds=5)
    stated = RunRecording(
        mode="full", segments=list(run.segments), stopped_at=capped, stop_reason="session_cap"
    )
    stale = utcnow() - timedelta(seconds=LOST_AFTER_SECONDS + 5)
    await _tlb_checkpointed(db, run.run, stale, stated)

    pinned = await client.post(run.url("pin"), headers=alice_headers)

    assert pinned.status_code == 200, pinned.text
    _, recording = await _tlb_closed(db, run.run)
    assert (recording.stopped_at, recording.stop_reason) == (capped, "session_cap")


async def test_a_lost_run_with_no_segment_filed_stops_at_its_start_and_ends_at_its_overview(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """A last checkpoint stamped before the start (a writer's clock behind) does not decide the
    end: the overview does. No segment was filed, so the full rate stopped at the start."""
    run = await _tlb_run(client, app, db, (alice_headers, bob_headers), segments=0)
    await _tlb_checkpointed(db, run.run, _TRD_START - timedelta(hours=1))

    pinned = await client.post(run.url("pin"), headers=alice_headers)

    assert pinned.status_code == 200, pinned.text
    info, recording = await _tlb_closed(db, run.run)
    assert (info.status, info.ended_at) == ("interrupted", _TLB_OVERVIEW_END)
    assert (recording.stopped_at, recording.stop_reason) == (_TRD_START, "interrupted")
