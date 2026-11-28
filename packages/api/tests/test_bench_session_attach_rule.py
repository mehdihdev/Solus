"""SOLUSDEV-330 P1 (review fixes): the attach rule of the session service where it went wrong
(docs/api/bench-sessions.md §4 and §5).

- A start that picks nothing over the caller's picked-parts session takes everything.
- A session an onboarding path opened holds its brains, so a bench start on its robot attaches.
- A holder has the brain open now: a dead session and an unreachable brain hold nothing, and
  the dead are swept before an attach is planned or the restart question is asked.
- A holder that ended during the open is not reported as widened.
- A raw serial start by its tty path finds the device detected at its by-id link.

Every graph read is the caller's; the doubles are those of `test_bench_session_service.py`.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from fixtures.fake_arm import DEVICE_REF, ROBOT_NAME
from solus_api.connectors.live import LiveStatus
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.packet import TelemetryPacket
from solus_api.graph.resolver import DictEntityResolver
from solus_api.graph.telemetry import TelemetryPlumbing
from solus_api.hardware.detection_service import start_robot_session
from solus_api.livebench.bench_router import BenchSessionIn
from solus_api.livebench.bench_session_service import (
    RestartPlan,
    open_bench_session,
    planned_restart,
)
from solus_api.livebench.bench_subject_types import BenchSubject
from solus_api.livebench.sessions import DeviceBusyError, DeviceNotFoundError
from solus_api.models import DataEvent, GraphEntity, utcnow
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_router import TapConn
from test_bench_session_service import (
    LEFT_REF,
    RESTART_REQUIRED,
    RIGHT_REF,
    TWIN_NAME,
    _svc_actor,
    _svc_arm,
    _svc_body,
    _svc_picked,
    _svc_project,
    _svc_refused,
    _svc_twin,
    _svc_user,
    _SvcBench,
    _SvcLocal,
)
from test_bench_session_service import bench as bench

PORT_REF = "usb:port-3-1.4"


class _AttachLocal(_SvcLocal):
    """`_SvcLocal` whose robot opener can find a brain missing, and can run something first."""

    def __init__(self) -> None:
        super().__init__()
        #: the bindings (a ref without its `usb:`) of the brains that are not plugged in
        self.down: set[str] = set()
        #: awaited inside the next robot open, once
        self.before_open: Callable[[], Awaitable[object]] | None = None

    async def open_robot(
        self, config: dict[str, Any], *, project_id: uuid.UUID, user_id: uuid.UUID | None = None
    ) -> TapConn:
        if config["identity"]["binding"] in self.down:
            raise DeviceNotFoundError("not plugged in")
        hook, self.before_open = self.before_open, None
        if hook is not None:
            await hook()
        return await super().open_robot(config, project_id=project_id, user_id=user_id)


def _attach_robot_body(robot: uuid.UUID) -> BenchSessionIn:
    return _svc_body("real", provider="robot", robot_entity_id=str(robot))


def _attach_filter(bench: _SvcBench, project: uuid.UUID, session_id: uuid.UUID) -> object:
    """The session's ingest filter as the manager keeps it (None takes everything)."""
    return bench.manager._find(project, session_id).only_parts


# ------------------------------------------------- a start that picks nothing takes everything


@pytest.mark.parametrize("provider", ["robot", "hardware"])
async def test_a_whole_robot_start_over_a_picked_parts_session_takes_everything(
    bench: _SvcBench, db: AsyncSession, provider: str
) -> None:
    """One brain: the picked-parts session holds every brain the robot needs, so the start
    attaches, and the session then listens to the whole robot."""
    project, arm = await _svc_arm(db)
    actor = _svc_actor(project)
    picked, other = arm.parts[0], arm.parts[1]
    bench.manager._plumbing = TelemetryPlumbing(
        InMemoryTelemetryBuffer(), DictEntityResolver({(project, "arm/2"): other})
    )
    whole_body = (
        _attach_robot_body(arm.robot)
        if provider == "robot"
        else _svc_body("real", provider="hardware", entity_id=str(arm.robot))
    )

    first = await open_bench_session(bench.deps, db, actor, _svc_picked(picked))
    (conn,) = bench.local.conns
    await conn.tap(TelemetryPacket(device_id="arm/2", timestamp=utcnow(), values={"a": 1.0}))
    filtered = bench.manager.get(project, first.record.id).counts
    whole = await open_bench_session(bench.deps, db, actor, whole_body, restart="refuse")
    await conn.tap(TelemetryPacket(device_id="arm/2", timestamp=utcnow(), values={"a": 1.0}))

    assert first.record.subject is not None and first.record.subject.kind == "parts"
    assert filtered == {"ingested": 0, "unresolved": 0}  # another part of the robot was dropped
    assert (whole.attached, whole.record.id) == (True, first.record.id)
    assert (whole.restarted, whole.widened) == ((), ())
    assert whole.record.subject == BenchSubject(kind="robot", root_id=arm.robot, name=ROBOT_NAME)
    assert _attach_filter(bench, project, first.record.id) is None
    after = bench.manager.get(project, first.record.id)
    assert after.counts == {"ingested": 1, "unresolved": 0} and after.part_ids == [other]
    assert len(bench.local.opened) == 1 and len(bench.manager.started) == 1  # nothing new opened


async def test_a_whole_robot_start_that_overlaps_picked_parts_sessions_widens_each_to_everything(
    bench: _SvcBench, db: AsyncSession
) -> None:
    """Two brains. A partial overlap opens the missing brain and the holder takes everything;
    where the caller's sessions hold every brain between them, each takes everything."""
    project = await _svc_project(db)
    twin = await _svc_twin(db, project)
    actor = _svc_actor(project)
    whole_robot = BenchSubject(kind="robot", root_id=twin.robot, name=TWIN_NAME)

    left = await open_bench_session(bench.deps, db, actor, _svc_picked(twin.left))
    partial = await open_bench_session(
        bench.deps, db, actor, _attach_robot_body(twin.robot), restart="refuse"
    )
    after_partial = bench.manager.get(project, left.record.id).subject
    await bench.manager.stop(project, partial.record.id)
    narrow = await open_bench_session(bench.deps, db, actor, _svc_picked(twin.left))
    right = await open_bench_session(bench.deps, db, actor, _svc_picked(twin.right))
    between = await open_bench_session(
        bench.deps, db, actor, _attach_robot_body(twin.robot), restart="refuse"
    )

    # the partial overlap: only the right brain opens, unfiltered, and the left holder widens
    assert (partial.attached, partial.widened) == (False, (left.record.id,))
    assert partial.record.id != left.record.id and partial.record.subject == whole_robot
    opened = bench.manager.started[1]
    assert (opened["device_refs"], opened["only_parts"]) == (frozenset({RIGHT_REF}), None)
    assert after_partial == whole_robot
    # a later pick of a part on a brain that takes everything changes nothing
    assert (narrow.attached, narrow.record.id) == (True, left.record.id)
    assert narrow.record.subject == whole_robot
    # both brains held between two sessions: the oldest is attached to, the other widened
    assert right.record.subject is not None and right.record.subject.part_ids == [twin.right]
    assert (between.attached, between.record.id) == (True, left.record.id)
    assert between.widened == (right.record.id,)
    assert bench.manager.get(project, right.record.id).subject == whole_robot
    for session_id in (left.record.id, right.record.id):
        assert _attach_filter(bench, project, session_id) is None
    assert len(bench.local.opened) == 3  # left, right (the partial), right again: no more


# ------------------------------------------------------ a session an onboarding path opened


async def test_a_bench_start_attaches_to_the_session_an_onboarding_path_opened(
    bench: _SvcBench, db: AsyncSession
) -> None:
    project, arm = await _svc_arm(db)
    actor, mate = _svc_actor(project), _svc_actor(project)
    robot = await db.get(GraphEntity, arm.robot)
    assert robot is not None

    session_id, error = await start_robot_session(
        bench.manager, bench.local, project, robot, 1.0, session=db, account_id=actor.user.id
    )
    assert session_id is not None and error is None
    held = bench.manager.holders(project, actor.user.id, {DEVICE_REF})
    whole = await open_bench_session(
        bench.deps, db, actor, _attach_robot_body(arm.robot), restart="refuse"
    )
    picked = await open_bench_session(
        bench.deps, db, actor, _svc_picked(arm.parts[0]), restart="refuse"
    )
    asked_by_the_attaches = list(bench.local.asked)
    # a teammate's start is no attach: it goes to the runner, whose serial owner refuses it
    bench.local.robot_error = DeviceBusyError(DEVICE_REF, "session")
    busy = await _svc_refused(
        open_bench_session(bench.deps, db, mate, _attach_robot_body(arm.robot))
    )

    assert held == [(session_id, frozenset({DEVICE_REF}))]
    assert [(one.attached, one.record.id) for one in (whole, picked)] == [(True, session_id)] * 2
    # the onboarding path stated no subject: the record is presented as the robot it is of
    assert bench.manager.get(project, session_id).subject is None
    whole_robot = BenchSubject(kind="robot", root_id=arm.robot, name=ROBOT_NAME)
    assert (picked.record.started_via, picked.record.subject) == ("hardware", whole_robot)
    assert _attach_filter(bench, project, session_id) is None  # it still takes everything
    assert asked_by_the_attaches == []  # an attach asks no restart question
    assert bench.local.asked == [DEVICE_REF]  # the teammate's start is a fresh open: it asks
    assert len(bench.local.opened) == 1 and len(bench.manager.list(project)) == 1
    assert (busy.status_code, busy.code) == (409, "device_busy")
    assert bench.manager.holders(project, mate.user.id, {DEVICE_REF}) == []


# ------------------------------------------------------- a holder has the brain open now


async def test_a_start_after_the_pump_died_sweeps_the_dead_session_then_asks_and_opens(
    bench: _SvcBench, db: AsyncSession
) -> None:
    """A dead session holds nothing. It is ended before the attach is planned, so the restart
    question is asked about a board nothing holds any more, and a fresh session opens."""
    project, arm = await _svc_arm(db)
    actor = _svc_actor(project, user=_svc_user(consent=True))
    body = _attach_robot_body(arm.robot)
    closed_when_asked: list[bool] = []
    ask = bench.local.listen_restarts

    def asking(device_ref: str) -> bool:
        closed_when_asked.append(bench.local.conns[-1].closed)
        return ask(device_ref)

    first = await open_bench_session(bench.deps, db, actor, body)
    vars(bench.local)["listen_restarts"] = asking
    bench.local.conns[0]._status = LiveStatus.DISCONNECTED  # its pump has finished
    bench.local.restarts = {DEVICE_REF}

    refused = await _svc_refused(open_bench_session(bench.deps, db, actor, body, restart="refuse"))
    swept = bench.manager.get(project, first.record.id)
    again = await open_bench_session(bench.deps, db, actor, body, restart="allow")
    bench.local.conns[1]._status = LiveStatus.DISCONNECTED
    planned = await planned_restart(bench.deps, db, actor, body)
    events = list(await db.scalars(select(DataEvent.event_type)))

    assert (refused.status_code, refused.code, refused.message) == (
        409,
        "restart_required",
        RESTART_REQUIRED,
    )
    assert refused.details == [{"device_ref": DEVICE_REF}]
    assert swept.status == "ended" and bench.local.conns[0].closed
    assert (again.attached, again.restarted) == (False, (DEVICE_REF,))
    assert again.record.id != first.record.id
    assert planned == RestartPlan(refs=(DEVICE_REF,), subject_name=ROBOT_NAME)
    assert bench.manager.get(project, again.record.id).status == "ended"  # the plan swept too
    assert closed_when_asked == [True, True, True]  # never asked while a dead session held it
    assert len(bench.local.opened) == 2
    assert events == ["bench.session_started"] * 2


@pytest.mark.parametrize("asked_for", ["the open", "the plan"])
async def test_a_sweep_that_fails_refuses_with_a_typed_error_and_opens_nothing(
    bench: _SvcBench, db: AsyncSession, asked_for: str
) -> None:
    """Nothing is planned, asked or opened over sessions not known to be live: a typed
    refusal, never a raw error out of the service. The dead session is ended all the same, so
    the next start opens."""
    project, arm = await _svc_arm(db)
    actor = _svc_actor(project)
    body = _attach_robot_body(arm.robot)
    first = await open_bench_session(bench.deps, db, actor, body, restart="refuse")
    bench.local.conns[0]._status = LiveStatus.DISCONNECTED

    async def failing(project_id: uuid.UUID, session_id: uuid.UUID) -> None:
        raise RuntimeError("the robot's connection state could not be saved")

    bench.manager.on_ended = failing
    refused = await _svc_refused(
        open_bench_session(bench.deps, db, actor, body)
        if asked_for == "the open"
        else planned_restart(bench.deps, db, actor, body)
    )
    bench.manager.on_ended = None
    after_refusal = (list(bench.local.asked), len(bench.local.opened))
    again = await open_bench_session(bench.deps, db, actor, body, restart="refuse")

    assert (refused.status_code, refused.code, refused.message) == (
        503,
        "source_unavailable",
        "robot could not be started",
    )
    assert after_refusal == ([DEVICE_REF], 1)  # the first start's question and open, no more
    assert bench.manager.get(project, first.record.id).status == "ended"
    assert (again.attached, again.record.status) == (False, "active")


async def test_a_brain_the_session_could_not_open_is_not_attached_to(
    bench: _SvcBench, db: AsyncSession
) -> None:
    project = await _svc_project(db)
    twin = await _svc_twin(db, project)
    actor = _svc_actor(project)
    local = bench.local = _AttachLocal()
    local.down = {"BBB"}  # the right brain is unplugged when the robot starts

    robot = await open_bench_session(bench.deps, db, actor, _attach_robot_body(twin.robot))
    local.down = set()
    local.restarts = {RIGHT_REF}
    refused = await _svc_refused(
        open_bench_session(bench.deps, db, actor, _svc_picked(twin.right), restart="refuse")
    )
    planned = await planned_restart(bench.deps, db, actor, _svc_picked(twin.right))
    part = await open_bench_session(bench.deps, db, actor, _svc_picked(twin.right))
    held = await open_bench_session(bench.deps, db, actor, _svc_picked(twin.left), restart="refuse")

    assert robot.record.device is not None
    assert [row["device_ref"] for row in robot.record.device["unreachable"]] == [RIGHT_REF]
    assert bench.manager.started[0]["device_refs"] == frozenset({LEFT_REF, RIGHT_REF})
    # the robot's session never opened the right brain, so a part on it opens it: no attach
    assert (refused.code, refused.details) == ("restart_required", [{"device_ref": RIGHT_REF}])
    assert planned == RestartPlan(refs=(RIGHT_REF,), subject_name=TWIN_NAME)
    assert (part.attached, part.restarted) == (False, (RIGHT_REF,))
    assert part.record.id != robot.record.id
    assert bench.manager.started[1]["device_refs"] == frozenset({RIGHT_REF})
    # a part on the brain it did open still attaches
    assert (held.attached, held.record.id) == (True, robot.record.id)
    assert [opened["config"]["identity"]["binding"] for opened in local.opened] == ["AAA", "BBB"]


# ------------------------------------------------- a holder that ended during the open


async def test_a_partial_overlap_does_not_report_a_holder_that_ended_during_the_open(
    bench: _SvcBench, db: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    project = await _svc_project(db)
    twin = await _svc_twin(db, project)
    actor = _svc_actor(project)
    local = bench.local = _AttachLocal()
    first = await open_bench_session(bench.deps, db, actor, _svc_picked(twin.left))

    async def stop_first() -> None:
        await bench.manager.stop(project, first.record.id)

    local.before_open = stop_first
    with caplog.at_level(logging.WARNING, logger="solus_api.livebench.bench_session_service"):
        wider = await open_bench_session(
            bench.deps, db, actor, _svc_picked(twin.left, twin.right), restart="allow"
        )

    assert (wider.attached, wider.widened) == (False, ())
    ended = bench.manager.get(project, first.record.id)
    assert ended.status == "ended"
    assert ended.subject is not None and ended.subject.part_ids == [twin.left]  # left as it was
    (warning,) = [r for r in caplog.records if "bench session not widened" in r.getMessage()]
    assert str(first.record.id) in warning.getMessage()


# ------------------------------------------------- a raw serial start by its tty path


async def test_a_serial_start_by_its_tty_path_asks_about_the_device_at_its_by_id_link(
    bench: _SvcBench, tmp_path: Path
) -> None:
    """The desktop sends the tty node; the detected row carries the by-id link to it. They are
    one device node, so the restart question is asked, and a board that does not restart opens
    without `allow_restart`. A path that resolves to no node still counts as restarting."""
    actor = _svc_actor()
    node, gone = tmp_path / "ttyUSB0", tmp_path / "ttyUSB9"
    node.touch()
    link = tmp_path / "by-id" / "usb-1a86_USB_Serial-if00-port0"
    link.parent.mkdir()
    link.symlink_to(node)
    bench.local.devices = [{"device_ref": PORT_REF, "last_seen_path": str(link)}]

    started = await open_bench_session(
        bench.deps,
        bench.no_graph,
        actor,
        _svc_body("real", provider="serial", confirmed_device_path=str(node)),
        restart="refuse",
    )
    refused = await _svc_refused(
        open_bench_session(
            bench.deps,
            bench.no_graph,
            actor,
            _svc_body("real", provider="serial", confirmed_device_path=str(gone)),
            restart="refuse",
        )
    )

    assert started.restarted == () and bench.local.asked == [PORT_REF]
    assert started.record.device is not None and "restarted" not in started.record.device
    assert (refused.code, refused.details) == ("restart_required", [{"device_ref": str(gone)}])
    assert [opened["kind"] for opened in bench.local.opened] == ["serial"]
