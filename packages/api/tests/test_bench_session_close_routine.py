"""SOLUSDEV-330 M2-03 (M2-01's hand-back H1b): closing a bench session first stops every
hardware routine whose Run records it, exactly as stopping that Run does (the routine ends
`stopped`, the arm holds, its own end files the Run), THEN the session is stopped.

The bench is the recording service's rig (a real session manager and capture manager over the
test database). The routine registry is a fake: nothing moves, no serial device is opened.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.hardware import routines
from solus_api.hardware.routines import RoutineRegistry
from solus_api.livebench.bench_session_service import close_bench_session
from solus_api.livebench.bench_subject_types import BenchActor
from solus_api.livebench.sessions import BenchSessionOut
from solus_api.models import GraphEntity, Project
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from test_hardware_router import _hw_project
from test_run_recording_service import _events, _loaded, _robot_session, _RrsRig
from test_run_recording_service import rig as rig
from test_run_subject import _arm, _attrs, _hide
from test_runs_service_recording import _trsr_on_app, _trsr_record, _trsr_start, _TrsrRoutines

_TM3_WAIT_S = 60.0
_TM3_LOGGER = "solus_api.livebench.runs.routine_stop"


class _Tm3Registry:
    """The registry's two calls a stop makes. `by_run` is the real filter over `_ops`; `stop`
    pops the routine as the real one does (idempotent), records it, and, given a gate, waits
    on it after saying it entered. `probe` runs inside `stop` (the lock test)."""

    ending = RoutineRegistry.ending

    def __init__(self, *ops: SimpleNamespace, fail: str | None = None) -> None:
        self._ops = {op.id: op for op in ops}
        self._reserved: dict[str, SimpleNamespace] = {}
        self._ending: dict[str, Any] = {}  # Y3: its stops are never in flight to a waiter
        self.fail = fail
        self.asked = 0
        self.stopped: list[tuple[str, str]] = []
        self.order: list[tuple[str, Any]] | None = None
        self.gate: asyncio.Event | None = None
        self.entered = asyncio.Event()
        self.probe: Any = None

    def by_run(self, run_id: str, project_id: str) -> list[SimpleNamespace]:
        self.asked += 1
        if self.fail == "by_run":
            raise RuntimeError("registry down")
        return RoutineRegistry.by_run(self, run_id, project_id)  # type: ignore[arg-type,return-value]

    async def stop(self, operation_id: str, reason: str, detail: str | None = None) -> None:
        if self.fail == "stop":
            raise RuntimeError("registry down")
        if self._ops.pop(operation_id, None) is None:
            return
        self.stopped.append((operation_id, reason))
        if self.order is not None:
            self.order.append(("routine", reason))
        if self.probe is not None:
            await self.probe()
        self.entered.set()
        if self.gate is not None:
            await asyncio.wait_for(self.gate.wait(), timeout=_TM3_WAIT_S)


def _tm3_op(op_id: str, project: uuid.UUID, run: uuid.UUID) -> SimpleNamespace:
    return SimpleNamespace(id=op_id, run_id=str(run), project_id=project)


def _tm3_patch(monkeypatch: pytest.MonkeyPatch, registry: Any) -> Any:
    monkeypatch.setattr(routines, "ROUTINES", registry)
    return registry


async def _tm3_close(rig: _RrsRig, session_id: uuid.UUID, actor: BenchActor | None = None) -> Any:
    """`close_bench_session` as a request runs it: its own session, the caller's read scope, the
    route's commit after it."""
    who = actor or rig.actor()
    async with rig.maker() as fresh:
        with bind_scope(GraphReadScope(who.project_id, viewer_id=who.user.id)):
            closed = await asyncio.wait_for(
                close_bench_session(rig.deps, fresh, who, session_id), timeout=_TM3_WAIT_S
            )
        await fresh.commit()
        return closed


async def _tm3_stopped_events(db: AsyncSession, rig: _RrsRig, session_id: uuid.UUID) -> int:
    said = await _events(db, rig, "bench.session_stopped")
    return sum(1 for payload in said if payload["session_id"] == str(session_id))


async def _tm3_routine_run(rig: _RrsRig, db: AsyncSession) -> tuple[Any, Any, Any]:
    """An arm, a robot session of it, and a Run a routine filed of that session."""
    arm = await _arm(db, rig.project)
    bench = await _robot_session(rig, arm)
    info = await _trsr_start(rig, bench.id, arm.robot, routine=_trsr_record(rig.alice.id))
    return arm, bench, info


# ═══════════════════════════════════════════════════════════════════════════════════════
# The routine is stopped first, then the session
# ═══════════════════════════════════════════════════════════════════════════════════════


async def test_closing_a_session_stops_its_routine_as_stopped_before_the_session(
    rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, bench, info = await _tm3_routine_run(rig, db)
    registry = _tm3_patch(monkeypatch, _Tm3Registry(_tm3_op("op-1", rig.project, info.id)))
    order: list[tuple[str, Any]] = []
    registry.order = order
    stop_session = rig.manager.stop

    async def manager_stop(project_id: uuid.UUID, session_id: uuid.UUID) -> BenchSessionOut:
        order.append(("session", session_id))
        return await stop_session(project_id, session_id)

    monkeypatch.setattr(rig.manager, "stop", manager_stop)

    closed = await _tm3_close(rig, bench.id)

    assert order == [("routine", "stopped"), ("session", bench.id)]
    assert registry.stopped == [("op-1", "stopped")]
    assert (closed.id, closed.status) == (bench.id, "ended")
    assert await _tm3_stopped_events(db, rig, bench.id) == 1


@pytest.mark.parametrize("via", ["service", "route"])
async def test_the_routines_own_end_files_the_run_complete_with_the_reason_stopped(
    via: str,
    rig: _RrsRig,
    db: AsyncSession,
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, bench, info = await _tm3_routine_run(rig, db)
    fake = _TrsrRoutines(rig, info.id)
    monkeypatch.setattr(routines, "ROUTINES", fake)

    if via == "route":
        _trsr_on_app(monkeypatch, app, rig)
        url = rig.team.url("bench", "sessions", str(bench.id), "stop")
        answer = await asyncio.wait_for(client.post(url, headers=alice_headers), _TM3_WAIT_S)
        assert answer.status_code == 200, answer.text
        assert answer.json()["data"]["status"] == "ended"
    else:
        assert (await _tm3_close(rig, bench.id)).status == "ended"

    assert fake.ends == ["stopped"]
    assert not rig.captures.contains(info.id)
    summary = (await _attrs(db, info.id))["summary"]
    assert summary == fake.filed and summary["status"] == "completed"
    routine = (await _loaded(db, rig, info.id)).routine
    assert routine is not None and routine.end_reason == "stopped"
    assert await _tm3_stopped_events(db, rig, bench.id) == 1


# ═══════════════════════════════════════════════════════════════════════════════════════
# What is not stopped: no routine, another session's routine, a caller who may not see it
# ═══════════════════════════════════════════════════════════════════════════════════════


@pytest.mark.parametrize("recorded", [False, True])
async def test_guard_a_session_with_no_routine_closes_as_it_did(
    recorded: bool, rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Guard (passes on HEAD too): no routine, no stop; the answer and one event as before."""
    arm = await _arm(db, rig.project)
    bench = await _robot_session(rig, arm)
    if recorded:
        await rig.start([bench.id], "Alice records", robot_id=arm.robot)
    registry = _tm3_patch(monkeypatch, _Tm3Registry())

    closed = await _tm3_close(rig, bench.id)

    assert registry.stopped == []
    assert registry.asked == int(recorded)  # a person's Record is asked about and found bare
    assert (closed.id, closed.status, closed.provider) == (bench.id, "ended", bench.provider)
    assert await _tm3_stopped_events(db, rig, bench.id) == 1


async def test_only_the_routine_recording_the_closed_session_is_stopped(
    rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    arm = await _arm(db, rig.project)
    closing, other = await _robot_session(rig, arm), await _robot_session(rig, arm)
    mine = await _trsr_start(rig, closing.id, arm.robot, routine=_trsr_record(rig.alice.id))
    theirs = await _trsr_start(rig, other.id, arm.robot, routine=_trsr_record(rig.alice.id))
    registry = _tm3_patch(
        monkeypatch,
        _Tm3Registry(
            _tm3_op("op-mine", rig.project, mine.id), _tm3_op("op-other", rig.project, theirs.id)
        ),
    )

    await _tm3_close(rig, closing.id)

    assert registry.stopped == [("op-mine", "stopped")]
    assert "op-other" in registry._ops  # noqa: SLF001
    assert rig.manager.get(rig.project, other.id).status != "ended"


async def test_a_caller_who_may_not_see_the_session_is_refused_and_stops_no_routine(
    rig: _RrsRig,
    db: AsyncSession,
    client: AsyncClient,
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    arm = await _arm(db, rig.project)
    await _hide(db, rig.alice.id, arm.robot, *arm.parts)
    bench = await _robot_session(rig, arm)
    info = await _trsr_start(rig, bench.id, arm.robot, routine=_trsr_record(rig.alice.id))
    registry = _tm3_patch(monkeypatch, _Tm3Registry(_tm3_op("op-1", rig.project, info.id)))
    other = uuid.UUID((await _hw_project(client, bob_headers))[0])
    outsider = replace(rig.actor(rig.bob), project_id=other)

    for who in (rig.actor(rig.bob), outsider):
        with pytest.raises(APIError) as caught:
            await _tm3_close(rig, bench.id, who)
        assert (caught.value.status_code, caught.value.code) == (404, "not_found")

    assert registry.stopped == []
    assert rig.manager.get(rig.project, bench.id).status != "ended"
    await _tm3_close(rig, bench.id)  # its onboarder's close does stop it
    assert registry.stopped == [("op-1", "stopped")]


# ═══════════════════════════════════════════════════════════════════════════════════════
# Failures, locks, a close already under way
# ═══════════════════════════════════════════════════════════════════════════════════════


@pytest.mark.parametrize("failing", ["by_run", "stop"])
async def test_a_failing_registry_never_stops_the_close_and_is_logged_in_fixed_words(
    failing: str,
    rig: _RrsRig,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _, bench, info = await _tm3_routine_run(rig, db)
    op = _tm3_op("op-1", rig.project, info.id)
    _tm3_patch(monkeypatch, _Tm3Registry(op, fail=failing))

    with caplog.at_level(logging.INFO, logger=_TM3_LOGGER):
        closed = await _tm3_close(rig, bench.id)

    assert closed.status == "ended"
    assert await _tm3_stopped_events(db, rig, bench.id) == 1
    said = [record for record in caplog.records if record.name == _TM3_LOGGER]
    assert [record.getMessage() for record in said] == [
        f"stopping a run's routine failed run={info.id}"
    ]
    assert "registry down" not in said[0].getMessage()


async def _tm3_lock_free(rig: _RrsRig, run_id: uuid.UUID) -> tuple[bool, bool]:
    """Whether the project's row and the Run's record are free right now, asked with
    `FOR UPDATE NOWAIT` from a second connection."""
    free: list[bool] = []
    for row in (
        select(Project.id).where(Project.id == rig.project),
        select(GraphEntity.id).where(GraphEntity.id == run_id),
    ):
        async with rig.maker() as probe:
            try:
                await probe.execute(row.with_for_update(nowait=True))
                free.append(True)
            except DBAPIError:
                free.append(False)
            await probe.rollback()
    return free[0], free[1]


async def test_no_project_or_run_lock_is_held_while_the_routine_is_stopped(
    rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, bench, info = await _tm3_routine_run(rig, db)
    registry = _tm3_patch(monkeypatch, _Tm3Registry(_tm3_op("op-1", rig.project, info.id)))
    seen: list[tuple[bool, bool]] = []

    async def probe() -> None:
        seen.append(await _tm3_lock_free(rig, info.id))

    registry.probe = probe

    await _tm3_close(rig, bench.id)

    assert seen == [(True, True)]


async def test_a_session_already_ended_stops_no_routine_and_says_nothing_again(
    rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, bench, info = await _tm3_routine_run(rig, db)
    registry = _tm3_patch(monkeypatch, _Tm3Registry(_tm3_op("op-1", rig.project, info.id)))
    await _tm3_close(rig, bench.id)
    asked = registry.asked
    registry._ops["op-1"] = _tm3_op("op-1", rig.project, info.id)  # noqa: SLF001

    again = await _tm3_close(rig, bench.id)

    assert again.status == "ended"
    assert (registry.asked, registry.stopped) == (asked, [("op-1", "stopped")])
    assert await _tm3_stopped_events(db, rig, bench.id) == 1


async def test_the_second_of_two_concurrent_closes_stops_no_routine_and_says_nothing(
    rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    # the second close now waits for the first (M2-03b); the first is held here until this test's
    # `finally`, so the wait is cut short: its order is test_bench_session_close_race.py's subject
    monkeypatch.setattr("solus_api.livebench.runs.routine_stop.FIRST_STOP_WAIT_S", 0.2)
    _, bench, info = await _tm3_routine_run(rig, db)
    registry = _tm3_patch(monkeypatch, _Tm3Registry(_tm3_op("op-1", rig.project, info.id)))
    registry.gate = asyncio.Event()
    first = asyncio.create_task(_tm3_close(rig, bench.id))
    try:
        await asyncio.wait_for(registry.entered.wait(), timeout=_TM3_WAIT_S)
        asked = registry.asked
        second = await _tm3_close(rig, bench.id)
    finally:
        registry.gate.set()
        done = await asyncio.wait_for(first, timeout=_TM3_WAIT_S)

    assert (done.status, second.status) == ("ended", "ended")
    assert registry.asked == asked
    assert registry.stopped == [("op-1", "stopped")]
    assert await _tm3_stopped_events(db, rig, bench.id) == 1
