"""SOLUSDEV-330 Y1 (M2 review r1): a session's close and the routine recording it.

- Findings 1, 3 and 6: a first close cancelled inside the routine's stop (the REAL registry,
  `hardware/routines.py`, with a fake handle whose join blocks) still lets the routine's own end
  run and file its Run `stopped`, and still frees the second close and the claim.
- Finding 2: a routine whose Run's capture left the capture manager (a failed checkpoint) is still
  stopped by the close, before the session ends: the close falls back to one read of the
  project's running Run that names the session. A session with no Run does that one read.

The bench is the recording service's rig: nothing moves, no serial device is opened.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from guided_rig import FakeClock
from solus_api.agent.tools.hardware_routine import _close_run
from solus_api.hardware import routines
from solus_api.hardware.routines import RoutineRegistry
from solus_api.livebench.runs import routine_stop
from solus_api.livebench.sessions import BenchSessionOut
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_session_close_race import _tm3b_spies
from test_bench_session_close_routine import (
    _tm3_close,
    _tm3_op,
    _tm3_patch,
    _tm3_routine_run,
    _tm3_stopped_events,
    _Tm3Registry,
)
from test_routine_stop_shield import _Ty1Callbacks, _Ty1Handle
from test_run_recording_service import _loaded, _robot_session, _RrsRig
from test_run_recording_service import rig as rig
from test_run_subject import _arm, _attrs
from test_runs_service_recording import _trsr_tool

_TY1_WAIT_S = 30.0
_TY1_LOGGER = "solus_api.livebench.runs.routine_stop"


class _Ty1Filing(_Ty1Callbacks):
    """The routine's end as onboarding's does it: its Run is filed with the reason."""

    def __init__(self, rig: _RrsRig, run_id: uuid.UUID) -> None:
        super().__init__()
        self.rig, self.run_id = rig, run_id

    async def on_end(self, op: Any, reason: str, detail: str | None) -> None:
        await _close_run(_trsr_tool(self.rig), self.run_id, reason)
        await super().on_end(op, reason, detail)


@pytest.fixture
async def _ty1_registry(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[RoutineRegistry]:
    registry = RoutineRegistry(FakeClock())
    monkeypatch.setattr(routines, "ROUTINES", registry)
    yield registry
    await registry.end_all("restart")


def _ty2_session_stops(
    monkeypatch: pytest.MonkeyPatch, rig: _RrsRig, ended: asyncio.Event
) -> list[bool]:
    """An order spy, no wait: for each stop of the session, whether the routine's own end had
    already run (Y2: the code orders it; the test no longer does)."""
    stop_session = rig.manager.stop
    seen: list[bool] = []

    async def manager_stop(project_id: uuid.UUID, session_id: uuid.UUID) -> BenchSessionOut:
        seen.append(ended.is_set())
        return await stop_session(project_id, session_id)

    monkeypatch.setattr(rig.manager, "stop", manager_stop)
    return seen


async def test_a_first_close_cancelled_in_the_routines_stop_still_files_its_run_stopped(
    rig: _RrsRig,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    _ty1_registry: RoutineRegistry,
) -> None:
    _, bench, info = await _tm3_routine_run(rig, db)
    handle, callbacks = _Ty1Handle(), _Ty1Filing(rig, info.id)
    await _ty1_registry.start(
        handle, {"kind": "sweep", "duration_s": 4.0}, project_id=str(rig.project),
        user_id=str(rig.alice.id), conversation_id="c1", robot_id="r1", device_ref="dev-1",
        run_id=str(info.id), callbacks=callbacks,
    )  # fmt: skip
    reads = _tm3b_spies(monkeypatch, rig, [])
    session_stops = _ty2_session_stops(monkeypatch, rig, callbacks.ended)

    first = asyncio.create_task(_tm3_close(rig, bench.id))
    try:
        assert await asyncio.to_thread(handle.joining.wait, _TY1_WAIT_S)
        second = asyncio.create_task(_tm3_close(rig, bench.id))
        await asyncio.wait_for(reads[1].wait(), timeout=_TY1_WAIT_S)
        first.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(first, timeout=_TY1_WAIT_S)
    finally:
        handle.let_go.set()
    closed = await asyncio.wait_for(second, timeout=_TY1_WAIT_S)

    assert session_stops == [True]  # the routine's own end ran before the session stopped
    assert first.cancelled()
    assert closed.status == "ended"
    assert (rig.project, bench.id) not in routine_stop._STOPPING  # noqa: SLF001
    assert callbacks.ends == [("stopped", None)]
    assert _ty1_registry.by_run(str(info.id), str(rig.project)) == []
    assert (await _attrs(db, info.id))["summary"]["status"] == "completed"
    routine = (await _loaded(db, rig, info.id)).routine
    assert routine is not None and routine.end_reason == "stopped"


# --- the close finds the routine when its Run's capture is gone -----------------------------------


async def _ty1_capture_lost(rig: _RrsRig, run_id: uuid.UUID) -> None:
    """What a failed checkpoint does (K4): the capture leaves the manager, its record stays
    `running`, the routine keeps moving."""
    capture = rig.captures.active[run_id]
    if capture.task is not None:
        capture.task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(capture.task, timeout=_TY1_WAIT_S)
    if capture.recorder is not None:
        await capture.recorder.abort()
    rig.captures._release(capture)  # noqa: SLF001


def _ty1_read_spy(monkeypatch: pytest.MonkeyPatch, fail: bool = False) -> list[uuid.UUID]:
    """Each fallback read, by the session it looked for (`fail`: it raises)."""
    read = routine_stop._runs_recording  # noqa: SLF001
    asked: list[uuid.UUID] = []

    async def spy(db: AsyncSession, project_id: uuid.UUID, session_id: uuid.UUID) -> Any:
        asked.append(session_id)
        if fail:
            raise RuntimeError("database down")
        return await read(db, project_id, session_id)

    monkeypatch.setattr(routine_stop, "_runs_recording", spy)
    return asked


async def test_a_routine_whose_capture_is_gone_is_stopped_before_the_session_ends(
    rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, bench, info = await _tm3_routine_run(rig, db)
    await _ty1_capture_lost(rig, info.id)
    registry = _tm3_patch(monkeypatch, _Tm3Registry(_tm3_op("op-1", rig.project, info.id)))
    order: list[tuple[str, Any]] = []
    registry.order = order
    stop_session = rig.manager.stop

    async def manager_stop(project_id: uuid.UUID, session_id: uuid.UUID) -> BenchSessionOut:
        order.append(("session", session_id))
        return await stop_session(project_id, session_id)

    monkeypatch.setattr(rig.manager, "stop", manager_stop)
    asked = _ty1_read_spy(monkeypatch)

    closed = await _tm3_close(rig, bench.id)

    assert order == [("routine", "stopped"), ("session", bench.id)]
    assert registry.stopped == [("op-1", "stopped")]
    assert asked == [bench.id]
    assert closed.status == "ended"
    assert await _tm3_stopped_events(db, rig, bench.id) == 1


async def test_a_session_with_no_run_does_one_read_and_stops_nothing(
    rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    arm = await _arm(db, rig.project)
    bench = await _robot_session(rig, arm)
    registry = _tm3_patch(monkeypatch, _Tm3Registry())
    asked = _ty1_read_spy(monkeypatch)

    closed = await _tm3_close(rig, bench.id)

    assert asked == [bench.id]
    assert (registry.asked, registry.stopped) == (0, [])
    assert closed.status == "ended"
    assert await _tm3_stopped_events(db, rig, bench.id) == 1


async def test_a_failed_fallback_read_is_logged_in_fixed_words_and_the_close_goes_on(
    rig: _RrsRig,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _, bench, info = await _tm3_routine_run(rig, db)
    await _ty1_capture_lost(rig, info.id)
    registry = _tm3_patch(monkeypatch, _Tm3Registry(_tm3_op("op-1", rig.project, info.id)))
    asked = _ty1_read_spy(monkeypatch, fail=True)

    with caplog.at_level(logging.INFO, logger=_TY1_LOGGER):
        closed = await _tm3_close(rig, bench.id)

    assert asked == [bench.id] and registry.stopped == []
    assert closed.status == "ended"
    assert await _tm3_stopped_events(db, rig, bench.id) == 1
    said = [record for record in caplog.records if record.name == _TY1_LOGGER]
    assert [record.getMessage() for record in said] == [
        f"reading a session's running run failed session={bench.id}"
    ]
    assert "database down" not in said[0].getMessage()
