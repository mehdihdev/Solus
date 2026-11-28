"""SOLUSDEV-330 P1: every recording has one `bench.run_stopped`, whoever ends it
(docs/api/bench-runs.md, "Recording"; bench-sessions.md §11). A stop call announces the run it
stops; the capture manager announces a run it ends itself: its sessions ended or the API shut
down (from P4 no size ends a run). A later stop call never announces it again."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from test_run_recording_service import (
    _RRS_LONE_REF,
    _events,
    _part_session,
    _RrsRig,
    _stream,
    rig,
)
from test_run_subject import _attrs, _lone_part

__all__ = ["rig"]  # the fixture, imported for pytest

_RSE_STOPPED = "bench.run_stopped"


def _rse_stopped(run_id: uuid.UUID, status: str) -> list[dict[str, Any]]:
    return [{"run_id": str(run_id), "status": status}]


async def _rse_recording(rig: _RrsRig, db: AsyncSession) -> tuple[uuid.UUID, uuid.UUID]:
    """A lone part's session and the running run that records it, checkpointed every 20 ms."""
    part = await _lone_part(db, rig.project, ref=_RRS_LONE_REF)
    bench = await _part_session(rig, part)
    rig.captures.interval = 0.02
    started = await rig.start([bench.id], "Board")
    return bench.id, started.id


async def _rse_filed_by_checkpoint(rig: _RrsRig, run_id: uuid.UUID) -> None:
    capture = rig.captures.active[run_id]
    assert capture.task is not None
    await capture.task  # the checkpoint that files the run ends the loop
    assert not rig.captures.contains(run_id)


async def test_a_run_ended_by_its_sessions_emits_run_stopped_once(
    rig: _RrsRig, db: AsyncSession
) -> None:
    bench, run_id = await _rse_recording(rig, db)

    await rig.manager.stop(rig.project, bench)  # the REST session stop: the run is not stopped
    await _rse_filed_by_checkpoint(rig, run_id)

    assert (await _attrs(db, run_id))["summary"]["status"] == "interrupted"
    assert await _events(db, rig, _RSE_STOPPED) == _rse_stopped(run_id, "interrupted")
    assert (await rig.stop(run_id=run_id)).status == "interrupted"
    assert await _events(db, rig, _RSE_STOPPED) == _rse_stopped(run_id, "interrupted")


async def test_a_run_past_the_sample_bound_goes_on_and_its_stop_emits_run_stopped_once(
    rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P4: no size ends a run (its sample thins, its recorder keeps every packet)."""
    bench, run_id = await _rse_recording(rig, db)
    monkeypatch.setattr(rig.captures.active[run_id].sample, "_budget", 1)  # nothing fits
    for value in (1.0, 2.0):
        await _stream(rig, bench, _RRS_LONE_REF, None, **{"board.position": value})
    await asyncio.sleep(0.1)  # several checkpoints pass

    assert rig.captures.contains(run_id) and await _events(db, rig, _RSE_STOPPED) == []
    assert (await rig.stop(run_id=run_id)).status == "completed"
    assert await _events(db, rig, _RSE_STOPPED) == _rse_stopped(run_id, "completed")
    await rig.stop(run_id=run_id)
    assert await _events(db, rig, _RSE_STOPPED) == _rse_stopped(run_id, "completed")


async def test_a_run_ended_by_the_api_shutting_down_emits_run_stopped_once(
    rig: _RrsRig, db: AsyncSession
) -> None:
    _, run_id = await _rse_recording(rig, db)

    await rig.captures.aclose()

    assert (await _attrs(db, run_id))["summary"]["status"] == "interrupted"
    assert await _events(db, rig, _RSE_STOPPED) == _rse_stopped(run_id, "interrupted")
    await rig.stop(run_id=run_id)
    assert await _events(db, rig, _RSE_STOPPED) == _rse_stopped(run_id, "interrupted")


async def test_a_run_stopped_by_a_stop_call_emits_run_stopped_once(
    rig: _RrsRig, db: AsyncSession
) -> None:
    _, run_id = await _rse_recording(rig, db)

    await rig.stop(run_id=run_id)
    await rig.stop(run_id=run_id)
    await rig.captures.aclose()

    assert await _events(db, rig, _RSE_STOPPED) == _rse_stopped(run_id, "completed")
