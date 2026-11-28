"""SOLUSDEV-330 M2-01: a hardware routine's Run is filed by the recording service.

`livebench/runs/service.py` keeps onboarding's two calls (`start_run`, `stop_run`) and delegates
to `run_recording_service`, so a routine's Run carries what a person's Record carries: its
subject, its viewer scope (decision 17), its recording mode and its run events. Stopping a Run
first stops the routine that filed it (amendment H1). Every session here is the rig's fake
(`TapConn`), every routine registry a fake: nothing opens a serial device or moves anything.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Awaitable
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fixtures.fake_arm import DEVICE_REF
from httpx import AsyncClient
from solus_api.agent.tools.bench_session_tools import register_bench_session_tools
from solus_api.agent.tools.bench_tool_types import RECORD, STOP_SESSION
from solus_api.agent.tools.hardware_routine import RunHardwareRoutine, _close_run
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolCall, ToolErrorCode
from solus_api.core.errors import APIError
from solus_api.hardware import routines
from solus_api.hardware.routines import RUNS_FULL_WORDS
from solus_api.livebench.runs import run_recording_service, service, store
from solus_api.livebench.runs.capture import Capture
from solus_api.livebench.runs.models import RoutineRecord, RunManifest, RunSummary
from solus_api.models import GraphEntity, Membership, utcnow
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from test_hardware_router import _hw_project
from test_run_recording_service import (
    _RRS_TTL,
    _events,
    _loaded,
    _lost_run,
    _refusal,
    _robot_session,
    _RrsRig,
)
from test_run_recording_service import rig as rig
from test_run_subject import _arm, _attrs, _hide

_TRSR_NAME = "Routine: sweep shoulder_pan"
_TRSR_ROBOT = "Fake arm"
#: The keys a run's record is held to its readers by (docs/api/hardware.md §1a); the rest is
#: one run's own (its summary, checkpoint, recording, write-up).
_TRSR_PER_RUN = frozenset(
    {"summary", "checkpoint_id", store.RECORDING, store.WRITE_UP, store.SENSOR_IDS}
)
_TRSR_TIMEOUT = 60.0


def _trsr_record(approver: uuid.UUID) -> RoutineRecord:
    return RoutineRecord(
        kind="sweep",
        args={"joint": "shoulder_pan", "magnitude": 0.1},
        bounds={"duration_s": 5},
        torque_limit_fraction=0.5,
        approver_id=approver,
        confirmation_id="conf-trsr",
    )


async def _trsr_start(
    rig: _RrsRig,
    session_id: uuid.UUID,
    robot_id: uuid.UUID,
    *,
    routine: RoutineRecord | None = None,
    user_id: uuid.UUID | None = None,
    project_id: uuid.UUID | None = None,
) -> RunSummary:
    """`service.start_run` as onboarding's `_file_run` calls it: its own session, no scope bound,
    the tool's commit after it."""
    async with rig.maker() as db:
        try:
            info = await service.start_run(
                db,
                project_id=project_id or rig.project,
                user_id=user_id or rig.alice.id,
                robot_id=robot_id,
                session_id=session_id,
                name=_TRSR_NAME,
                bench_sessions=rig.manager,
                captures=rig.captures,
                artifacts=rig.captures.artifacts,
                routine=routine,
            )
        except APIError:
            await db.rollback()
            raise
        await db.commit()
        return info


async def _trsr_stop(
    rig: _RrsRig,
    run_id: uuid.UUID,
    *,
    end_reason: str | None = None,
    user_id: uuid.UUID | None = None,
    project_id: uuid.UUID | None = None,
) -> RunSummary:
    """`service.stop_run` as onboarding's `_close_run` calls it, with its commit."""
    async with rig.maker() as db:
        info = await service.stop_run(
            db,
            project_id=project_id or rig.project,
            run_id=run_id,
            captures=rig.captures,
            artifacts=rig.captures.artifacts,
            ttl=_RRS_TTL,
            user_id=user_id or rig.alice.id,
            end_reason=end_reason,
        )
        await db.commit()
        return info


def _trsr_tool(rig: _RrsRig) -> RunHardwareRoutine:
    """Onboarding's motion tool for Alice, over the rig's bench: only its refusals and its Run
    close are used, nothing that moves."""
    return RunHardwareRoutine(
        rig.maker,
        rig.project,
        rig.alice.id,
        None,
        None,
        bench_sessions=rig.manager,
        captures=rig.captures,
        artifacts=rig.captures.artifacts,
        ttl_seconds=_RRS_TTL,
    )


class _TrsrRoutines:
    """The routine registry's two calls a Run's stop makes. Its one routine filed `run_id`;
    stopping it ends it as onboarding's routine ends (`_close_run`: `service.stop_run` with the
    reason, on the tool's own connection). `filed` is the Run's summary right after that."""

    def __init__(self, rig: _RrsRig, run_id: uuid.UUID) -> None:
        self.rig, self.run_id = rig, run_id
        self.ends: list[str] = []
        self.filed: dict[str, Any] | None = None

    def by_run(self, run_id: str, project_id: str) -> list[SimpleNamespace]:
        mine = (run_id, project_id) == (str(self.run_id), str(self.rig.project))
        return [SimpleNamespace(id="op-trsr")] if mine and not self.ends else []

    def ending(self, run_id: str | None = None, project_id: str | None = None) -> dict[Any, str]:
        """No stop of this fake is ever in flight when a stopper looks."""
        return {}

    async def stop(self, operation_id: str, reason: str, detail: str | None = None) -> None:
        self.ends.append(reason)
        await _close_run(_trsr_tool(self.rig), self.run_id, reason)
        async with self.rig.maker() as fresh:
            self.filed = dict((await _attrs(fresh, self.run_id))["summary"])


def _trsr_order(monkeypatch: pytest.MonkeyPatch, rig: _RrsRig) -> list[tuple[str, uuid.UUID]]:
    """A recording fake of the two stops: the routines' and the Run's capture's, in order."""
    calls: list[tuple[str, uuid.UUID]] = []
    stop_capture = rig.captures.stop

    async def routines_of(run_id: uuid.UUID, project_id: uuid.UUID) -> int:
        calls.append(("routines", run_id))
        return 0

    async def capture_stop(run_id: uuid.UUID, **kw: Any) -> Any:
        calls.append(("run", run_id))
        return await stop_capture(run_id, **kw)

    monkeypatch.setattr(run_recording_service, "stop_routines_of", routines_of)
    monkeypatch.setattr(rig.captures, "stop", capture_stop)
    return calls


def _trsr_on_app(monkeypatch: pytest.MonkeyPatch, app: FastAPI, rig: _RrsRig) -> None:
    """The routes read the rig's bench: its sessions and its captures."""
    monkeypatch.setattr(app.state, "bench_runs", rig.captures, raising=False)
    monkeypatch.setattr(app.state, "bench_sessions", rig.manager, raising=False)


def _trsr_tools(rig: _RrsRig) -> ToolRegistry:
    registry = ToolRegistry()
    register_bench_session_tools(
        registry, rig.maker, rig.project, user_id=rig.alice.id, deps=rig.deps
    )
    return registry


async def _trsr_runs(db: AsyncSession, project: uuid.UUID) -> int:
    counted = await db.scalar(
        select(func.count())
        .select_from(GraphEntity)
        .where(GraphEntity.project_id == project, GraphEntity.kind == store.RUN_KIND)
    )
    return int(counted or 0)


async def _trsr_wait(call: Awaitable[Any]) -> Any:
    return await asyncio.wait_for(call, timeout=_TRSR_TIMEOUT)


# ═══════════════════════════════════════════════════════════════════════════════════════
# The start: what a routine's Run carries
# ═══════════════════════════════════════════════════════════════════════════════════════


async def test_a_routine_run_is_a_recording_of_the_robot_with_its_routine(
    rig: _RrsRig, db: AsyncSession
) -> None:
    arm = await _arm(db, rig.project)
    bench = await _robot_session(rig, arm)
    record = _trsr_record(rig.alice.id)

    info = await _trsr_start(rig, bench.id, arm.robot, routine=record)

    assert info.subject is not None and (info.subject.kind, info.subject.root_id) == (
        "robot",
        arm.robot,
    )
    assert (info.session_ids, info.name, info.status) == ([bench.id], _TRSR_NAME, "running")
    row = await db.get(GraphEntity, info.id, populate_existing=True)
    assert row is not None
    stored = store.summary(row)
    assert (stored.subject, stored.session_ids) == (info.subject, [bench.id])
    assert (await _loaded(db, rig, info.id)).routine == record
    started = await _events(db, rig, "bench.run_started")
    assert [event["run_id"] for event in started] == [str(info.id)]
    assert rig.captures.contains(info.id)


async def test_a_routine_run_is_held_to_its_readers_as_a_persons_record_is(
    rig: _RrsRig, db: AsyncSession
) -> None:
    arm = await _arm(db, rig.project)
    await _hide(db, rig.alice.id, arm.robot, *arm.parts)
    by_routine = await _robot_session(rig, arm)
    by_person = await _robot_session(rig, arm)

    routine_run = await _trsr_start(
        rig, by_routine.id, arm.robot, routine=_trsr_record(rig.alice.id)
    )
    person_run = await rig.start([by_person.id], robot_id=arm.robot)

    def scope_of(attrs: dict[str, Any]) -> dict[str, Any]:
        return {key: value for key, value in attrs.items() if key not in _TRSR_PER_RUN}

    routine_attrs, person_attrs = await _attrs(db, routine_run.id), await _attrs(db, person_run.id)
    assert scope_of(routine_attrs) == scope_of(person_attrs)
    assert routine_attrs[store.RECORDED_BY] == str(rig.alice.id)
    assert routine_attrs[store.REAL_SESSIONS] is True
    routine_row = await db.get(GraphEntity, routine_run.id)
    person_row = await db.get(GraphEntity, person_run.id)
    assert routine_row is not None and person_row is not None
    assert store.recording_mode_of(routine_row) == store.recording_mode_of(person_row) == "full"


async def test_a_routine_run_of_hardware_out_of_the_graph_is_its_onboarders_alone(
    rig: _RrsRig,
    db: AsyncSession,
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    arm = await _arm(db, rig.project)
    await _hide(db, rig.alice.id, arm.robot, *arm.parts)
    bench = await _robot_session(rig, arm)
    _trsr_on_app(monkeypatch, app, rig)

    info = await _trsr_start(rig, bench.id, arm.robot, routine=_trsr_record(rig.alice.id))

    async def seen(headers: dict[str, str]) -> tuple[int, list[str]]:
        detail = await client.get(rig.team.url("bench", "runs", str(info.id)), headers=headers)
        listed = await client.get(rig.team.url("bench", "runs"), headers=headers)
        assert listed.status_code == 200, listed.text
        return detail.status_code, [run["id"] for run in listed.json()["data"]["runs"]]

    assert await seen(bob_headers) == (404, [])
    assert await seen(alice_headers) == (200, [str(info.id)])


# ═══════════════════════════════════════════════════════════════════════════════════════
# The stop: the routine's end reason, the run's events, the lost path
# ═══════════════════════════════════════════════════════════════════════════════════════


async def test_a_routine_runs_stop_files_its_end_reason_once_and_says_so_once(
    rig: _RrsRig, db: AsyncSession
) -> None:
    arm = await _arm(db, rig.project)
    bench = await _robot_session(rig, arm)
    record = _trsr_record(rig.alice.id)
    told: list[uuid.UUID] = []
    rig.captures.on_stopped = lambda project, run: told.append(run)
    info = await _trsr_start(rig, bench.id, arm.robot, routine=record)

    done = await _trsr_stop(rig, info.id, end_reason="completed")
    again = await _trsr_stop(rig, info.id, end_reason="timeout")

    assert (done.status, done.id) == ("completed", info.id) and done.artifact_id
    assert again.model_dump(mode="json") == done.model_dump(mode="json")
    filed = (await _loaded(db, rig, info.id)).routine
    assert filed == record.model_copy(update={"end_reason": "completed"})
    assert await _events(db, rig, "bench.run_stopped") == [
        {"run_id": str(info.id), "status": "completed"}
    ]
    assert told == [info.id]


async def test_a_routine_run_lost_from_memory_is_interrupted_with_the_reason(
    rig: _RrsRig, db: AsyncSession
) -> None:
    arm = await _arm(db, rig.project)
    bench = await _robot_session(rig, arm)
    info = await _trsr_start(rig, bench.id, arm.robot, routine=_trsr_record(rig.alice.id))
    capture = rig.captures.active.pop(info.id)
    assert capture.task is not None
    capture.task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.wait_for(capture.task, timeout=_TRSR_TIMEOUT)

    done = await _trsr_stop(rig, info.id, end_reason="app_exit")

    assert done.status == "interrupted"
    routine = (await _loaded(db, rig, info.id)).routine
    assert routine is not None and routine.end_reason == "app_exit"


async def test_a_run_no_routine_filed_ignores_an_end_reason(rig: _RrsRig, db: AsyncSession) -> None:
    arm = await _arm(db, rig.project)
    bench = await _robot_session(rig, arm)
    info = await _trsr_start(rig, bench.id, arm.robot)

    done = await _trsr_stop(rig, info.id, end_reason="duration")

    assert done.status == "completed"
    assert (await _loaded(db, rig, info.id)).routine is None


# ═══════════════════════════════════════════════════════════════════════════════════════
# Refusals: a session already recorded, the run limit, another team, nobody
# ═══════════════════════════════════════════════════════════════════════════════════════


async def test_a_session_already_recorded_refuses_the_routine_in_fixed_words(
    rig: _RrsRig, db: AsyncSession
) -> None:
    arm = await _arm(db, rig.project)
    bench = await _robot_session(rig, arm)
    recording = await rig.start([bench.id], "Alice records", robot_id=arm.robot)

    refused = await _refusal(
        _trsr_start(rig, bench.id, arm.robot, routine=_trsr_record(rig.alice.id))
    )

    assert refused == (409, "already_recording")
    assert await _trsr_runs(db, rig.project) == 1
    assert list(rig.captures.active) == [recording.id]
    assert rig.captures.active[recording.id].info.status == "running"
    exc = APIError(409, "already_recording", run_recording_service.ALREADY_RECORDING)
    said = _trsr_tool(rig)._run_refusal(exc, _TRSR_ROBOT)  # noqa: SLF001
    assert said.message == (
        "Stop the recording of Fake arm first: a routine files its own run. Nothing moved."
    )
    assert said.code == ToolErrorCode.UNAVAILABLE


async def test_the_run_limit_is_the_recording_services_and_its_words_are_unchanged(
    rig: _RrsRig, db: AsyncSession
) -> None:
    arm = await _arm(db, rig.project)
    bench = await _robot_session(rig, arm)
    lost = [await _lost_run(db, rig, arm.robot) for _ in range(service.MAX_PROJECT_RUNS)]
    await db.commit()
    manifest = RunManifest(robot_id=arm.robot, started_at=utcnow())
    try:
        for info in lost:
            rig.captures.active[info.id] = Capture(rig.project, rig.alice.id, info, manifest, 100)
        full = await _refusal(
            _trsr_start(rig, bench.id, arm.robot, routine=_trsr_record(rig.alice.id))
        )
    finally:
        rig.captures.active.clear()

    assert full == (409, "run_limit")
    assert service.MAX_PROJECT_RUNS is run_recording_service.MAX_ACTIVE_RUNS
    assert service.MAX_APP_RUNS is run_recording_service.MAX_CAPTURES
    said = _trsr_tool(rig)._run_refusal(APIError(409, "run_limit", "x"), _TRSR_ROBOT)  # noqa: SLF001
    assert said.message == RUNS_FULL_WORDS


async def test_another_teams_project_session_or_run_is_not_found_to_the_service(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, bob_headers: dict[str, str]
) -> None:
    arm = await _arm(db, rig.project)
    bench = await _robot_session(rig, arm)
    other = uuid.UUID((await _hw_project(client, bob_headers))[0])
    theirs = await rig.manager.start(
        other,
        mode="real",
        provider="robot",
        label="their session",
        open_conn=_trsr_no_conn,
        device={"device_ref": DEVICE_REF},
        owner_user_id=rig.bob.id,
        evaluate=False,
        started_via="bench",
    )

    in_their_project = await _refusal(_trsr_start(rig, bench.id, arm.robot, project_id=other))
    their_session = await _refusal(_trsr_start(rig, theirs.id, arm.robot))
    as_outsider = await _refusal(_trsr_start(rig, theirs.id, arm.robot, project_id=other))
    info = await _trsr_start(rig, bench.id, arm.robot, routine=_trsr_record(rig.alice.id))
    # Y2 (review r2, finding 3): with an end reason, so the capture's project guard is reached
    stop_elsewhere = await _refusal(
        _trsr_stop(rig, info.id, project_id=other, end_reason="stopped")
    )

    assert (in_their_project, their_session, as_outsider, stop_elsewhere) == (
        (404, "not_found"),
    ) * 4
    assert rig.captures.contains(info.id)
    routine = rig.captures.active[info.id].manifest.routine
    assert routine is not None and routine.end_reason is None
    assert (await _trsr_stop(rig, info.id)).status == "completed"


async def test_a_member_removed_while_their_routine_moves_still_has_its_run_filed(
    rig: _RrsRig, db: AsyncSession
) -> None:
    # Y1 (review r1, finding 7): stopping is the safe direction; starting still needs a member
    arm = await _arm(db, rig.project)
    bench = await _robot_session(rig, arm)
    info = await _trsr_start(rig, bench.id, arm.robot, routine=_trsr_record(rig.alice.id))
    membership = await db.scalar(
        select(Membership).where(
            Membership.team_id == uuid.UUID(rig.team.team), Membership.user_id == rig.alice.id
        )
    )
    assert membership is not None
    await db.delete(membership)  # as the team's remove-member route does
    await db.commit()

    done = await _trsr_stop(rig, info.id, end_reason="stopped")

    assert (done.id, done.status) == (info.id, "completed")
    assert not rig.captures.contains(info.id)
    routine = (await _loaded(db, rig, info.id)).routine
    assert routine is not None and routine.end_reason == "stopped"
    again = await _refusal(
        _trsr_start(rig, bench.id, arm.robot, routine=_trsr_record(rig.alice.id))
    )
    assert again == (404, "not_found")
    assert await _trsr_runs(db, rig.project) == 1


async def _trsr_no_conn() -> Any:
    from test_bench_router import TapConn

    return TapConn()


@pytest.mark.parametrize("missing", ["user", "project"])
async def test_a_user_or_project_that_does_not_exist_is_not_found_and_files_nothing(
    missing: str, rig: _RrsRig, db: AsyncSession
) -> None:
    arm = await _arm(db, rig.project)
    bench = await _robot_session(rig, arm)
    nobody = uuid.uuid4()
    user = nobody if missing == "user" else None
    project = nobody if missing == "project" else None

    refused = await _refusal(
        _trsr_start(rig, bench.id, arm.robot, user_id=user, project_id=project)
    )
    assert await _trsr_runs(db, rig.project) == 0 and rig.captures.active == {}
    # Y2 (review r2, finding 3): the stop names a REAL live routine Run, so only the user and
    # project checks can answer 404 and keep its end reason off the capture
    info = await _trsr_start(rig, bench.id, arm.robot, routine=_trsr_record(rig.alice.id))
    stopped = await _refusal(
        _trsr_stop(rig, info.id, user_id=user, project_id=project, end_reason="stopped")
    )

    assert (refused, stopped) == ((404, "not_found"),) * 2
    assert rig.captures.contains(info.id)
    routine = rig.captures.active[info.id].manifest.routine
    assert routine is not None and routine.end_reason is None


# ═══════════════════════════════════════════════════════════════════════════════════════
# Amendment H1: stopping a Run first stops the routine that filed it
# ═══════════════════════════════════════════════════════════════════════════════════════


async def test_the_stop_route_stops_the_routines_before_the_run(
    rig: _RrsRig,
    db: AsyncSession,
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    arm = await _arm(db, rig.project)
    bench = await _robot_session(rig, arm)
    _trsr_on_app(monkeypatch, app, rig)
    info = await _trsr_start(rig, bench.id, arm.robot, routine=_trsr_record(rig.alice.id))
    calls = _trsr_order(monkeypatch, rig)

    stopped = await client.post(
        rig.team.url("bench", "runs", str(info.id), "stop"), headers=alice_headers
    )

    assert stopped.status_code == 200, stopped.text
    assert calls == [("routines", info.id), ("run", info.id)]


@pytest.mark.parametrize("named", ["run_id", "own_run"])
async def test_sols_record_stop_stops_the_routines_before_the_run(
    named: str, rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    arm = await _arm(db, rig.project)
    bench = await _robot_session(rig, arm)
    info = await _trsr_start(rig, bench.id, arm.robot, routine=_trsr_record(rig.alice.id))
    calls = _trsr_order(monkeypatch, rig)
    args: dict[str, Any] = {"action": "stop"}
    if named == "run_id":
        args["run_id"] = str(info.id)

    result = await _trsr_tools(rig).invoke(ToolCall(tool=RECORD, args=args))

    assert result.ok, result.error
    assert calls == [("routines", info.id), ("run", info.id)]


async def test_sols_stop_session_stops_the_routines_before_the_run(
    rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    arm = await _arm(db, rig.project)
    bench = await _robot_session(rig, arm)
    info = await _trsr_start(rig, bench.id, arm.robot, routine=_trsr_record(rig.alice.id))
    calls = _trsr_order(monkeypatch, rig)

    args = {"session_id": str(bench.id)}
    result = await _trsr_tools(rig).invoke(ToolCall(tool=STOP_SESSION, args=args))

    assert result.ok, result.error
    assert result.value is not None and result.value["run_saved"] == str(info.id)
    assert calls[:2] == [("routines", info.id), ("run", info.id)]


async def test_the_routines_own_end_never_stops_a_routine_again(
    rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    arm = await _arm(db, rig.project)
    first, second = await _robot_session(rig, arm), await _robot_session(rig, arm)
    one = await _trsr_start(rig, first.id, arm.robot, routine=_trsr_record(rig.alice.id))
    two = await _trsr_start(rig, second.id, arm.robot, routine=_trsr_record(rig.alice.id))
    calls = _trsr_order(monkeypatch, rig)

    await _trsr_stop(rig, one.id, end_reason="stopped")
    async with rig.maker() as fresh:
        await run_recording_service.stop_recording(
            rig.deps, fresh, rig.actor(), run_id=two.id, routine_end="duration"
        )
        await fresh.commit()

    assert calls == [("run", one.id), ("run", two.id)]


async def test_sols_stop_session_files_the_routines_own_end_and_never_deadlocks(
    rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    arm = await _arm(db, rig.project)
    bench = await _robot_session(rig, arm)
    info = await _trsr_start(rig, bench.id, arm.robot, routine=_trsr_record(rig.alice.id))
    fake = _TrsrRoutines(rig, info.id)
    monkeypatch.setattr(routines, "ROUTINES", fake)

    args = {"session_id": str(bench.id)}
    result = await _trsr_wait(_trsr_tools(rig).invoke(ToolCall(tool=STOP_SESSION, args=args)))

    assert result.ok, result.error
    assert fake.ends == ["stopped"]
    routine = (await _loaded(db, rig, info.id)).routine
    assert routine is not None and routine.end_reason == "stopped"
    summary = (await _attrs(db, info.id))["summary"]
    assert summary == fake.filed and summary["status"] == "completed"
    assert await _events(db, rig, "bench.run_stopped") == [
        {"run_id": str(info.id), "status": "completed"}
    ]


async def test_a_teammates_stop_of_a_hidden_routine_run_still_ends_and_files_it(
    rig: _RrsRig,
    db: AsyncSession,
    client: AsyncClient,
    app: FastAPI,
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    arm = await _arm(db, rig.project)
    await _hide(db, rig.alice.id, arm.robot, *arm.parts)
    bench = await _robot_session(rig, arm)
    _trsr_on_app(monkeypatch, app, rig)
    info = await _trsr_start(rig, bench.id, arm.robot, routine=_trsr_record(rig.alice.id))
    fake = _TrsrRoutines(rig, info.id)
    monkeypatch.setattr(routines, "ROUTINES", fake)

    url = rig.team.url("bench", "runs", str(info.id), "stop")
    stopped = await _trsr_wait(client.post(url, headers=bob_headers))

    assert stopped.status_code == 404  # Stop always lands; the run stays unknown to him
    assert fake.ends == ["stopped"]
    assert not rig.captures.contains(info.id)
    routine = (await _loaded(db, rig, info.id)).routine
    assert routine is not None and routine.end_reason == "stopped"
