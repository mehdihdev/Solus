"""SOLUSDEV-326 P8-T9: `hardware.run_routine`, the approval and the start.

agent/tools/hardware_routine.py.

The servo, the live session and the runs service are fakes (nothing opens a port); the graph, the
gates, the planner (`livebench.local.plan_routine`), the registry and the conversation rows are
real. The model sends a routine and a robot, never a bound, a servo id or a tick.
"""
# ruff: noqa: F401, F811 — the rigs' fixtures are imported into this namespace for pytest to find

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from guided_rig import bus_refused
from hardware_host_rig import hc_identity, hc_room
from routine_rig import FakeRoutineHandle
from solus_api.agent import turn_context
from solus_api.agent.tools import hardware_bus_gate as gate
from solus_api.agent.tools import hardware_routine as hr
from solus_api.agent.tools.hardware_bus_names import DECIDING_CONFIRMATION, RUN_ROUTINE
from solus_api.agent.tools.hardware_routine import RunHardwareRoutine
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.core.errors import APIError
from solus_api.graph.live import LiveHub
from solus_api.graph.read_scope import bind_scope
from solus_api.hardware.config import (
    CalibrationMode,
    EntityHardwareConfig,
    FieldProvenance,
    PartCalibration,
    PartConfig,
    PartLimits,
    ProvenanceRecord,
)
from solus_api.hardware.routines import ROUTINES
from solus_api.hardware.store import put_entity_config
from solus_api.livebench.findings.raised_fanout import RAISED
from solus_api.livebench.runs import service as runs_service
from solus_api.models import (
    ConfirmationStatus,
    Conversation,
    DataEvent,
    Domain,
    GraphEntity,
    SolMode,
    ToolConfirmation,
    User,
)
from solus_api.services.physical_robots import PhysicalRobotService
from sqlalchemy import select
from test_hardware_bus_gate import DRIVER, REF, BusLocal
from test_hardware_cards import _approve as _approve_row
from test_hardware_cards import _factory, _park, _ran, _refused
from test_ssh_hosts import World

from livebench import local as lb_local

USER = {"by": "user", "source": None}
SEEDED = ProvenanceRecord(by=FieldProvenance.USER)
ZERO, PER = 2048.0, 4095 / 360  # ticks = ZERO + degrees * PER
RANGE = (1024, 3072)  # about -90 to +90 degrees: a span of 180, so 20 % is 36 degrees
NO_SESSION = "Connect Arm on Live Bench first: the run needs its live readings to stop safely."
CHANGED = "What this card showed has changed. Nothing moved."
DRIFT = "The arm moved since this card; ask again."


class RLocal(BusLocal):
    """The local facade as far as the tool reads it: the real planner, a scripted start."""

    def __init__(self) -> None:
        super().__init__()
        self.handle = FakeRoutineHandle(total_s=4.0)
        self.started: list[tuple[Any, ...]] = []
        self.start_error: Exception | None = None

    def plan_routine(self, request: Any, joints: Any, from_sim: Any = None) -> dict[str, Any]:
        return lb_local.plan_routine(request, joints, from_sim)

    def start_routine(self, ref: str, plan: Any, **kw: Any) -> FakeRoutineHandle:
        if self.start_error is not None:
            raise self.start_error
        self.started.append((ref, plan, kw))
        return self.handle


class Rig:
    """Everything one test pokes: the arm, its live ticks, the session list, the runs calls."""

    def __init__(self, w: World, local: RLocal) -> None:
        self.w, self.local = w, local
        self.robot: GraphEntity
        self.parts: list[GraphEntity] = []
        self.ticks = {1: 2048, 2: 2048, 3: 2048}
        self.session_id = uuid.uuid4()
        self.sessions: list[Any] = []
        self.runs: list[dict[str, Any]] = []
        self.stops: list[dict[str, Any]] = []
        self.start_error: APIError | None = None
        self.live_error: Exception | None = None
        self.stale = False
        self.run_id = uuid.uuid4()
        self.captures = SimpleNamespace(active={})

    def connect(self, ref: str = REF, robot: uuid.UUID | None = None) -> None:
        self.sessions = [
            SimpleNamespace(
                id=self.session_id,
                status="active",
                mode="real",
                robot_entity_id=robot or self.robot.id,
                device={"device_ref": ref},
            )
        ]

    def tool(self, engine: Any, user: User | None = None) -> RunHardwareRoutine:
        heard = {p.id: self.robot.id for p in self.parts}  # the session listens to every joint
        bench = SimpleNamespace(
            list=lambda p, **kw: list(self.sessions),
            roots_of=lambda *a: heard,
            owner_of=lambda *a: self.w.owner.id,  # the rig's session is its onboarder's
        )
        return RunHardwareRoutine(
            _factory(engine),
            self.w.project.id,
            (user or self.w.owner).id,
            self.local,
            LiveHub(),
            bench_sessions=bench,
            captures=self.captures,
            artifacts=object(),
        )

    def registry(self, engine: Any, user: User | None = None) -> ToolRegistry:
        registry = ToolRegistry()
        registry.register(self.tool(engine, user))
        return registry

    def args(self, **kw: Any) -> dict[str, Any]:
        joint = str(self.parts[0].id)
        return {"robot_id": str(self.robot.id), "routine": "jog", "joint": joint, "by": 10, **kw}


async def _arm(
    w: World,
    *,
    calibrated: tuple[bool, ...] = (True, True, True),
    limits: dict[str, Any] | None = None,
) -> tuple[GraphEntity, list[GraphEntity]]:
    robot = await PhysicalRobotService(w.db).create(
        w.project.id, "Arm", in_graph=True, onboarded_by=w.owner.id
    )
    parts, bus_map = [], []
    for index in (1, 2, 3):
        part = GraphEntity(
            project_id=w.project.id,
            kind="part",
            domain=Domain.PROJECT,
            origin="manual",
            name=f"servo{index}",
            attrs={},
        )
        w.db.add(part)
        await w.db.flush()
        parts.append(part)
        bus_map.append(
            {
                "protocol": DRIVER,
                "address": str(index),
                "part_entity_id": str(part.id),
                "model": "STS3215",
            }
        )
    document = {
        "entity_id": str(robot.id),
        "identity": [
            {
                "kind": "mcu",
                "binding": {"kind": "usb_serial", "binding": "AAA"},
                "protocol": {"driver_id": DRIVER, "params": {"baud": 1000000}},
            }
        ],
        "bus_map": bus_map,
        "provenance": {"identity": USER, "bus_map": USER},
    }
    await put_entity_config(
        w.db, w.project.id, robot, EntityHardwareConfig.model_validate(document),
        expected_version=0, created_by=None,
    )  # fmt: skip
    for part, ok in zip(parts, calibrated, strict=True):
        values: dict[str, float | int] = (
            {"range_min": RANGE[0], "range_max": RANGE[1]} if ok else {}
        )
        component = PartConfig(
            calibration=PartCalibration(mode=CalibrationMode.DEGREES, values=values),
            limits=PartLimits(values=dict(limits or {})),
        )
        part_config = EntityHardwareConfig(
            entity_id=part.id, component=component, provenance={"component": SEEDED}
        )
        await put_entity_config(
            w.db, w.project.id, part, part_config, expected_version=0, created_by=None
        )
    await w.db.commit()
    return robot, parts


@pytest.fixture
def rlocal(monkeypatch: pytest.MonkeyPatch) -> RLocal:
    monkeypatch.setattr(gate, "authorized_sources", lambda *a, **k: [{"source_ref": "s"}])
    return RLocal()


@pytest.fixture(autouse=True)
def _clean_registry() -> Iterator[None]:
    ROUTINES._ops.clear()  # noqa: SLF001
    ROUTINES._reserved.clear()  # noqa: SLF001
    yield
    ROUTINES._ops.clear()  # noqa: SLF001
    ROUTINES._reserved.clear()  # noqa: SLF001


@pytest.fixture
async def rig(hc_room: World, rlocal: RLocal, monkeypatch: pytest.MonkeyPatch) -> Rig:
    return await build_rig(hc_room, rlocal, monkeypatch)


async def build_rig(
    hc_room: World, rlocal: RLocal, monkeypatch: pytest.MonkeyPatch, **arm: Any
) -> Rig:
    r = Rig(hc_room, rlocal)
    r.robot, r.parts = await _arm(hc_room, **arm)
    r.connect()
    owner = await hc_room.db.get(User, hc_room.owner.id)
    assert owner is not None
    owner.sol_mode = SolMode.EXPERT
    await hc_room.db.commit()

    def live(ref: str, *, project_id: Any, user_id: Any) -> dict[int, int] | None:
        if r.live_error is not None:
            raise r.live_error
        return None if r.stale else dict(r.ticks)

    def pairs(driver: str, brain: Any) -> dict[str, tuple[int, float, float]]:
        found = {}
        for row in brain.bus_map:
            part = brain.parts.get(str(row.part_entity_id))
            if part is not None and part.calibration and "range_min" in part.calibration.values:
                found[str(row.part_entity_id)] = (int(row.address), ZERO, PER)
        return found

    async def start_run(db: Any, **kw: Any) -> Any:
        if r.start_error is not None:
            raise r.start_error
        r.runs.append(kw)
        return SimpleNamespace(id=r.run_id)

    async def stop_run(db: Any, **kw: Any) -> Any:
        r.stops.append(kw)
        return SimpleNamespace(id=kw["run_id"])

    rlocal.live_ticks = live  # type: ignore[attr-defined]
    rlocal.tick_pairs = pairs  # type: ignore[attr-defined]
    monkeypatch.setattr(runs_service, "start_run", start_run)
    monkeypatch.setattr(runs_service, "stop_run", stop_run)
    return r


def _said(result: Any) -> str:
    assert result.error is not None
    return str(result.error.message)


async def conversation_of(w: World, user: User | None = None) -> Conversation:
    conversation = Conversation(
        project_id=w.project.id, team_id=w.project.team_id, created_by=(user or w.owner).id
    )
    w.db.add(conversation)
    await w.db.commit()
    turn_context._CONVERSATION.set(conversation.id)  # noqa: SLF001
    return conversation


async def park(
    engine: Any, rig: Rig, args: dict[str, Any], user: User | None = None, **kw: Any
) -> Any:
    who = user or rig.w.owner
    return await _park(
        engine, rig.registry(engine, who), str(rig.w.project.team_id), rig.w.project.id, who.id,
        RUN_ROUTINE, args, **kw,
    )  # fmt: skip


async def refusal(
    engine: Any, rig: Rig, args: dict[str, Any], code: ToolErrorCode | None = None
) -> str:
    await conversation_of(rig.w)
    parked = await park(engine, rig, args)
    error = parked.result.error
    assert parked.confirmation_id is None and error is not None, "this call must park nothing"
    assert code is None or error.code is code, error
    return str(error.message)


async def _approve(*args: Any) -> Any:
    """The decide route binds the row being decided around the approve path; so does the test."""
    bound = DECIDING_CONFIRMATION.set(str(args[2].confirmation_id))
    try:
        return await _approve_row(*args)
    finally:
        DECIDING_CONFIRMATION.reset(bound)


async def approved(engine: Any, rig: Rig, args: dict[str, Any] | None = None) -> tuple[Any, Any]:
    await conversation_of(rig.w)
    parked = await park(engine, rig, args or rig.args())
    assert parked.confirmation_id is not None, parked.result.error
    result = await _approve(engine, rig.registry(engine), parked, rig.w.project.id, rig.w.owner.id)
    return parked, result


# --- the plan refuses before anything parks ------------------------------------------------------


async def test_a_call_with_no_live_session_parks_nothing(engine: Any, rig: Rig) -> None:
    rig.sessions = []
    assert await refusal(engine, rig, rig.args()) == NO_SESSION


async def test_a_session_that_is_not_the_callers_own_is_refused_the_same_way(
    engine: Any, rig: Rig
) -> None:
    rig.live_error = bus_refused("Connect the robot on Live Bench first.")
    assert await refusal(engine, rig, rig.args()) == NO_SESSION


async def test_a_stale_sweep_asks_the_person_to_wait(engine: Any, rig: Rig) -> None:
    rig.stale = True
    words = await refusal(engine, rig, rig.args())
    assert words.endswith("has no fresh readings yet: wait a moment and ask again.")


async def test_a_session_of_another_robot_is_no_session(engine: Any, rig: Rig) -> None:
    rig.connect(robot=uuid.uuid4())
    assert await refusal(engine, rig, rig.args()) == NO_SESSION


async def test_a_robot_that_is_not_there_is_not_found(engine: Any, rig: Rig) -> None:
    words = await refusal(
        engine, rig, rig.args(robot_id=str(uuid.uuid4())), ToolErrorCode.NOT_FOUND
    )
    assert words == "No such robot."


async def test_guide_mode_refuses(engine: Any, rig: Rig) -> None:
    owner = await rig.w.db.get(User, rig.w.owner.id)
    assert owner is not None
    owner.sol_mode = SolMode.GUIDE
    await rig.w.db.commit()
    words = await refusal(engine, rig, rig.args())
    assert words == (
        "This turn only explains: Solus does not move hardware here. "
        "Describe the routine and its steps instead."
    )


async def test_another_member_who_did_not_onboard_the_arm_is_refused(engine: Any, rig: Rig) -> None:
    mate = await rig.w.db.get(User, rig.w.mate.id)
    assert mate is not None
    mate.sol_mode = SolMode.EXPERT
    await rig.w.db.commit()
    await conversation_of(rig.w, rig.w.mate)
    parked = await park(engine, rig, rig.args(), rig.w.mate)
    error = parked.result.error
    assert parked.confirmation_id is None and error is not None
    assert error.code in (ToolErrorCode.UNAUTHORIZED, ToolErrorCode.NOT_FOUND)
    assert rig.local.started == [] and rig.runs == []


@pytest.mark.parametrize(
    ("change", "words"),
    [
        ({"by": 40}, "servo1 would move more than 20% of its range: a routine may not."),
        ({"by": 0}, "A jog must move the joint."),
        ({"joint": str(uuid.uuid4())}, "is not a joint of this robot."),
    ],
)
async def test_a_jog_above_a_cap_or_off_the_robot_is_refused_with_words(
    engine: Any, rig: Rig, change: dict[str, Any], words: str
) -> None:
    assert words in await refusal(engine, rig, rig.args(**change))
    assert rig.runs == [] and rig.local.started == []


async def test_a_duration_over_five_seconds_is_refused(engine: Any, rig: Rig) -> None:
    sweep = {"joint": str(rig.parts[0].id), "lower": -10, "upper": 10, "speed": 10}
    args = {"robot_id": str(rig.robot.id), "routine": "sweep", "sweep": sweep, "duration_s": 6}
    assert await refusal(engine, rig, args) == "A routine lasts at most 5 seconds."


async def test_an_uncalibrated_joint_is_refused(
    engine: Any, hc_room: World, rlocal: RLocal, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = await build_rig(hc_room, rlocal, monkeypatch, calibrated=(False, True, True))
    words = await refusal(engine, rig, rig.args())
    assert words == "servo1 is not calibrated: Calibrate it first."


async def test_a_config_limit_wins_over_the_request_and_the_card_says_so(
    engine: Any, hc_room: World, rlocal: RLocal, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = await build_rig(hc_room, rlocal, monkeypatch, limits={"position_max_deg": 4})
    await conversation_of(hc_room)
    parked = await park(engine, rig, rig.args(by=10))
    assert parked.confirmation_id is not None, parked.result.error
    row = next(r for r in parked.preview if r["label"] == "servo1")
    assert "4 deg" in row["after"] and "limited by config" in row["after"]
    assert "requested" in row["after"]


async def test_the_calibrated_margin_clamps_a_target_near_the_end(engine: Any, rig: Rig) -> None:
    rig.ticks[1] = (
        2910  # about 76 degrees: +10 asks 86, the end margin (5 % of 180 = 9) stops at about 81
    )
    await conversation_of(rig.w)
    parked = await park(engine, rig, rig.args(by=10))
    assert parked.confirmation_id is not None, parked.result.error
    row = next(r for r in parked.preview if r["label"] == "servo1")
    assert "limited by calibration" in row["after"]


async def test_an_open_warning_finding_refuses_the_start(
    engine: Any, rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def open_warning(*a: Any, **kw: Any) -> tuple[list[Any], dict[str, Any]]:
        return [object()], {}

    monkeypatch.setattr(hr, "list_findings", open_warning)
    assert await refusal(engine, rig, rig.args()) == (
        "Clear the open warning on Arm first: Solus does not move it while one is open."
    )


async def test_four_active_runs_refuse_at_park(engine: Any, rig: Rig) -> None:
    rig.captures.active = {
        uuid.uuid4(): SimpleNamespace(project_id=rig.w.project.id, info=SimpleNamespace(id=i))
        for i in range(4)
    }
    assert await refusal(engine, rig, rig.args()) == "Four runs are already active. Stop one first."


async def test_a_model_cannot_supply_a_bound_or_a_servo(engine: Any, rig: Rig) -> None:
    await conversation_of(rig.w)
    for extra in ({"servo_id": 1}, {"lower": 0}, {"ticks": 5}, {"torque_limit": 1}):
        parked = await park(engine, rig, rig.args(**extra))
        assert parked.confirmation_id is None


# --- approval ------------------------------------------------------------------------------------


async def test_a_call_never_auto_runs_and_invoke_needs_a_card(engine: Any, rig: Rig) -> None:
    await conversation_of(rig.w)
    parked = await park(engine, rig, rig.args())
    assert parked.confirmation_id is not None and rig.local.started == []
    assert rig.runs == [] and ROUTINES._ops == {}  # noqa: SLF001
    with pytest.raises(Exception, match="only once the person approves"):
        await rig.tool(engine).invoke(rig.args())


async def test_approval_replays_the_stored_plan_and_files_the_run_first(
    engine: Any, rig: Rig
) -> None:
    parked, result = await approved(engine, rig)
    done = _ran(result)
    assert uuid.UUID(done["run_id"]) == rig.run_id and done["routine_id"]
    ((ref, wire, kw),) = rig.local.started
    assert ref == REF and kw == {"project_id": rig.w.project.id, "user_id": rig.w.owner.id}
    stored = parked.args["shown"]["plan"]
    assert wire == stored  # only what the card showed
    (run,) = rig.runs
    record = run["routine"]
    assert record.kind == "jog" and record.approver_id == rig.w.owner.id
    assert record.confirmation_id == str(parked.confirmation_id) and record.from_sim_run is None
    assert record.torque_limit_fraction == 0.5 and run["session_id"] == rig.session_id
    assert run["name"].startswith("Routine: ")
    op = ROUTINES.get(done["routine_id"])
    assert op is not None and op.run_id == str(rig.run_id) and op.device_ref == REF


async def test_approval_emits_a_counts_only_event(engine: Any, rig: Rig) -> None:
    await approved(engine, rig)
    rows = (
        await rig.w.db.scalars(
            select(DataEvent).where(DataEvent.event_type == "hardware.routine_started")
        )
    ).all()
    (event,) = rows
    assert event.payload == {
        "kind": "jog",
        "joints": 1,
        "duration_s": event.payload["duration_s"],
        "from_sim": False,
        "routed": False,
    }


async def test_a_moved_arm_refuses_and_nothing_moves(engine: Any, rig: Rig) -> None:
    await conversation_of(rig.w)
    parked = await park(engine, rig, rig.args())
    rig.ticks[1] = 2048 + 80  # about 7 degrees: past 2 % of the span
    result = await _approve(engine, rig.registry(engine), parked, rig.w.project.id, rig.w.owner.id)
    assert not result.ok and DRIFT in _said(result)
    assert rig.runs == [] and rig.local.started == []


async def test_a_small_drift_under_two_percent_still_runs(engine: Any, rig: Rig) -> None:
    await conversation_of(rig.w)
    parked = await park(engine, rig, rig.args())
    rig.ticks[1] = 2048 + 20  # about 1.8 degrees: under 3.6
    _ran(await _approve(engine, rig.registry(engine), parked, rig.w.project.id, rig.w.owner.id))
    assert len(rig.local.started) == 1


async def test_changed_config_refuses_and_nothing_moves(
    engine: Any, rig: Rig, hc_room: World
) -> None:
    await conversation_of(rig.w)
    parked = await park(engine, rig, rig.args())
    part = await hc_room.db.get(GraphEntity, rig.parts[0].id)
    assert part is not None
    from solus_api.hardware.store import read_entity_config

    _, current = await read_entity_config(hc_room.db, hc_room.project.id, part.id)
    assert current is not None and current.component is not None
    changed = current.model_copy(
        update={
            "component": current.component.model_copy(
                update={"limits": PartLimits(values={"position_max_deg": 3})}
            )
        }
    )
    await put_entity_config(
        hc_room.db, hc_room.project.id, part, changed, expected_version=1, created_by=None
    )
    await hc_room.db.commit()
    result = await _approve(engine, rig.registry(engine), parked, rig.w.project.id, rig.w.owner.id)
    assert not result.ok and CHANGED in _said(result)
    assert rig.runs == [] and rig.local.started == []


async def test_a_finding_raised_between_park_and_approval_refuses(
    engine: Any, rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    await conversation_of(rig.w)
    parked = await park(engine, rig, rig.args())

    async def open_warning(*a: Any, **kw: Any) -> tuple[list[Any], dict[str, Any]]:
        return [object()], {}

    monkeypatch.setattr(hr, "list_findings", open_warning)
    result = await _approve(engine, rig.registry(engine), parked, rig.w.project.id, rig.w.owner.id)
    assert not result.ok and "Clear the open warning on Arm" in str(
        result.error and result.error.message
    )
    assert rig.local.started == []


async def test_the_session_ending_before_approval_refuses(engine: Any, rig: Rig) -> None:
    await conversation_of(rig.w)
    parked = await park(engine, rig, rig.args())
    rig.sessions = []
    result = await _approve(engine, rig.registry(engine), parked, rig.w.project.id, rig.w.owner.id)
    assert not result.ok and NO_SESSION in _said(result)
    assert rig.runs == []


# --- failures after the run started stop it ------------------------------------------------------


async def test_a_refused_run_start_moves_nothing(engine: Any, rig: Rig) -> None:
    await conversation_of(rig.w)
    parked = await park(engine, rig, rig.args())
    rig.start_error = APIError(409, "run_limit", "Stop an active run before starting another")
    result = await _approve(engine, rig.registry(engine), parked, rig.w.project.id, rig.w.owner.id)
    assert not result.ok and "Four runs are already active. Stop one first." in _said(result)
    assert rig.local.started == [] and rig.stops == []


async def test_a_start_failure_stops_the_run_with_a_reason(engine: Any, rig: Rig) -> None:
    await conversation_of(rig.w)
    parked = await park(engine, rig, rig.args())
    rig.local.start_error = bus_refused("Connect the robot on Live Bench first.")
    result = await _approve(engine, rig.registry(engine), parked, rig.w.project.id, rig.w.owner.id)
    assert not result.ok and "The routine did not start. Nothing moved." in _said(result)
    (stop,) = rig.stops
    assert stop["run_id"] == rig.run_id and stop["end_reason"] == "not_started"
    assert ROUTINES._ops == {}  # noqa: SLF001


async def test_a_second_routine_on_the_adapter_is_refused_and_its_run_stopped(
    engine: Any, rig: Rig
) -> None:
    _, first = await approved(engine, rig)
    _ran(first)
    await conversation_of(rig.w)
    parked = await park(engine, rig, rig.args(by=5))
    # parking is allowed (the check is at start); approval is refused by the registry
    result = await _approve(engine, rig.registry(engine), parked, rig.w.project.id, rig.w.owner.id)
    assert not result.ok and "You already have a routine running. Stop it first." in _said(result)
    assert [s["end_reason"] for s in rig.stops] == ["not_started"]
    assert len(rig.local.started) == 1 and rig.local.handle.stops == []  # refused before moving


# --- the end -------------------------------------------------------------------------------------


async def test_the_end_stops_the_run_with_the_reason_and_unsubscribes(
    engine: Any, rig: Rig
) -> None:
    _, result = await approved(engine, rig)
    routine = _ran(result)["routine_id"]
    key = (rig.w.project.id, rig.robot.id)
    assert RAISED._listeners.get(key)  # noqa: SLF001
    await ROUTINES.stop(routine, "stopped")
    (stop,) = rig.stops
    assert stop["end_reason"] == "stopped" and stop["run_id"] == rig.run_id
    assert not RAISED._listeners.get(key)  # noqa: SLF001
    row = await rig.w.db.scalar(
        select(ToolConfirmation).where(ToolConfirmation.tool == "hardware.routine_running")
    )
    assert row is not None


async def test_a_severe_finding_on_the_robot_stops_it_and_an_info_one_does_not(
    engine: Any, rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, result = await approved(engine, rig)
    routine = _ran(result)["routine_id"]
    severe: list[bool] = [False]

    async def severe_ids(sessions: Any, project: Any, ids: Any) -> set[Any]:
        return set(ids) if severe[0] else set()

    monkeypatch.setattr(hr, "severe_ids", severe_ids)
    ids = [uuid.uuid4()]
    await ROUTINES.on_raised(rig.w.project.id, rig.robot.id, ids)
    assert ROUTINES.get(routine) is not None
    severe[0] = True
    await ROUTINES.on_raised(rig.w.project.id, rig.robot.id, ids)
    assert ROUTINES.get(routine) is None and rig.stops[-1]["end_reason"] == "finding"


# --- admission precedes the start (a refusal writes nothing, moves nothing) -----------------------


async def _reserve_for(rig: Rig, user: Any, ref: str) -> Any:
    return await ROUTINES.reserve(
        {"duration_s": 1.0}, project_id=rig.w.project.id, user_id=user, conversation_id="c",
        robot_id="r", device_ref=ref, run_id="other", callbacks=hr._Callbacks(  # noqa: SLF001
            rig.tool(rig.local), uuid.uuid4(), lambda: None
        ),
    )  # fmt: skip


async def test_a_person_with_a_routine_in_flight_is_refused_before_anything_starts(
    engine: Any, rig: Rig
) -> None:
    await conversation_of(rig.w)
    parked = await park(engine, rig, rig.args())
    await _reserve_for(rig, rig.w.owner.id, "other-dev")
    result = await _approve(engine, rig.registry(engine), parked, rig.w.project.id, rig.w.owner.id)
    assert not result.ok and "You already have a routine running. Stop it first." in _said(result)
    assert rig.local.started == [] and rig.local.handle.stops == []
    assert [s["end_reason"] for s in rig.stops] == ["not_started"]


async def test_an_adapter_in_use_is_refused_before_anything_starts(engine: Any, rig: Rig) -> None:
    await conversation_of(rig.w)
    parked = await park(engine, rig, rig.args())
    await _reserve_for(rig, uuid.uuid4(), REF)
    result = await _approve(engine, rig.registry(engine), parked, rig.w.project.id, rig.w.owner.id)
    assert not result.ok and "A routine is already running on this adapter" in _said(result)
    assert rig.local.started == [] and rig.local.handle.stops == []


async def test_a_failed_start_releases_the_reservation(engine: Any, rig: Rig) -> None:
    await conversation_of(rig.w)
    parked = await park(engine, rig, rig.args())
    rig.local.start_error = bus_refused("Connect the robot on Live Bench first.")
    await _approve(engine, rig.registry(engine), parked, rig.w.project.id, rig.w.owner.id)
    assert ROUTINES._reserved == {}  # noqa: SLF001


async def test_a_cancel_during_the_start_stops_the_runner_and_frees_the_reservation(
    engine: Any, rig: Rig
) -> None:
    import threading

    await conversation_of(rig.w)
    parked = await park(engine, rig, rig.args())
    entered, go = threading.Event(), threading.Event()
    handle = rig.local.handle

    def slow(ref: str, plan: Any, **kw: Any) -> Any:
        entered.set()
        go.wait(5)
        return handle

    rig.local.start_routine = slow  # type: ignore[method-assign]
    task = asyncio.ensure_future(
        _approve(engine, rig.registry(engine), parked, rig.w.project.id, rig.w.owner.id)
    )
    for _ in range(300):
        if entered.is_set():
            break
        await asyncio.sleep(0.01)
    assert entered.is_set()
    task.cancel()
    go.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    for _ in range(200):
        if handle.stops:
            break
        await asyncio.sleep(0.01)
    assert handle.stops and ROUTINES._reserved == {} and ROUTINES._ops == {}  # noqa: SLF001
    assert [s["end_reason"] for s in rig.stops] == ["stopped"]  # the runner may have moved


async def test_a_run_stop_during_the_start_means_the_routine_never_attaches(
    engine: Any, rig: Rig
) -> None:
    import threading

    await conversation_of(rig.w)
    parked = await park(engine, rig, rig.args())
    entered, go = threading.Event(), threading.Event()
    handle = rig.local.handle

    def slow(ref: str, plan: Any, **kw: Any) -> Any:
        entered.set()
        go.wait(5)
        return handle

    rig.local.start_routine = slow  # type: ignore[method-assign]
    task = asyncio.ensure_future(
        _approve(engine, rig.registry(engine), parked, rig.w.project.id, rig.w.owner.id)
    )
    for _ in range(300):
        if entered.is_set():
            break
        await asyncio.sleep(0.01)
    assert entered.is_set()
    (reserved,) = ROUTINES._reserved.values()  # noqa: SLF001
    for op in ROUTINES.by_run(reserved.run_id, str(rig.w.project.id)):  # the Run's own Stop
        await ROUTINES.stop(op.id, "stopped")
    go.set()
    result = await task
    assert not result.ok and handle.stops
    assert ROUTINES._ops == {} and ROUTINES._reserved == {}  # noqa: SLF001
    assert [s["end_reason"] for s in rig.stops] == ["stopped"]


async def test_a_park_failure_closes_the_run_as_stopped(
    engine: Any, rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(self: Any, op: Any) -> Any:
        raise RuntimeError("db down")

    monkeypatch.setattr(hr._Callbacks, "park", broken)  # noqa: SLF001
    await conversation_of(rig.w)
    parked = await park(engine, rig, rig.args())
    await _approve(engine, rig.registry(engine), parked, rig.w.project.id, rig.w.owner.id)
    assert rig.local.handle.stops
    assert [s["end_reason"] for s in rig.stops] == ["stopped"]


async def test_a_cancel_after_the_start_is_registered_does_not_close_the_run(
    engine: Any, rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def cancelled(self: Any, *a: Any) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(RunHardwareRoutine, "_announce", cancelled)
    await conversation_of(rig.w)
    parked = await park(engine, rig, rig.args())
    with contextlib.suppress(asyncio.CancelledError):
        await _approve(engine, rig.registry(engine), parked, rig.w.project.id, rig.w.owner.id)
    assert rig.stops == [] and len(ROUTINES._ops) == 1  # noqa: SLF001


async def test_an_approval_with_no_deciding_confirmation_starts_nothing(
    engine: Any, rig: Rig
) -> None:
    await conversation_of(rig.w)
    parked = await park(engine, rig, rig.args())
    result = await _approve_row(
        engine, rig.registry(engine), parked, rig.w.project.id, rig.w.owner.id
    )
    assert not result.ok and rig.runs == [] and rig.local.started == []


def test_the_schema_bounds_waypoints_and_positions() -> None:
    wp = RunHardwareRoutine.params["properties"]["waypoints"]
    assert wp["maxItems"] == 16 and wp["items"]["properties"]["positions"]["maxItems"] == 8
