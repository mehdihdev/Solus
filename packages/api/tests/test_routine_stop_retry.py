"""SOLUSDEV-330 Y2 (M2 review r2, findings 1 and 2): a Stop of a Run retried after a first Stop
was cancelled while the routine's stop ran (SOL's tool timeout, a client gone) waits for that
routine's own end, which files the Run with its reason; it never files the Run first.

The routine registry is the REAL one with a fake handle whose join blocks until the test lets
it go; the routine's end files its Run through onboarding's `_close_run`. Nothing moves.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from guided_rig import FakeClock
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.hardware import routines
from solus_api.hardware.routines import RoutineRegistry
from solus_api.livebench.runs import run_recording_service
from solus_api.livebench.runs.routine_stop import stop_routines_of
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_session_close_routine import _tm3_routine_run
from test_bench_session_close_routine_end import _Ty1Filing
from test_routine_stop_shield import _Ty1Handle
from test_run_recording_service import _loaded, _RrsRig
from test_run_recording_service import rig as rig
from test_run_subject import _attrs

_TY2_WAIT_S = 30.0


@pytest.fixture
async def _ty2_registry(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[RoutineRegistry]:
    registry = RoutineRegistry(FakeClock())
    monkeypatch.setattr(routines, "ROUTINES", registry)
    yield registry
    await registry.end_all("restart")


async def _ty2_stop(rig: _RrsRig, run_id: uuid.UUID) -> Any:
    """A person's Stop of the Run, as the route runs it: its own session, scope and commit."""
    actor = rig.actor()
    async with rig.maker() as db:
        with bind_scope(GraphReadScope(actor.project_id, viewer_id=actor.user.id)):
            done = await run_recording_service.stop_recording(rig.deps, db, actor, run_id=run_id)
        await db.commit()
        return done


def _ty2_entered(monkeypatch: pytest.MonkeyPatch) -> list[asyncio.Event]:
    """Each Stop's call to the routine stop sets the next event (first Stop, then the retry)."""
    real = stop_routines_of
    entered = [asyncio.Event(), asyncio.Event()]

    async def spy(run_id: uuid.UUID, project_id: uuid.UUID) -> int:
        next(event for event in entered if not event.is_set()).set()
        return await real(run_id, project_id)

    monkeypatch.setattr(run_recording_service, "stop_routines_of", spy)
    return entered


async def test_a_stop_retried_after_a_cancelled_stop_lets_the_routine_file_its_reason(
    rig: _RrsRig,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    _ty2_registry: RoutineRegistry,
) -> None:
    _, _bench, info = await _tm3_routine_run(rig, db)
    handle, callbacks = _Ty1Handle(), _Ty1Filing(rig, info.id)
    await _ty2_registry.start(
        handle, {"kind": "sweep", "duration_s": 4.0}, project_id=str(rig.project),
        user_id=str(rig.alice.id), conversation_id="c1", robot_id="r1", device_ref="dev-1",
        run_id=str(info.id), callbacks=callbacks,
    )  # fmt: skip
    entered = _ty2_entered(monkeypatch)
    ended_first: list[bool] = []

    async def retry() -> Any:
        done = await _ty2_stop(rig, info.id)
        ended_first.append(callbacks.ended.is_set())
        return done

    first = asyncio.create_task(_ty2_stop(rig, info.id))
    try:
        assert await asyncio.to_thread(handle.joining.wait, _TY2_WAIT_S)
        first.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(first, timeout=_TY2_WAIT_S)
        second = asyncio.create_task(retry())
        await asyncio.wait_for(entered[1].wait(), timeout=_TY2_WAIT_S)
        for _ in range(20):  # let the retry run on as far as it goes without the routine's end
            await asyncio.sleep(0)
    finally:
        handle.let_go.set()
    done = await asyncio.wait_for(second, timeout=_TY2_WAIT_S)

    assert ended_first == [True]
    assert callbacks.ends == [("stopped", None)]
    routine = (await _loaded(db, rig, info.id)).routine
    assert routine is not None and routine.end_reason == "stopped"
    assert (await _attrs(db, info.id))["summary"]["status"] == "completed"
    assert done.status == "completed"
