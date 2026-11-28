"""SOLUSDEV-330 P12-12: `hardware.run_routine` through a robot computer.

The routine tool reaches an adapter behind a robot computer the caller connected through the
routed facade (`bus_route.local_for`): its live ticks, its fit (R19, R5) at park and approval, and
its start (R4b, R6 and the relay's own words). The facade is a stand-in (`bus_route._routed`
patched) that records every call; the graph, the gates, the planner, the confirmation gate, the
registry and the events are real. A local routine on a calibration saved through a computer is
R22. Nothing opens a port or reaches a host; no model is called (0 model calls).
"""
# ruff: noqa: F401, F811 — the rigs' fixtures are imported into this namespace for pytest to find

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from hardware_host_rig import _hc_logged, hc_identity, hc_keys, hc_room
from livebench.hardware.bus_ops import BusRefused
from routine_rig import FakeRoutineHandle
from solus_api.agent.tools.hardware_bus_names import RUN_ROUTINE, SAVE_CALIBRATION
from solus_api.agent.tools.hardware_routine import RunHardwareRoutine
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.graph.live import LiveHub
from solus_api.hardware.config import (
    CalibrationMode,
    EntityHardwareConfig,
    FieldProvenance,
    PartCalibration,
    PartConfig,
    ProvenanceRecord,
)
from solus_api.hardware.routines import END_REASONS, MANIFEST_END_REASONS, ROUTINES
from solus_api.hardware.ssh_hosts import device_ref
from solus_api.hardware.store import put_entity_config, read_entity_config
from solus_api.livebench.findings.raised_fanout import RAISED
from solus_api.livebench.robot_link import bus_route
from solus_api.livebench.runs import service as runs_service
from solus_api.models import (
    ConfirmationStatus,
    ConversationTurn,
    GraphEntity,
    SolMode,
    ToolConfirmation,
    TurnRole,
    User,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine
from test_bus_route import (
    MATE_HOST,
    MATES,
    MINE,
    R16,
    _tbr_adapter,
    _tbr_mates_machine,
    _tbr_mates_robot,
    _tbr_mine,
    _tbr_robot,
    _TbrHosts,
    _TbrLocal,
    tbr_hosts,
    tbr_lap,
    tbr_switch_on,
)
from test_hardware_bus_gate import REF
from test_hardware_cards import _factory, _park, _ran
from test_hardware_run_routine import _approve, conversation_of
from test_ssh_hosts import World, _team_project

from livebench import local as lb_local

pytestmark = pytest.mark.usefixtures("switch_on")

LABEL = "robotlogin@rover-c.local"
MOVED = "10.9.8.70"
LEAKS = (*MINE, *MATES, LABEL, MOVED)
ZERO, PER = 2048.0, 4095 / 360
RANGE = (1024, 3072)
SEEDED = ProvenanceRecord(by=FieldProvenance.USER)
ROUTE_ROWS = ["Computer", "Path", "Delay", "Be there", "If the link drops"]
DELAY = {"typical_ms": 0.4, "slowest_ms": 2.1, "measured": 64, "fit_ms": 7}
SOURCE = "solus:calibration/op-thrr"
NOTHING = " Nothing moved."
R19 = "Solus is still measuring the link to the robot computer: try again in a few seconds." + (
    NOTHING
)
R5 = (
    "The robot computer answers too slowly to move 1 joint at 10 Hz (10 ms a bus exchange; at "
    "most 7 ms for this routine): move fewer joints or use a wired link." + NOTHING
)
R4B = (
    "The robot computer answers too slowly for a routine right now (slowest 140 ms of 8 tries; "
    "at most 100 ms)." + NOTHING
)
R6 = "Another program is talking on this bus on the robot computer: stop it there first." + NOTHING
R10 = "The routine ended: the link to the robot computer fell behind the 10 Hz moves."
R22 = (
    "servo1's calibration was saved through a robot computer: save it again with its adapter on "
    "this computer first." + NOTHING
)
TORQUE_ON = "The arm is holding its pose with torque on; turning torque off is a separate card."
CHANGED = "What this card showed has changed. Nothing moved."
NO_SUCH = "No such robot."
NO_SESSION = "Connect Arm on Live Bench first: the run needs its live readings to stop safely."
GUIDE = (
    "This turn only explains: Solus does not move hardware here. "
    "Describe the routine and its steps instead."
)


class _ThrrRun(FakeRoutineHandle):
    """A `RoutedRun` as the tool and the registry read it: `revoke` is recorded in order."""

    def __init__(self, order: list[str]) -> None:
        super().__init__(total_s=4.0)
        self.order = order
        self.outcome: Any = None
        self.key = ("brain", REF)

    def revoke(self) -> None:
        self.order.append("revoke")


class _ThrrRig:
    """The routed facade's stand-in, shared by every `RoutedLocal` the tool makes."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.order: list[str] = []
        self.ticks = {1: 2048, 2: 2048}
        self.delay = dict(DELAY)
        self.fit_error: Exception | None = None
        self.start_error: Exception | None = None
        self.run = _ThrrRun(self.order)

    def module(self) -> SimpleNamespace:
        return SimpleNamespace(RoutedLocal=self.facade, RELAY_DELAY_MAX_MS=100)

    def facade(self, local: Any, host: Any) -> _ThrrFacade:
        return _ThrrFacade(self, host)


class _ThrrFacade:
    def __init__(self, rig: _ThrrRig, host: Any) -> None:
        self.rig, self.host = rig, host

    def live_ticks(self, ref: str, *, project_id: Any, user_id: Any) -> dict[int, int] | None:
        self.rig.calls.append(("live_ticks", ref, user_id))
        return dict(self.rig.ticks)

    def fit(self, ref: str, joints: int, motors: int) -> dict[str, float]:
        self.rig.calls.append(("fit", ref, joints, motors))
        if self.rig.fit_error is not None:
            raise self.rig.fit_error
        return dict(self.rig.delay)

    def start_routine(self, ref: str, plan: Any, *, project_id: Any, user_id: Any) -> _ThrrRun:
        self.rig.calls.append(("start", ref, self.host.target.host, user_id))
        if self.rig.start_error is not None:
            raise self.rig.start_error
        return self.rig.run


class _ThrrLocal(_TbrLocal):
    """The laptop: the real planner and calibrated pairs; a routed bus never reaches its own
    `live_ticks` or `start_routine` (a local one does: `here` lists what is plugged in)."""

    def __init__(self, hosts: _TbrHosts, host_id: str | None = None) -> None:
        super().__init__(hosts, *([host_id] if host_id else []))
        self.started: list[str] = []

    def plan_routine(self, request: Any, joints: Any, from_sim: Any = None) -> dict[str, Any]:
        return lb_local.plan_routine(request, joints, from_sim)

    def tick_pairs(self, driver: str, brain: Any) -> dict[str, tuple[int, float, float]]:
        found = {}
        for row in brain.bus_map:
            part = brain.parts.get(str(row.part_entity_id))
            if part is not None and part.calibration and "range_min" in part.calibration.values:
                found[str(row.part_entity_id)] = (int(row.address), ZERO, PER)
        return found

    def live_ticks(self, ref: str, **who: Any) -> dict[int, int] | None:
        assert ref in self.refs, "a routed adapter is never read through this computer"
        return {1: 2048, 2: 2048}

    def start_routine(self, ref: str, plan: Any, **who: Any) -> FakeRoutineHandle:
        assert ref in self.refs, "a routed adapter is never started through this computer"
        self.started.append(ref)
        return FakeRoutineHandle(total_s=4.0)


class _ThrrBench:
    """The bench manager as the tool reads it: the caller's sessions, and `holders` filtering by
    the member who started each one (as `BenchSessionManager.holders` does)."""

    def __init__(self) -> None:
        self.sessions: list[Any] = []
        self.robot_id: uuid.UUID | None = None
        self.parts: list[uuid.UUID] = []

    def connect(self, robot: Any, owner: User, first: str, refs: tuple[str, ...]) -> uuid.UUID:
        sid = uuid.uuid4()
        self.robot_id = robot.id
        device = {"device_ref": first}
        self.sessions.append(
            SimpleNamespace(
                id=sid, status="active", mode="real", robot_entity_id=robot.id, device=device,
                owner=owner.id, refs=frozenset((first, *refs)),
            )
        )  # fmt: skip
        return sid

    def list(self, project: Any, **kw: Any) -> list[Any]:
        return list(self.sessions)

    def holders(self, project: Any, user: Any, refs: Any) -> Sequence[tuple[Any, frozenset[str]]]:
        asked = frozenset(refs)
        held = [(s.id, s.refs & asked) for s in self.sessions if s.owner == user]
        return [(sid, found) for sid, found in held if found]

    def owner_of(self, project: Any, session: Any) -> Any:
        return next(s.owner for s in self.sessions if s.id == session)

    def roots_of(self, project: Any, session: Any) -> dict[uuid.UUID, Any]:
        return dict.fromkeys(self.parts, self.robot_id)


class _ThrrScene:
    def __init__(self, w: World, robot: Any, parts: list[uuid.UUID], brain: Any) -> None:
        self.w, self.robot, self.parts, self.brain = w, robot, parts, brain
        self.runs: list[dict[str, Any]] = []
        self.stops: list[dict[str, Any]] = []
        self.captures = SimpleNamespace(active={})

    def args(self) -> dict[str, Any]:
        part = str(self.parts[0])
        return {"robot_id": str(self.robot.id), "routine": "jog", "joint": part, "by": 10}


@pytest.fixture(name="rig")
def thrr_rig(monkeypatch: pytest.MonkeyPatch) -> _ThrrRig:
    rig = _ThrrRig()
    monkeypatch.setattr(bus_route, "_routed", rig.module)
    off = RAISED.listen

    def listen(*a: Any) -> Any:
        stop = off(*a)

        def unsubscribe() -> None:
            rig.order.append("unsubscribe")
            stop()

        return unsubscribe

    monkeypatch.setattr(RAISED, "listen", listen)
    return rig


@pytest.fixture(name="laptop")
def thrr_laptop(hosts: _TbrHosts, lap: _TbrLocal) -> _ThrrLocal:
    return _ThrrLocal(hosts)  # `lap` cleared the switch and the authorized sources first


@pytest.fixture(name="bench")
def thrr_bench() -> _ThrrBench:
    return _ThrrBench()


@pytest.fixture(autouse=True)
def _thrr_clean() -> Iterator[None]:
    ROUTINES._ops.clear()  # noqa: SLF001
    ROUTINES._reserved.clear()  # noqa: SLF001
    yield
    ROUTINES._ops.clear()  # noqa: SLF001
    ROUTINES._reserved.clear()  # noqa: SLF001


@pytest.fixture(autouse=True)
def _thrr_no_leaks(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    """Every test of this file: no log line names a computer's label, login, host or address."""
    caplog.set_level(logging.DEBUG)
    yield
    names = ("solus", "livebench")
    text = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith(names))
    assert [leak for leak in LEAKS if leak in text] == []


# --- the scene -----------------------------------------------------------------------------------


async def _thrr_expert(w: World, user: User) -> None:
    found = await w.db.get(User, user.id)
    assert found is not None
    found.sol_mode = SolMode.EXPERT
    await w.db.commit()


async def _thrr_calibrate(
    w: World, robot: Any, source: str | None, version: int = 0
) -> list[uuid.UUID]:
    """Each motor's part of `robot` gets a calibrated span (saved from `source`) over `version`."""
    _, config = await read_entity_config(w.db, w.project.id, robot.id)
    assert config is not None
    parts = [uuid.UUID(str(row.part_entity_id)) for row in config.bus_map]
    for part_id in parts:
        values: dict[str, float | int] = {"range_min": RANGE[0], "range_max": RANGE[1]}
        calibration = PartCalibration(mode=CalibrationMode.DEGREES, values=values, source=source)
        document = EntityHardwareConfig(
            entity_id=part_id,
            component=PartConfig(calibration=calibration),
            provenance={"component": SEEDED},
        )
        part = await w.db.get(GraphEntity, part_id)
        assert part is not None
        await put_entity_config(
            w.db, w.project.id, part, document, expected_version=version, created_by=None
        )
    await w.db.commit()
    return parts


async def _thrr_routed(
    w: World, keys: dict[str, Any], hosts: _TbrHosts, bench: _ThrrBench
) -> _ThrrScene:
    """The owner's robot, its computer, the adapter behind it, and the owner's live session
    whose first device is the computer and whose refs hold the adapter."""
    robot, brain = await _tbr_mine(w, keys, hosts)
    parts = await _thrr_calibrate(w, robot, None)
    await _thrr_expert(w, w.owner)
    bench.parts = parts
    bench.connect(robot, w.owner, device_ref(keys["a"][1]), (REF,))
    return _ThrrScene(w, robot, parts, brain)


async def _thrr_local(w: World, laptop: _ThrrLocal, bench: _ThrrBench) -> _ThrrScene:
    """The owner's robot with the adapter plugged into this computer, calibrated from SOURCE."""
    robot = await _tbr_robot(w, w.owner)
    await _tbr_adapter(w, robot, None)
    parts = await _thrr_calibrate(w, robot, SOURCE)
    await _thrr_expert(w, w.owner)
    laptop.refs = [REF]
    bench.parts = parts
    bench.connect(robot, w.owner, REF, ())
    return _ThrrScene(w, robot, parts, None)


def _thrr_tool(
    engine: AsyncEngine, w: World, local: Any, bench: _ThrrBench, scene: _ThrrScene, user: Any
) -> RunHardwareRoutine:
    return RunHardwareRoutine(
        _factory(engine),
        w.project.id,
        user.id,
        local,
        LiveHub(),
        bench_sessions=bench,
        captures=scene.captures,
        artifacts=object(),
    )


def _thrr_runs(scene: _ThrrScene, rig: _ThrrRig, monkeypatch: pytest.MonkeyPatch) -> None:
    async def start_run(db: Any, **kw: Any) -> Any:
        scene.runs.append(kw)
        return SimpleNamespace(id=uuid.uuid4())

    async def stop_run(db: Any, **kw: Any) -> Any:
        rig.order.append("stop_run")
        scene.stops.append(kw)
        return SimpleNamespace(id=kw["run_id"])

    monkeypatch.setattr(runs_service, "start_run", start_run)
    monkeypatch.setattr(runs_service, "stop_run", stop_run)


async def _thrr_park(
    engine: AsyncEngine,
    scene: _ThrrScene,
    local: Any,
    bench: _ThrrBench,
    user: User | None = None,
    args: dict[str, Any] | None = None,
) -> tuple[ToolRegistry, Any]:
    w = scene.w
    who = user or w.owner
    await conversation_of(w, who)
    registry = ToolRegistry()
    registry.register(_thrr_tool(engine, w, local, bench, scene, who))
    team = str(w.project.team_id)
    parked = await _park(
        engine, registry, team, w.project.id, who.id, RUN_ROUTINE, args or scene.args()
    )
    return registry, parked


def _thrr_refused(parked: Any) -> tuple[str, ToolErrorCode]:
    error = parked.result.error
    assert parked.confirmation_id is None and error is not None
    return error.message, error.code


async def _thrr_approve(engine: AsyncEngine, scene: _ThrrScene, registry: Any, parked: Any) -> Any:
    assert parked.confirmation_id is not None, parked.result.error
    return await _approve(engine, registry, parked, scene.w.project.id, scene.w.owner.id)


async def _thrr_saved(w: World, save: str, part: uuid.UUID, index: int) -> None:
    """The approved `hardware.save_calibration` row a case's `save` names, as the gate stores one
    (parked at its version), and for a save whose run wrote, that run's note (`note_saved`)."""
    kind, version = save[0], int(save[1:].rstrip("+"))
    user = w.mate if kind == "M" else w.owner
    source = f"solus:calibration/op-other-{index}" if kind == "O" else SOURCE
    at = datetime.now(UTC) - timedelta(hours=2) + timedelta(seconds=index)
    route = {"label": LABEL, "adapter": REF} if kind in "RM" else None
    if save.endswith("+"):
        who = SimpleNamespace(project_id=w.project.id, user_id=user.id)
        await bus_route.note_saved(w.db, who, {str(part): version + 1}, route is not None)
    joint = {"part_id": str(part), "id": 1, "version": version}
    shown = {"source": source, "route": route, "joints": [joint]}
    w.db.add(
        ToolConfirmation(
            project_id=w.project.id,
            team_id=w.project.team_id,
            user_id=user.id,
            tool=SAVE_CALIBRATION,
            args={"robot_id": str(uuid.uuid4()), "operation_id": "op", "shown": shown},
            summary="Save calibration",
            status=ConfirmationStatus.APPROVED,
            expires_at=at + timedelta(hours=1),
            decided_at=at,
        )
    )
    await w.db.commit()


# --- park ----------------------------------------------------------------------------------------


async def test_a_routed_routine_parks_with_the_five_routine_rows_and_the_measured_delay(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrrLocal,
    rig: _ThrrRig,
    bench: _ThrrBench,
) -> None:
    scene = await _thrr_routed(hc_room, hc_keys, hosts, bench)
    _, parked = await _thrr_park(engine, scene, laptop, bench)
    assert parked.confirmation_id is not None, parked.result.error
    shown = parked.args["shown"]
    route = shown["route"]
    assert (route["brain_id"], route["host"], route["label"]) == (str(scene.brain), MINE[1], LABEL)
    assert shown["device_ref"] == REF
    assert shown["delay"] == {"typical_ms": 0.4, "slowest_ms": 2.1, "measured": 64}
    rows = parked.preview
    assert [r["label"] for r in rows[-5:]] == ROUTE_ROWS
    assert rows[-3]["after"] == "typical 0.4 ms, slowest 2.1 ms a bus exchange (64 measured)"
    assert rows[-1]["after"] == (
        f"The arm holds its last goal with torque on. If {LABEL} stops answering, Solus cannot "
        "turn torque off: cut the servo power."
    )
    assert rig.calls == [("live_ticks", REF, hc_room.owner.id), ("fit", REF, 1, 2)]


@pytest.mark.parametrize("words", [R19, R5], ids=["r19", "r5"])
async def test_a_fit_that_fails_at_park_parks_nothing_in_its_words(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrrLocal,
    rig: _ThrrRig,
    bench: _ThrrBench,
    words: str,
) -> None:
    scene = await _thrr_routed(hc_room, hc_keys, hosts, bench)
    rig.fit_error = BusRefused("precondition", words)
    _, parked = await _thrr_park(engine, scene, laptop, bench)
    assert _thrr_refused(parked) == (words, ToolErrorCode.UNAVAILABLE)
    assert not any(call[0] == "start" for call in rig.calls)


async def test_guide_mode_refuses_a_routed_routine_and_reaches_no_facade(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrrLocal,
    rig: _ThrrRig,
    bench: _ThrrBench,
) -> None:
    scene = await _thrr_routed(hc_room, hc_keys, hosts, bench)
    owner = await hc_room.db.get(User, hc_room.owner.id)
    assert owner is not None
    owner.sol_mode = SolMode.GUIDE
    await hc_room.db.commit()
    _, parked = await _thrr_park(engine, scene, laptop, bench)
    assert _thrr_refused(parked) == (GUIDE, ToolErrorCode.INVALID_ARGS)
    assert rig.calls == []


# --- approval and the start ----------------------------------------------------------------------


async def test_approval_with_only_the_delay_changed_starts_through_the_facade(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrrLocal,
    rig: _ThrrRig,
    bench: _ThrrBench,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scene = await _thrr_routed(hc_room, hc_keys, hosts, bench)
    _thrr_runs(scene, rig, monkeypatch)
    registry, parked = await _thrr_park(engine, scene, laptop, bench)
    rig.delay = {"typical_ms": 0.9, "slowest_ms": 3.5, "measured": 64, "fit_ms": 9}
    done = _ran(await _thrr_approve(engine, scene, registry, parked))
    assert done["routine_id"] and laptop.started == []
    assert ("start", REF, MINE[1], hc_room.owner.id) in rig.calls
    assert [c[0] for c in rig.calls].count("fit") == 2  # at park and again at approval
    assert await _hc_logged(hc_room.db, "hardware.routine_started") == [
        {"kind": "jog", "joints": 1, "duration_s": parked.args["shown"]["plan"]["duration_s"],
         "from_sim": False, "routed": True}
    ]  # fmt: skip


async def test_approval_toward_a_relocated_computer_reads_changed_and_moves_nothing(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrrLocal,
    rig: _ThrrRig,
    bench: _ThrrBench,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scene = await _thrr_routed(hc_room, hc_keys, hosts, bench)
    _thrr_runs(scene, rig, monkeypatch)
    registry, parked = await _thrr_park(engine, scene, laptop, bench)
    node = await hc_room.db.get(GraphEntity, scene.brain)
    assert node is not None
    node.attrs = {**node.attrs, "ssh": {**node.attrs["ssh"], "address": MOVED}}
    await hc_room.db.commit()
    result = await _thrr_approve(engine, scene, registry, parked)
    assert not result.ok and result.error.message == CHANGED
    assert not any(call[0] == "start" for call in rig.calls) and scene.runs == []


async def test_a_card_parked_before_the_route_was_stamped_reads_changed(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrrLocal,
    rig: _ThrrRig,
    bench: _ThrrBench,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scene = await _thrr_local(hc_room, laptop, bench)
    _thrr_runs(scene, rig, monkeypatch)
    registry, parked = await _thrr_park(engine, scene, laptop, bench)
    row = await hc_room.db.get(ToolConfirmation, parked.confirmation_id)
    assert row is not None
    shown = {k: v for k, v in row.args["shown"].items() if k != "route"}
    row.args = {**row.args, "shown": shown}
    await hc_room.db.commit()  # the approval replays the stored row, never the parked call
    result = await _thrr_approve(engine, scene, registry, parked)
    assert not result.ok and result.error.message == CHANGED and laptop.started == []


@pytest.mark.parametrize("words", [R4B, R6], ids=["r4b", "r6"])
async def test_a_refusal_at_the_routed_start_reaches_the_person_in_its_words(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrrLocal,
    rig: _ThrrRig,
    bench: _ThrrBench,
    monkeypatch: pytest.MonkeyPatch,
    words: str,
) -> None:
    scene = await _thrr_routed(hc_room, hc_keys, hosts, bench)
    _thrr_runs(scene, rig, monkeypatch)
    registry, parked = await _thrr_park(engine, scene, laptop, bench)
    rig.start_error = BusRefused("precondition", words)
    result = await _thrr_approve(engine, scene, registry, parked)
    assert not result.ok and result.error.message == words
    assert [stop["end_reason"] for stop in scene.stops] == ["not_started"]
    assert ROUTINES._ops == {} and ROUTINES._reserved == {}  # noqa: SLF001


async def test_a_fit_that_fails_at_approval_starts_nothing(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrrLocal,
    rig: _ThrrRig,
    bench: _ThrrBench,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scene = await _thrr_routed(hc_room, hc_keys, hosts, bench)
    _thrr_runs(scene, rig, monkeypatch)
    registry, parked = await _thrr_park(engine, scene, laptop, bench)
    rig.fit_error = BusRefused("precondition", R5)
    result = await _thrr_approve(engine, scene, registry, parked)
    assert not result.ok and result.error.message == R5
    assert not any(call[0] == "start" for call in rig.calls) and scene.runs == []


# --- the end -------------------------------------------------------------------------------------


async def test_a_slow_link_end_revokes_first_and_says_the_link_fell_behind(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrrLocal,
    rig: _ThrrRig,
    bench: _ThrrBench,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scene = await _thrr_routed(hc_room, hc_keys, hosts, bench)
    _thrr_runs(scene, rig, monkeypatch)
    registry, parked = await _thrr_park(engine, scene, laptop, bench)
    done = _ran(await _thrr_approve(engine, scene, registry, parked))
    rig.run.outcome = SimpleNamespace(torque_verified=True, hold_note=None)
    rig.order.clear()
    await ROUTINES.stop(done["routine_id"], "slow_link")
    assert rig.order == ["revoke", "unsubscribe", "stop_run"]
    assert scene.stops[-1]["end_reason"] == "slow_link"
    turns = await hc_room.db.scalars(
        select(ConversationTurn.content).where(ConversationTurn.role == TurnRole.TOOL)
    )
    assert f"{R10} {TORQUE_ON}" in list(turns)


def test_slow_link_is_an_end_reason_and_a_manifest_end_reason() -> None:
    assert "slow_link" in END_REASONS and "slow_link" in MANIFEST_END_REASONS


# --- a local routine ---------------------------------------------------------------------------


async def test_a_local_routine_says_it_was_not_routed_and_reaches_no_facade(
    engine: AsyncEngine,
    hc_room: World,
    laptop: _ThrrLocal,
    rig: _ThrrRig,
    bench: _ThrrBench,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scene = await _thrr_local(hc_room, laptop, bench)
    _thrr_runs(scene, rig, monkeypatch)
    registry, parked = await _thrr_park(engine, scene, laptop, bench)
    assert parked.args["shown"]["route"] is None and "delay" not in parked.args["shown"]
    assert [r["label"] for r in parked.preview if r["label"] in ROUTE_ROWS] == []
    _ran(await _thrr_approve(engine, scene, registry, parked))
    assert laptop.started == [REF] and rig.calls == []
    (event,) = await _hc_logged(hc_room.db, "hardware.routine_started")
    assert event["routed"] is False


@pytest.mark.parametrize(
    ("saves", "now", "refused"),  # approved saves oldest first: R routed, L local (the caller's),
    [  # M a teammate's routed, O the caller's of another source; the digit: the version parked
        (("R0+",), 1, True),  # at; + its run wrote (its note). The routed save wrote it
        (("R0+", *["O0"] * 250), 1, True),  # holds past 250 later saves of other sources
        (("R0+", "L1"), 1, True),  # K10: a newer local save that wrote nothing clears nothing
        (("R0+", "L1+"), 2, False),  # saved again here
        (("L0+", "R1"), 1, False),  # K10: a newer routed save that wrote nothing refuses nothing
        (("L0+", "R1"), 3, True),  # other writes moved it past every save: fail closed
        (("M0+",), 1, False),  # a teammate's save neither refuses nor reveals
        (("R0+", "L1"), 2, True),  # review 3: a local save that wrote nothing, then an edit
        (("R0", "L0+"), 1, False),  # review 3: parked at one version, only the local one wrote
    ],
    ids=["routed", "past-250", "failed-local", "saved-here", "failed-routed", "moved", "mate"]
    + ["failed-local-then-edit", "same-version"],
)
async def test_r22_the_save_that_wrote_the_current_calibration_decides(
    engine: AsyncEngine,
    hc_room: World,
    laptop: _ThrrLocal,
    rig: _ThrrRig,
    bench: _ThrrBench,
    saves: tuple[str, ...],
    now: int,
    refused: bool,
) -> None:
    scene = await _thrr_local(hc_room, laptop, bench)
    for version in range(1, now):  # the part's config is at `now`
        await _thrr_calibrate(hc_room, scene.robot, SOURCE, version)
    for index, save in enumerate(saves):
        await _thrr_saved(hc_room, save, scene.parts[0], index)
    _, parked = await _thrr_park(engine, scene, laptop, bench)
    if refused:
        assert _thrr_refused(parked) == (R22, ToolErrorCode.UNAVAILABLE)
    else:
        assert parked.confirmation_id is not None, parked.result.error


# --- who: the session (D1), a teammate, another team, a hidden robot ----------------------------


@pytest.mark.parametrize("elsewhere", [False, True], ids=["a-mates-session", "mine-elsewhere"])
async def test_a_session_not_the_callers_on_this_robot_holding_the_adapter_never_arms_it(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrrLocal,
    rig: _ThrrRig,
    bench: _ThrrBench,
    elsewhere: bool,
) -> None:
    """D1: a holder is the caller's own session (else a teammate's) on THIS robot (else the
    caller's session on another robot that holds the same adapter ref)."""
    scene = await _thrr_routed(hc_room, hc_keys, hosts, bench)
    bench.sessions = []
    who = hc_room.owner if elsewhere else hc_room.mate
    bench.connect(scene.robot, who, device_ref(hc_keys["a"][1]), (REF,))
    if elsewhere:
        bench.sessions[0].robot_entity_id = uuid.uuid4()  # the caller's, on another robot
    _, parked = await _thrr_park(engine, scene, laptop, bench)
    assert _thrr_refused(parked) == (NO_SESSION, ToolErrorCode.UNAVAILABLE)
    assert not any(call[0] in ("fit", "start") for call in rig.calls)


async def test_a_teammate_asking_for_the_callers_routed_robot_is_r16(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrrLocal,
    rig: _ThrrRig,
    bench: _ThrrBench,
) -> None:
    scene = await _thrr_routed(hc_room, hc_keys, hosts, bench)
    await _tbr_mates_machine(hc_room)
    await _thrr_expert(hc_room, hc_room.mate)
    mates = _ThrrLocal(hosts, MATE_HOST)
    _, parked = await _thrr_park(engine, scene, mates, bench, hc_room.mate)
    assert _thrr_refused(parked) == (R16, ToolErrorCode.UNAUTHORIZED)
    assert rig.calls == []


async def test_another_team_is_refused_as_no_such_robot(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrrLocal,
    rig: _ThrrRig,
    bench: _ThrrBench,
) -> None:
    scene = await _thrr_routed(hc_room, hc_keys, hosts, bench)
    tag = uuid.uuid4().hex[:8]
    stranger = User(supabase_user_id=f"sub-x-{tag}", email=f"x-{tag}@example.com")
    hc_room.db.add(stranger)
    await hc_room.db.flush()
    project = await _team_project(hc_room.db, f"other-{tag}", stranger)
    await hc_room.db.commit()
    other = World(hc_room.db, project, stranger, stranger)
    await _thrr_expert(other, stranger)
    elsewhere = _ThrrScene(other, scene.robot, scene.parts, None)
    _, parked = await _thrr_park(engine, elsewhere, laptop, bench, stranger)
    assert _thrr_refused(parked) == (NO_SUCH, ToolErrorCode.NOT_FOUND)
    assert rig.calls == []


async def test_a_robot_hidden_from_the_caller_answers_as_one_that_does_not_exist(
    engine: AsyncEngine,
    hc_room: World,
    hc_keys: dict[str, Any],
    hosts: _TbrHosts,
    laptop: _ThrrLocal,
    rig: _ThrrRig,
    bench: _ThrrBench,
) -> None:
    hidden = await _tbr_mates_robot(hc_room, hc_keys, hosts, in_graph=False)
    await _thrr_expert(hc_room, hc_room.owner)
    scene = _ThrrScene(hc_room, hidden, [uuid.uuid4()], None)
    _, parked = await _thrr_park(engine, scene, laptop, bench)
    unknown = _ThrrScene(hc_room, SimpleNamespace(id=uuid.uuid4()), [uuid.uuid4()], None)
    _, missing = await _thrr_park(engine, unknown, laptop, bench)
    assert _thrr_refused(parked) == _thrr_refused(missing) == (NO_SUCH, ToolErrorCode.NOT_FOUND)
    assert rig.calls == []
