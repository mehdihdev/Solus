"""SOLUSDEV-330 P9H amendment H9 (g): the hardware judge against the REAL recording path.

The routine's Run is filed and closed through `runs.service.start_run` and `stop_run` (the
recording service, a real `RunCaptureManager` and `SessionManager`: the rig of
`test_runs_service_recording.py`), so the judge reads a real capture, waits while the capture
holds the Run, and the Run's own final save takes the project lock during the judge's wait.
The test's mark and the member's card are written as `start` and the gate write them. Nothing
moves; the clock and the sleep are fakes.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any

from solus_api.agent.tools.hardware_bus_names import RUN_ROUTINE
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.livebench.runs.models import RoutineRecord
from solus_api.livebench.sim_tests import sim_test_hardware as sth
from solus_api.livebench.sim_tests import sim_test_runner as runner
from solus_api.livebench.sim_tests import sim_test_store as store
from solus_api.livebench.sim_tests import sim_test_types as stt
from solus_api.models import ConfirmationStatus, ToolConfirmation, utcnow
from sqlalchemy.ext.asyncio import AsyncSession
from test_run_recording_service import _robot_session, _RrsRig
from test_run_recording_service import rig as rig
from test_run_subject import _arm
from test_runs_service_recording import _trsr_start, _trsr_stop
from test_sim_test_hardware import tsth_sweep

_TSHJL_TIMEOUT = 60.0


async def tshjl_marked(rig: _RrsRig, db: AsyncSession) -> tuple[uuid.UUID, dict[str, Any], Any]:
    """A saved test of the arm's first joint, marked running on hardware in Alice's own live
    session as `start` marks it, and the call `start` answered."""
    arm = await _arm(db, rig.project)
    bench = await _robot_session(rig, arm)
    spec, now = tsth_sweep(arm.parts[0]), utcnow()
    entry, _ = await store.save_test(
        db, rig.project, name="sweep", spec=spec, created_by=rig.alice.id, now=now
    )
    call = sth._sth_call(spec, arm.robot)
    asked = {key: value for key, value in call.items() if key != "robot_id"}
    mark = stt.RunningMark(
        session_id=bench.id, run_id=None, started_by=rig.alice.id,
        started_at=now - timedelta(seconds=1), expires_at=now + timedelta(seconds=300),
        fingerprint=stt.bench_test_fingerprint(spec), routed_digest=stt.hardware_args_digest(asked),
        provider=stt.HARDWARE_TARGET, opened_session=False, opened_recording=False,
        scene_ref=None, where="hardware", robot_id=arm.robot,
    )  # fmt: skip
    await store.mark_running(db, rig.project, entry.id, mark, now)
    card = ToolConfirmation(
        project_id=rig.project, team_id=uuid.UUID(rig.team.team), user_id=rig.alice.id,
        tool=RUN_ROUTINE, args={**call, "shown": {"asked": call}}, summary="card",
        status=ConfirmationStatus.APPROVED, created_at=now, decided_at=now,
        expires_at=now + timedelta(minutes=30),
    )  # fmt: skip
    db.add(card)
    await db.commit()
    joints = [{"part_id": str(arm.parts[0]), "bound": "request"}]
    record = RoutineRecord(
        kind="sweep", args=asked, bounds={"duration_s": 4.0, "joints": joints},
        torque_limit_fraction=0.5, approver_id=rig.alice.id, confirmation_id=str(card.id),
    )  # fmt: skip
    info = await _trsr_start(rig, bench.id, arm.robot, routine=record)
    return entry.id, {"run_id": info.id, "session_id": bench.id}, record


async def tshjl_judge(
    rig: _RrsRig, entry: uuid.UUID, hooks: dict[int, Callable[[], Awaitable[Any]]]
) -> tuple[dict[str, Any], list[float]]:
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)
        if (hook := hooks.get(len(slept))) is not None:
            await hook()

    def clock() -> Any:
        return utcnow() + timedelta(seconds=sum(slept))

    actor = replace(rig.actor(), via="sol")
    async with rig.maker() as db:
        with bind_scope(GraphReadScope(rig.project, viewer_id=rig.alice.id)):
            judged = runner.judge_test_run(rig.deps, db, actor, entry, clock=clock, sleep=sleep)
            return await asyncio.wait_for(judged, timeout=_TSHJL_TIMEOUT), slept


async def test_a_routine_run_stopped_through_the_recording_service_during_the_wait_is_judged(
    rig: _RrsRig, db: AsyncSession
) -> None:
    entry, filed, _ = await tshjl_marked(rig, db)
    run_id = filed["run_id"]
    assert rig.captures.contains(run_id)  # a real capture holds the running Run

    async def stop() -> None:  # the routine ends: its final save takes the project lock
        await asyncio.wait_for(_trsr_stop(rig, run_id, end_reason="done"), _TSHJL_TIMEOUT)

    answer, slept = await tshjl_judge(rig, entry, {1: stop})
    assert not rig.captures.contains(run_id)
    assert (answer["run_id"], answer["routine_end"], answer["where"]) == (
        str(run_id), "done", "hardware",
    )  # fmt: skip
    assert (answer["verdict"], answer["reason"]) == ("not_judged", "no_part_checked")
    assert slept[0] == sth.HW_POLL_SECONDS
    stored = (await store.load_test(db, rig.project, entry)).test
    assert stored.running is None and stored.last_result is not None
    assert stored.last_result.run_id == run_id


async def test_a_routine_run_closed_through_the_recording_service_is_judged_at_once(
    rig: _RrsRig, db: AsyncSession
) -> None:
    entry, filed, _ = await tshjl_marked(rig, db)
    await _trsr_stop(rig, filed["run_id"], end_reason="stopped")
    answer, _ = await tshjl_judge(rig, entry, {})
    assert (answer["reason"], answer["run_id"], answer["routine_end"]) == (
        "routine_ended", str(filed["run_id"]), "stopped",
    )  # fmt: skip
