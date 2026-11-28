"""SOLUSDEV-330 P1-08: the one session service the REST route and SOL's tools start, list, read
and stop bench sessions through (docs/api/bench-sessions.md §1 to §7).

Stage A: every provider opens through `open_bench_session` as the route opened it, and each
failure maps as the route mapped it. Stage B: the subject of each provider, the attach rule, the
restart check (which fails closed) and who sees a session.

Every graph read is the caller's: `bind_scope` stands for the member a route or a tool bound.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fixtures.fake_arm import DEVICE_REF, DRIVER_ID, ROBOT_NAME, FakeArm, seed_fake_arm
from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.edges import write_edge
from solus_api.graph.read_scope import GraphReadScope, bind_scope, visibility_attrs
from solus_api.graph.resolver import DictEntityResolver
from solus_api.graph.telemetry import TelemetryPlumbing
from solus_api.hardware.config import (
    BrainIdentity,
    EntityHardwareConfig,
    FieldProvenance,
    PartConfig,
    PortableTransportBinding,
    ProtocolBinding,
    ProvenanceRecord,
    TelemetryChannel,
    TransportKind,
)
from solus_api.hardware.host_topology import LocalHostProvider
from solus_api.hardware.store import put_entity_config
from solus_api.livebench.bench_router import BenchSessionIn
from solus_api.livebench.bench_session_service import (
    RestartPlan,
    close_bench_session,
    open_bench_session,
    planned_restart,
    visible_session,
    visible_sessions,
)
from solus_api.livebench.bench_subject_types import (
    BenchActor,
    BenchDeps,
    BenchSubject,
    SessionRecording,
    StartedVia,
    SubjectRecording,
)
from solus_api.livebench.runs.capture import RunCaptureManager
from solus_api.livebench.sessions import (
    AmbiguousDeviceError,
    BenchSessionOut,
    DeviceBusyError,
    DeviceNotFoundError,
    SessionManager,
)
from solus_api.models import DataEvent, Domain, GraphEntity, Project, Team, User
from solus_contracts.relations import EdgeOrigin, RelationType
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_router import FakeLocal, TapConn, _fake_device
from test_hardware_identity_list import _two_brains

TWIN_NAME = "Twin arm"
LONE_SERIAL = "LONE-0001"
LONE_REF = f"usb:{LONE_SERIAL}"
SERIAL = "5B42135040"
SERIAL_REF = f"usb:{SERIAL}"
SERIAL_PATH = "/dev/ttyACM0"
LEFT_REF, RIGHT_REF = "usb:AAA", "usb:BBB"
RESTART_REQUIRED = "Opening this restarts a running board. Confirm, then send allow_restart."
_SVC_USER_SET = ProvenanceRecord(by=FieldProvenance.USER)


class _SvcLocal(FakeLocal):
    """`FakeLocal` with the robot and replay openers, a gate an open can wait behind, and a
    restart question that remembers what it was asked and can fail."""

    def __init__(self) -> None:
        super().__init__()
        self.robot_error: Exception | None = None
        self.gate: asyncio.Event | None = None
        #: refs whose restart question raises
        self.broken: set[str] = set()
        #: each ref the restart question was asked about
        self.asked: list[str] = []
        self.devices: list[dict[str, Any]] = [
            {"device_ref": SERIAL_REF, "last_seen_path": SERIAL_PATH}
        ]

    def listen_restarts(self, device_ref: str) -> bool:
        self.asked.append(device_ref)
        if device_ref in self.broken:
            raise OSError("the device node could not be read")
        return device_ref in self.restarts

    def detect_devices(self) -> list[dict[str, Any]]:
        return list(self.devices)

    async def open_mujoco(self, **kwargs: Any) -> TapConn:
        if self.gate is not None:
            await self.gate.wait()
        return await super().open_mujoco(**kwargs)

    async def open_robot(
        self, config: dict[str, Any], *, project_id: uuid.UUID, user_id: uuid.UUID | None = None
    ) -> TapConn:
        if self.robot_error is not None:
            raise self.robot_error
        return await self._open("robot", config=config, project_id=project_id, user_id=user_id)

    async def open_replay(self, config: dict[str, Any], *, project_id: uuid.UUID) -> TapConn:
        return await self._open("replay", config=config, project_id=project_id)


class _SvcManager(SessionManager):
    """A real session manager that also remembers what each start was handed."""

    def __init__(self, **options: Any) -> None:
        super().__init__(
            TelemetryPlumbing(InMemoryTelemetryBuffer(), DictEntityResolver({})), **options
        )
        self.started: list[dict[str, Any]] = []

    async def start(self, project_id: uuid.UUID, **kwargs: Any) -> BenchSessionOut:
        self.started.append(kwargs)
        return await super().start(project_id, **kwargs)


class _SvcDb:
    """Stands in for the request's database session where a start reads no graph: it only
    collects the rows added to it (the data events)."""

    def __init__(self) -> None:
        self.added: list[Any] = []

    def add(self, row: Any) -> None:
        self.added.append(row)

    async def commit(self) -> None:
        """A close that waits for another close of the same session first commits its read-only
        transaction (`routine_stop.close_claim`): there is nothing to write here."""


@dataclass
class _SvcBench:
    """One API process's bench: its local runner, its sessions and the service's deps."""

    local: _SvcLocal = field(default_factory=_SvcLocal)
    manager: _SvcManager = field(default_factory=_SvcManager)
    settings: SimpleNamespace = field(
        default_factory=lambda: SimpleNamespace(bench_data_root=None, bench_replay_root=None)
    )
    rows: _SvcDb = field(default_factory=_SvcDb)

    @property
    def deps(self) -> BenchDeps:
        return BenchDeps(
            local=self.local,
            settings=self.settings,
            manager=self.manager,
            captures=None,
            artifacts=None,
            hub=None,
        )

    @property
    def no_graph(self) -> AsyncSession:
        """The session to hand a start that reads no graph (a simulator, a raw device)."""
        return cast(AsyncSession, self.rows)


@pytest.fixture
async def bench() -> AsyncIterator[_SvcBench]:
    made = _SvcBench()
    try:
        yield made
    finally:
        if made.local.gate is not None:
            made.local.gate.set()
        await made.manager.aclose_all()


def _svc_user(*, consent: bool = False) -> User:
    return User(
        id=uuid.uuid4(),
        supabase_user_id=f"sub-{uuid.uuid4().hex[:12]}",
        email="member@example.com",
        data_collection_consent=consent,
    )


def _svc_actor(
    project_id: uuid.UUID | None = None, user: User | None = None, via: StartedVia = "bench"
) -> BenchActor:
    return BenchActor(
        project_id=project_id or uuid.uuid4(),
        team_id=uuid.uuid4(),
        user=user or _svc_user(),
        via=via,
    )


def _svc_body(mode: str, **config: Any) -> BenchSessionIn:
    return BenchSessionIn.model_validate({"mode": mode, "config": config})


def _svc_same(record: BenchSessionOut, kept: BenchSessionOut) -> bool:
    """Whether a record the service answered is the manager's own, but for what is set per
    viewer (`mine`, `recording`)."""
    per_viewer = {"mine", "recording"}
    return record.model_dump(exclude=per_viewer) == kept.model_dump(exclude=per_viewer)


async def _svc_project(db: AsyncSession) -> uuid.UUID:
    team = Team(name="session service")
    db.add(team)
    await db.flush()
    project = Project(team_id=team.id, name="session service")
    db.add(project)
    await db.flush()
    return project.id


async def _svc_arm(db: AsyncSession) -> tuple[uuid.UUID, FakeArm]:
    project = await _svc_project(db)
    return project, await seed_fake_arm(db, project, user_id=None)


async def _svc_part(db: AsyncSession, project: uuid.UUID, name: str = "lone board") -> GraphEntity:
    part = GraphEntity(
        project_id=project, kind=kinds.PART, domain=Domain.ELECTRICAL, origin="manual", name=name
    )
    db.add(part)
    await db.flush()
    return part


async def _svc_lone_part(db: AsyncSession, project: uuid.UUID) -> uuid.UUID:
    """A part on no robot, bound on its own: its own brain, its own channel."""
    part = await _svc_part(db, project)
    await put_entity_config(
        db,
        project,
        part,
        EntityHardwareConfig(
            entity_id=part.id,
            identity=[
                BrainIdentity(
                    binding=PortableTransportBinding(
                        kind=TransportKind.USB_SERIAL, binding=LONE_SERIAL
                    ),
                    protocol=ProtocolBinding(driver_id=DRIVER_ID),
                )
            ],
            component=PartConfig(telemetry=[TelemetryChannel(name="temperature", unit="degC")]),
            provenance={"identity": _SVC_USER_SET, "component": _SVC_USER_SET},
        ),
        expected_version=0,
        created_by=None,
    )
    return part.id


@dataclass(frozen=True)
class _SvcTwin:
    """A robot of two brains: `left` and `mid` ride on `usb:AAA`, `right` on `usb:BBB`."""

    robot: uuid.UUID
    left: uuid.UUID
    mid: uuid.UUID
    right: uuid.UUID


async def _svc_twin(db: AsyncSession, project: uuid.UUID) -> _SvcTwin:
    robot = GraphEntity(
        project_id=project,
        kind=kinds.PHYSICAL_ROBOT,
        domain=Domain.PROJECT,
        origin="manual",
        name=TWIN_NAME,
    )
    db.add(robot)
    await db.flush()
    left, mid, right = [await _svc_part(db, project, name) for name in ("left", "mid", "right")]
    document = _two_brains(robot.id, left.id, right.id)
    document["bus_map"].append(
        {
            "protocol": "left-driver",
            "address": "2",
            "part_entity_id": str(mid.id),
            "brain": LEFT_REF,
        }
    )
    await put_entity_config(
        db,
        project,
        robot,
        EntityHardwareConfig.model_validate(document),
        expected_version=0,
        created_by=None,
    )
    for part in (left, mid, right):
        await write_edge(
            db,
            project_id=project,
            src_id=robot.id,
            dst_id=part.id,
            relation_type=RelationType.CONTAINS.value,
            origin=EdgeOrigin.MANUAL.value,
            confidence=1.0,
            evidence=[],
            created_by=None,
        )
    return _SvcTwin(robot=robot.id, left=left.id, mid=mid.id, right=right.id)


async def _svc_hide(db: AsyncSession, onboarder: uuid.UUID, *ids: uuid.UUID) -> None:
    """Keep hardware out of the graph: its onboarder's alone (docs/api/hardware.md §1a)."""
    for entity_id in ids:
        row = await db.get(GraphEntity, entity_id)
        assert row is not None
        row.attrs = {**row.attrs, **visibility_attrs(in_graph=False, onboarded_by=onboarder)}
    await db.flush()


def _svc_picked(*parts: uuid.UUID) -> BenchSessionIn:
    return _svc_body("real", provider="parts", part_ids=[str(part) for part in parts])


def _svc_restart_refusals(*errors: APIError) -> set[tuple[int, str, str]]:
    return {(error.status_code, error.code, error.message) for error in errors}


async def _svc_refused(call: Any) -> APIError:
    with pytest.raises(APIError) as caught:
        await call
    return caught.value


# ═══════════════════════════════════════════════════════════════════════════════════════
# Stage A: the route's start, list, read and stop, behind one service
# ═══════════════════════════════════════════════════════════════════════════════════════


async def test_the_simulators_and_a_raw_device_open_as_the_route_opened_them(
    bench: _SvcBench, tmp_path: Path
) -> None:
    actor = _svc_actor(via="sol")
    bench.manager = _SvcManager(max_active_per_project=5)  # one project, five providers
    bench.settings.bench_data_root = str(tmp_path)
    (tmp_path / "run.mcap").write_bytes(b"\x89MCAP0\r\n")
    bodies = [
        _svc_body("sim", provider="mujoco", scene_name="arm", sample_hz=25.0),
        _svc_body("sim", provider="gazebo", family="classic", world="default", model="arm"),
        _svc_body("sim", provider="gazebo", topics=["/model/pose", "/stats"]),
        _svc_body("sim", provider="mcap-replay", mcap_path="run.mcap", topics=["/joint"]),
        _svc_body("real", provider="serial", serial_number="5B42135040", driver_id="json-lines"),
    ]

    started = [await open_bench_session(bench.deps, bench.no_graph, actor, body) for body in bodies]

    records = [one.record for one in started]
    assert [(r.mode, r.provider, r.status, r.label) for r in records] == [
        ("sim", "mujoco", "active", "MuJoCo arm"),
        ("sim", "gazebo", "active", "Gazebo default/arm"),
        ("sim", "gazebo", "active", "Gazebo (2 topic(s))"),
        ("sim", "mcap-replay", "active", "MCAP replay run.mcap"),
        ("real", "serial", "active", "Serial 5B42135040"),
    ]
    assert [r.device for r in records[:4]] == [None, None, None, None]
    assert records[4].device is not None
    assert {
        key: records[4].device[key] for key in ("serial_number", "device_path", "baud", "driver_id")
    } == {
        "serial_number": "5B42135040",
        "device_path": None,
        "baud": 115200,
        "driver_id": "json-lines",
    }
    assert all(r.robot_entity_id is None for r in records)
    assert all(_svc_same(r, bench.manager.get(actor.project_id, r.id)) for r in records)
    assert [opened["kind"] for opened in bench.local.opened] == [
        "mujoco",
        "gazebo",
        "gazebo",
        "mcap-replay",
        "serial",
    ]
    assert all(opened["project_id"] == actor.project_id for opened in bench.local.opened)
    mujoco, gazebo, _, mcap, serial = bench.local.opened
    assert (mujoco["scene_name"], mujoco["sample_hz"], mujoco["xml"]) == ("arm", 25.0, None)
    assert (gazebo["family"], gazebo["world"], gazebo["model"]) == ("classic", "default", "arm")
    assert (mcap["path"], mcap["topics"]) == ((tmp_path / "run.mcap").resolve(), ["/joint"])
    assert (serial["serial_number"], serial["user_id"]) == ("5B42135040", actor.user.id)
    assert [kwargs["owner_user_id"] for kwargs in bench.manager.started] == [actor.user.id] * 5
    assert [kwargs["window_seconds"] for kwargs in bench.manager.started] == [1.0] * 5
    # Stage B: each says what it is of (§3), is judged, and holds no board of the graph.
    assert [r.subject for r in records] == [
        BenchSubject(kind="scene", name="MuJoCo arm"),
        BenchSubject(kind="scene", name="Gazebo default/arm"),
        BenchSubject(kind="scene", name="Gazebo (2 topic(s))"),
        BenchSubject(
            kind="recording", name="run.mcap", recording=SubjectRecording(name="run.mcap")
        ),
        BenchSubject(kind="device", name="Serial 5B42135040"),
    ]
    assert str(tmp_path) not in records[3].model_dump_json()  # a file name, never its place
    assert [kwargs["subject"] for kwargs in bench.manager.started] == [r.subject for r in records]
    assert [
        (kwargs["evaluate"], kwargs["started_via"], kwargs["device_refs"], kwargs["only_parts"])
        for kwargs in bench.manager.started
    ] == [(True, "sol", frozenset(), None)] * 5
    assert all(r.started_via == "sol" and r.mine for r in records)
    assert all((one.attached, one.restarted, one.widened) == (False, (), ()) for one in started)
    assert bench.local.asked == [SERIAL_REF]  # only the raw device opens a board; it stays up
    assert "restarted" not in records[4].device


@pytest.mark.parametrize(
    ("error", "status", "code", "details"),
    [
        (
            AmbiguousDeviceError([_fake_device(), _fake_device("/dev/ttyACM1")]),
            409,
            "device_ambiguous",
            ["/dev/ttyACM0", "/dev/ttyACM1"],
        ),
        (DeviceNotFoundError("no device with serial 'NOPE'"), 404, "device_not_found", []),
        (
            DeviceBusyError("usb:5B42135040", "upload"),
            409,
            "device_busy",
            # `program` since the merge of SOLUSDEV-326: null when the holder is the caller's own
            [{"device_ref": "usb:5B42135040", "holder": "upload", "program": None}],
        ),
        (ValueError("baud is out of range"), 422, "validation_error", []),
        (RuntimeError("the port vanished"), 503, "source_unavailable", []),
    ],
)
async def test_a_start_that_fails_maps_as_the_route_mapped_it(
    bench: _SvcBench, error: Exception, status: int, code: str, details: list[Any]
) -> None:
    actor = _svc_actor()
    bench.local.serial_error = error

    refused = await _svc_refused(
        open_bench_session(
            bench.deps,
            bench.no_graph,
            actor,
            _svc_body("real", provider="serial", serial_number="5B42135040"),
        )
    )

    assert (refused.status_code, refused.code) == (status, code)
    if code == "device_ambiguous":
        assert [row["device_path"] for row in refused.details] == details
        assert refused.message == "More than one device matches — pick one explicitly"
    else:
        assert refused.details == details
    if code == "source_unavailable":
        assert refused.message == "serial could not be started"  # never the cause
    assert bench.manager.list(actor.project_id) == []  # a failed start holds no slot
    assert bench.rows.added == []


async def test_a_full_project_and_an_api_with_no_runner_refuse_the_start(
    bench: _SvcBench,
) -> None:
    actor = _svc_actor(user=_svc_user(consent=True))
    body = _svc_body("sim", provider="mujoco")
    capped = _SvcBench(manager=_SvcManager(max_active_per_project=1))
    hosted = BenchDeps(
        local=None,
        settings=bench.settings,
        manager=bench.manager,
        captures=None,
        artifacts=None,
        hub=None,
    )
    try:
        await open_bench_session(capped.deps, capped.no_graph, actor, body)
        full = await _svc_refused(open_bench_session(capped.deps, capped.no_graph, actor, body))
    finally:
        await capped.manager.aclose_all()
    absent = await _svc_refused(open_bench_session(hosted, bench.no_graph, actor, body))

    assert (full.status_code, full.code) == (409, "too_many_sessions")
    assert len(capped.rows.added) == 1  # only the start that opened was an event
    assert (absent.status_code, absent.code) == (503, "source_unavailable")
    assert absent.message == "livebench is not installed on this server"
    assert bench.rows.added == []


async def test_an_mcap_start_needs_a_data_root_and_a_file_inside_it(
    bench: _SvcBench, tmp_path: Path
) -> None:
    actor = _svc_actor()
    body = _svc_body("sim", provider="mcap-replay", mcap_path="../../etc/passwd")

    unset = await _svc_refused(open_bench_session(bench.deps, bench.no_graph, actor, body))
    bench.settings.bench_data_root = str(tmp_path)
    escape = await _svc_refused(open_bench_session(bench.deps, bench.no_graph, actor, body))

    assert (unset.status_code, unset.code) == (503, "source_unavailable")
    assert (escape.status_code, escape.code) == (422, "validation_error")
    assert bench.local.opened == []


async def test_a_start_and_a_stop_each_emit_their_event_once(bench: _SvcBench) -> None:
    actor = _svc_actor(user=_svc_user(consent=True))

    started = await open_bench_session(
        bench.deps, bench.no_graph, actor, _svc_body("sim", provider="mujoco")
    )
    after_start = [row.event_type for row in bench.rows.added]
    stopped = await close_bench_session(bench.deps, bench.no_graph, actor, started.record.id)

    assert after_start == ["bench.session_started"]
    assert stopped.status == "ended" and stopped.id == started.record.id
    assert bench.local.conns[0].closed
    payload = {"provider": "mujoco", "mode": "sim", "session_id": str(started.record.id)}
    assert [
        (row.event_type, row.payload, row.user_id, row.team_id, row.project_id)
        for row in bench.rows.added
    ] == [
        ("bench.session_started", payload, actor.user.id, actor.team_id, actor.project_id),
        ("bench.session_stopped", payload, actor.user.id, actor.team_id, actor.project_id),
    ]


async def test_closing_a_session_that_is_still_starting_is_session_starting(
    bench: _SvcBench,
) -> None:
    actor = _svc_actor()
    bench.local.gate = asyncio.Event()
    opening = asyncio.create_task(
        open_bench_session(bench.deps, bench.no_graph, actor, _svc_body("sim", provider="mujoco"))
    )
    while not bench.manager.list(actor.project_id):
        await asyncio.sleep(0)
    (pending,) = bench.manager.list(actor.project_id)

    refused = await _svc_refused(close_bench_session(bench.deps, bench.no_graph, actor, pending.id))
    bench.local.gate.set()
    started = await opening

    assert (refused.status_code, refused.code) == (409, "session_starting")
    assert pending.status == "starting" and started.record.status == "active"
    assert bench.rows.added == []  # a refused stop is no event


async def test_sessions_are_listed_read_and_stopped_only_inside_their_project(
    bench: _SvcBench,
) -> None:
    """A session id from one project is nothing in another (cross-team, §7)."""
    actor, elsewhere = _svc_actor(), _svc_actor()
    viewer = actor.user.id
    sim = await open_bench_session(
        bench.deps, bench.no_graph, actor, _svc_body("sim", provider="mujoco")
    )
    await open_bench_session(
        bench.deps, bench.no_graph, elsewhere, _svc_body("sim", provider="mujoco")
    )

    listed = await visible_sessions(bench.deps, bench.no_graph, actor.project_id, viewer)
    ended = await visible_sessions(
        bench.deps, bench.no_graph, actor.project_id, viewer, status="ended"
    )
    real = await visible_sessions(bench.deps, bench.no_graph, actor.project_id, viewer, mode="real")
    read = await visible_session(
        bench.deps, bench.no_graph, actor.project_id, viewer, sim.record.id
    )
    foreign = [
        await _svc_refused(
            visible_session(bench.deps, bench.no_graph, elsewhere.project_id, viewer, sim.record.id)
        ),
        await _svc_refused(
            close_bench_session(bench.deps, bench.no_graph, elsewhere, sim.record.id)
        ),
        await _svc_refused(
            visible_session(bench.deps, bench.no_graph, actor.project_id, viewer, uuid.uuid4())
        ),
    ]

    assert [record.id for record in listed] == [sim.record.id]
    assert (ended, real) == ([], [])
    assert _svc_same(read, bench.manager.get(actor.project_id, sim.record.id))
    assert {(error.status_code, error.code, error.message) for error in foreign} == {
        (404, "not_found", "Session not found")
    }
    assert bench.manager.get(actor.project_id, sim.record.id).status == "active"  # not stopped


async def test_a_robot_opens_from_its_config_and_only_on_its_confirmed_host(
    bench: _SvcBench, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, arm = await _svc_arm(db)
    other_project = await _svc_project(db)
    actor = _svc_actor(project)
    body = _svc_body("real", provider="robot", robot_entity_id=str(arm.robot))
    robot = await db.get(GraphEntity, arm.robot)
    assert robot is not None

    async def another_host(self: LocalHostProvider) -> str | None:
        return "b" * 32

    monkeypatch.setattr(LocalHostProvider, "identity", another_host)
    robot.attrs = {**robot.attrs, "host_machine_id": "a" * 32}
    await db.flush()
    elsewhere = await _svc_refused(open_bench_session(bench.deps, db, actor, body))
    robot.attrs = {key: value for key, value in robot.attrs.items() if key != "host_machine_id"}
    await db.flush()
    foreign = await _svc_refused(
        open_bench_session(bench.deps, db, _svc_actor(other_project), body)
    )
    bench.local.robot_error = DeviceNotFoundError("no device with that serial")
    unplugged = await _svc_refused(open_bench_session(bench.deps, db, actor, body))
    bench.local.robot_error = None

    started = await open_bench_session(bench.deps, db, actor, body)

    assert (elsewhere.status_code, elsewhere.code) == (409, "host_mismatch")
    assert elsewhere.details == [{"host_machine_id": "a" * 32, "local_host_id": "b" * 32}]
    assert (foreign.status_code, foreign.code) == (404, "not_found")
    assert (unplugged.status_code, unplugged.code) == (404, "device_not_found")
    record = started.record
    assert (record.mode, record.provider, record.status) == ("real", "robot", "active")
    assert record.robot_entity_id == arm.robot
    assert record.label == f"Robot {ROBOT_NAME} ({DEVICE_REF})"
    assert record.device is not None
    assert (record.device["device_ref"], record.device["driver_id"]) == (DEVICE_REF, DRIVER_ID)
    (opened,) = bench.local.opened
    assert (opened["kind"], opened["project_id"], opened["user_id"]) == (
        "robot",
        project,
        actor.user.id,
    )
    assert opened["config"]["identity"]["binding"] == DEVICE_REF.removeprefix("usb:")
    # Stage B: a robot is a robot subject that takes every part, and holds its board.
    assert record.subject == BenchSubject(kind="robot", root_id=arm.robot, name=ROBOT_NAME)
    held = bench.manager.started[-1]
    assert (held["device_refs"], held["only_parts"], held["evaluate"]) == (
        frozenset({DEVICE_REF}),
        None,
        True,
    )


async def test_a_lone_part_opens_through_the_hardware_provider(
    bench: _SvcBench, db: AsyncSession
) -> None:
    project = await _svc_project(db)
    part = await _svc_lone_part(db, project)
    bare = await _svc_part(db, project, "not configured")
    actor = _svc_actor(project)
    by_entity = _svc_body("real", provider="hardware", entity_id=str(part))

    unconfigured = await _svc_refused(
        open_bench_session(
            bench.deps, db, actor, _svc_body("real", provider="hardware", entity_id=str(bare.id))
        )
    )
    unknown = await _svc_refused(
        open_bench_session(
            bench.deps,
            db,
            actor,
            _svc_body("real", provider="hardware", entity_id=str(uuid.uuid4())),
        )
    )
    started = await open_bench_session(bench.deps, db, actor, by_entity)
    # Stage B: the same part picked through `parts` is the same subject on the same board, so
    # it attaches; once that session is stopped it opens as the hardware provider does.
    again = await open_bench_session(bench.deps, db, actor, _svc_picked(part))
    await close_bench_session(bench.deps, db, actor, started.record.id)
    picked = await open_bench_session(bench.deps, db, actor, _svc_picked(part))

    assert (unconfigured.status_code, unconfigured.code) == (422, "validation_error")
    assert (unknown.status_code, unknown.code) == (404, "not_found")
    record = started.record
    assert (record.provider, record.robot_entity_id) == ("hardware", part)
    assert record.device is not None and record.device["device_ref"] == LONE_REF
    assert record.subject == BenchSubject(kind="part", root_id=part, name="lone board")
    assert (again.attached, again.record.id) == (True, started.record.id)
    assert (picked.attached, picked.record.provider) == (False, "parts")
    assert (picked.record.subject, picked.record.robot_entity_id) == (record.subject, part)
    assert [opened["config"]["robot_entity_id"] for opened in bench.local.opened] == [str(part)] * 2
    assert [
        (kwargs["device_refs"], kwargs["only_parts"], kwargs["evaluate"])
        for kwargs in bench.manager.started
    ] == [(frozenset({LONE_REF}), None, True)] * 2  # a lone part is judged too


async def test_a_replay_opens_a_recording_under_the_replay_root_as_its_robot(
    bench: _SvcBench, db: AsyncSession, tmp_path: Path
) -> None:
    project, arm = await _svc_arm(db)
    actor = _svc_actor(project)
    (tmp_path / "stall.json").write_text("{}")
    body = _svc_body(
        "real",
        provider="replay",
        recording="stall.json",
        driver_id=DRIVER_ID,
        robot_entity_id=str(arm.robot),
    )
    vars(bench.local)["listen_restarts"] = None  # a replay opens no board: it never asks

    unset = await _svc_refused(open_bench_session(bench.deps, db, actor, body))
    bench.settings.bench_replay_root = tmp_path
    started = await open_bench_session(bench.deps, db, actor, body, restart="refuse")

    assert (unset.status_code, unset.code) == (503, "source_unavailable")
    record = started.record
    assert (record.provider, record.robot_entity_id) == ("replay", arm.robot)
    assert record.label == f"Replay stall.json as {ROBOT_NAME}"
    assert record.device == {"device_ref": DEVICE_REF, "driver_id": DRIVER_ID, "replay": True}
    (opened,) = bench.local.opened
    assert opened["kind"] == "replay"
    assert opened["config"]["recording"] == str((tmp_path / "stall.json").resolve())
    assert record.subject == BenchSubject(kind="robot", root_id=arm.robot, name=ROBOT_NAME)
    assert bench.manager.started[-1]["device_refs"] == frozenset()  # and it holds no board
    assert started.restarted == ()


# ═══════════════════════════════════════════════════════════════════════════════════════
# Stage B: subjects, the attach rule, the restart check, who sees a session
# ═══════════════════════════════════════════════════════════════════════════════════════


@pytest.mark.parametrize("case", ["restarting", "no such path", "check fails", "cannot ask"])
async def test_a_raw_serial_open_that_may_restart_a_board_fails_closed(
    bench: _SvcBench, case: str
) -> None:
    """Decision b (docs/api/bench-sessions.md §5): each way of not knowing counts as a restart,
    refused unless allowed or approved for the board named."""
    actor = _svc_actor()
    by_path = _svc_body("real", provider="serial", confirmed_device_path=SERIAL_PATH)
    nowhere = _svc_body("real", provider="serial", confirmed_device_path="/dev/ttyACM9")
    by_serial = _svc_body("real", provider="serial", serial_number=SERIAL)
    body, named = {
        "restarting": (by_path, SERIAL_REF),  # a path alone, on a board that would restart
        "no such path": (nowhere, "/dev/ttyACM9"),  # no detected device is at it
        "check fails": (by_serial, SERIAL_REF),
        "cannot ask": (by_path, SERIAL_REF),
    }[case]
    if case == "restarting":
        bench.local.restarts = {SERIAL_REF}
    if case == "check fails":
        bench.local.broken = {SERIAL_REF}
    if case == "cannot ask":
        vars(bench.local)["listen_restarts"] = None  # a runner with no restart question

    refused = await _svc_refused(
        open_bench_session(bench.deps, bench.no_graph, actor, body, restart="refuse")
    )
    unapproved = await _svc_refused(
        open_bench_session(
            bench.deps,
            bench.no_graph,
            actor,
            body,
            restart="approved",
            approved_refs=frozenset({"usb:OTHER"}),
        )
    )
    nothing_opened = (list(bench.local.opened), bench.manager.list(actor.project_id))
    allowed = await open_bench_session(bench.deps, bench.no_graph, actor, body, restart="allow")
    approved = await open_bench_session(
        bench.deps,
        bench.no_graph,
        actor,
        body,
        restart="approved",
        approved_refs=frozenset({named}),
    )

    assert _svc_restart_refusals(refused, unapproved) == {
        (409, "restart_required", RESTART_REQUIRED)
    }
    assert refused.details == unapproved.details == [{"device_ref": named}]
    assert nothing_opened == ([], [])
    for started in (allowed, approved):
        assert started.restarted == (named,)
        assert started.record.device is not None
        assert started.record.device["restarted"] == [named]
    assert [opened["kind"] for opened in bench.local.opened] == ["serial", "serial"]
    assert len(bench.rows.added) == 0  # this member did not consent to data events


async def test_a_provider_that_opens_no_board_is_never_asked(
    bench: _SvcBench, tmp_path: Path
) -> None:
    actor = _svc_actor()
    bench.settings.bench_data_root = str(tmp_path)
    (tmp_path / "run.mcap").write_bytes(b"\x89MCAP0\r\n")
    bench.local.restarts = {SERIAL_REF, LEFT_REF}

    scene = await open_bench_session(
        bench.deps, bench.no_graph, actor, _svc_body("sim", provider="mujoco"), restart="refuse"
    )
    asked = list(bench.local.asked)
    vars(bench.local)["listen_restarts"] = None  # nor does a runner that cannot be asked matter
    others = [
        await open_bench_session(bench.deps, bench.no_graph, actor, body, restart="refuse")
        for body in (
            _svc_body("sim", provider="gazebo", topics=["/model/pose"]),
            _svc_body("sim", provider="mcap-replay", mcap_path="run.mcap"),
        )
    ]

    assert asked == []
    assert [one.restarted for one in (scene, *others)] == [(), (), ()]
    assert [one.record.status for one in (scene, *others)] == ["active"] * 3


async def test_planned_restart_says_what_would_restart_and_opens_nothing(
    bench: _SvcBench,
) -> None:
    actor = _svc_actor(user=_svc_user(consent=True))
    bench.local.restarts = {SERIAL_REF}

    serial = await planned_restart(
        bench.deps,
        bench.no_graph,
        actor,
        _svc_body("real", provider="serial", serial_number=SERIAL),
    )
    lost = await planned_restart(
        bench.deps,
        bench.no_graph,
        actor,
        _svc_body("real", provider="serial", confirmed_device_path="/dev/ttyACM9"),
    )
    sim = await planned_restart(
        bench.deps, bench.no_graph, actor, _svc_body("sim", provider="mujoco")
    )
    hosted = await _svc_refused(
        planned_restart(
            replace(bench.deps, local=None),
            bench.no_graph,
            actor,
            _svc_body("sim", provider="mujoco"),
        )
    )

    assert serial == RestartPlan(refs=(SERIAL_REF,), subject_name=f"Serial {SERIAL}")
    assert lost == RestartPlan(refs=("/dev/ttyACM9",), subject_name="Serial /dev/ttyACM9")
    assert sim == RestartPlan(refs=(), subject_name="MuJoCo demo")
    assert (hosted.status_code, hosted.code) == (503, "source_unavailable")
    assert bench.local.opened == [] and bench.manager.list(actor.project_id) == []
    assert bench.rows.added == []


async def test_a_raw_device_session_is_its_openers_alone(bench: _SvcBench) -> None:
    """Decision 17 (§6): a real session that names no hardware yet is shown to nobody else."""
    alice = _svc_actor()
    bob = _svc_actor(alice.project_id)
    project = alice.project_id
    raw = await open_bench_session(
        bench.deps,
        bench.no_graph,
        alice,
        _svc_body("real", provider="serial", serial_number=SERIAL),
    )
    sim = await open_bench_session(
        bench.deps, bench.no_graph, alice, _svc_body("sim", provider="mujoco")
    )

    mine = await visible_sessions(bench.deps, bench.no_graph, project, alice.user.id)
    theirs = await visible_sessions(bench.deps, bench.no_graph, project, bob.user.id)
    unseen = [
        await _svc_refused(
            visible_session(bench.deps, bench.no_graph, project, bob.user.id, raw.record.id)
        ),
        await _svc_refused(close_bench_session(bench.deps, bench.no_graph, bob, raw.record.id)),
    ]
    stopped = await close_bench_session(bench.deps, bench.no_graph, bob, sim.record.id)

    assert [(r.id, r.mine) for r in mine] == [(raw.record.id, True), (sim.record.id, True)]
    assert [(r.id, r.mine) for r in theirs] == [(sim.record.id, False)]  # a simulator is shared
    assert {(error.status_code, error.code, error.message) for error in unseen} == {
        (404, "not_found", "Session not found")
    }
    assert bench.manager.get(project, raw.record.id).status == "active"
    assert (stopped.status, stopped.mine) == ("ended", False)


async def test_a_session_names_the_recording_it_is_in(bench: _SvcBench, db: AsyncSession) -> None:
    """`recording` is the running run that names the session, for a viewer who may read that
    run's record; a run hidden from the viewer is not named, on any read."""
    project = await _svc_project(db)
    actor, teammate = _svc_actor(project), _svc_actor(project)
    started = await open_bench_session(bench.deps, db, actor, _svc_body("sim", provider="mujoco"))
    run_id, began = uuid.uuid4(), datetime.now(UTC)
    info = SimpleNamespace(
        id=run_id, status="running", session_id=started.record.id, started_at=began
    )
    captures = cast(RunCaptureManager, SimpleNamespace(active={run_id: SimpleNamespace(info=info)}))
    recording = replace(bench.deps, captures=captures)
    filed = GraphEntity(
        id=run_id,
        project_id=project,
        kind="bench_run",
        domain=Domain.PROJECT,
        origin="system",
        name="a run",
    )
    db.add(filed)
    await db.flush()

    read = await visible_session(recording, db, project, actor.user.id, started.record.id)
    (listed,) = await visible_sessions(recording, db, project, actor.user.id)
    await _svc_hide(db, actor.user.id, run_id)  # the run is of hardware the actor keeps hidden
    (theirs,) = await visible_sessions(recording, db, project, teammate.user.id)
    unnamed = await visible_session(recording, db, project, teammate.user.id, started.record.id)
    stopped = await close_bench_session(recording, db, actor, started.record.id)
    closed = await close_bench_session(recording, db, teammate, started.record.id)

    expected = SessionRecording(run_id=run_id, started_at=began)
    assert (read.recording, listed.recording, stopped.recording) == (expected,) * 3
    assert (theirs.recording, unnamed.recording, closed.recording) == (None,) * 3
    assert started.record.recording is None  # nothing was recording it when it started


async def test_a_start_on_a_held_brain_attaches_and_a_partial_overlap_opens_the_rest(
    bench: _SvcBench, db: AsyncSession
) -> None:
    """The attach rule (§4) on a robot of two brains, through the `parts` provider."""
    project = await _svc_project(db)
    twin = await _svc_twin(db, project)
    stray = await _svc_part(db, project, "on no robot")
    actor = _svc_actor(project, user=_svc_user(consent=True), via="sol")
    bench.local.restarts = {LEFT_REF}

    split = await _svc_refused(
        open_bench_session(bench.deps, db, actor, _svc_picked(twin.left, stray.id))
    )
    first = await open_bench_session(bench.deps, db, actor, _svc_picked(twin.left))
    again = await open_bench_session(bench.deps, db, actor, _svc_picked(twin.mid), restart="refuse")
    after_attach = (
        [record.id for record in bench.manager.list(project, status="active")],
        list(bench.local.asked),
        len(bench.local.opened),
    )
    wider = await open_bench_session(
        bench.deps, db, actor, _svc_picked(twin.left, twin.right), restart="refuse"
    )
    events = list(await db.scalars(select(DataEvent.event_type)))

    assert (split.status_code, split.code) == (422, "subject_split")
    # the first start opens only the brain that carries the picked part, and filters to it
    assert (first.record.provider, first.record.robot_entity_id) == ("parts", twin.robot)
    assert first.record.subject == BenchSubject(
        kind="parts", root_id=twin.robot, name=TWIN_NAME, part_ids=[twin.left]
    )
    assert first.record.label == f"Robot {TWIN_NAME} ({LEFT_REF})"
    assert (first.attached, first.restarted, first.widened) == (False, (LEFT_REF,), ())
    assert first.record.device is not None and first.record.device["restarted"] == [LEFT_REF]
    opened_first = bench.manager.started[0]
    assert (tuple(opened_first["only_parts"]), opened_first["device_refs"]) == (
        (twin.left,),
        frozenset({LEFT_REF}),
    )
    assert (opened_first["evaluate"], opened_first["started_via"]) == (True, "sol")
    # a second start on that brain widens the session: no slot, no open, no restart question
    assert (again.attached, again.record.id) == (True, first.record.id)
    assert (again.restarted, again.widened) == ((), ())
    assert again.record.subject is not None
    assert again.record.subject.part_ids == [twin.left, twin.mid]
    assert after_attach == ([first.record.id], [LEFT_REF], 1)
    # a start that needs one more brain opens only that one and widens the holder
    assert (wider.attached, wider.widened, wider.restarted) == (False, (first.record.id,), ())
    assert wider.record.id != first.record.id
    assert wider.record.subject is not None
    assert wider.record.subject.part_ids == [twin.left, twin.right]
    assert wider.record.label == f"Robot {TWIN_NAME} ({RIGHT_REF})"
    assert bench.manager.started[1]["device_refs"] == frozenset({RIGHT_REF})
    assert [opened["config"]["identity"]["binding"] for opened in bench.local.opened] == [
        "AAA",
        "BBB",
    ]
    assert bench.local.asked == [LEFT_REF, RIGHT_REF]
    assert events == ["bench.session_started"] * 2  # an attach is no event


async def test_a_board_that_would_restart_is_refused_allowed_or_approved(
    bench: _SvcBench, db: AsyncSession
) -> None:
    """The restart policy (§5) for hardware in the graph: every restarting board is named."""
    project = await _svc_project(db)
    twin = await _svc_twin(db, project)
    actor = _svc_actor(project)
    body = _svc_body("real", provider="robot", robot_entity_id=str(twin.robot))
    both = [{"device_ref": LEFT_REF}, {"device_ref": RIGHT_REF}]

    quiet = await open_bench_session(bench.deps, db, actor, body, restart="refuse")
    await close_bench_session(bench.deps, db, actor, quiet.record.id)
    bench.local.restarts = {LEFT_REF, RIGHT_REF}
    planned = await planned_restart(bench.deps, db, actor, body)
    refused = await _svc_refused(open_bench_session(bench.deps, db, actor, body, restart="refuse"))
    half = await _svc_refused(
        open_bench_session(
            bench.deps, db, actor, body, restart="approved", approved_refs=frozenset({LEFT_REF})
        )
    )
    opened_before = len(bench.local.opened)
    approved = await open_bench_session(
        bench.deps,
        db,
        actor,
        body,
        restart="approved",
        approved_refs=frozenset({LEFT_REF, RIGHT_REF, "usb:OTHER"}),
    )
    held = await planned_restart(bench.deps, db, actor, body)
    await close_bench_session(bench.deps, db, actor, approved.record.id)
    allowed = await open_bench_session(bench.deps, db, actor, body, restart="allow")

    assert quiet.restarted == ()  # a board that does not restart needs nothing
    assert quiet.record.device is not None and "restarted" not in quiet.record.device
    assert planned == RestartPlan(refs=(LEFT_REF, RIGHT_REF), subject_name=TWIN_NAME)
    assert _svc_restart_refusals(refused, half) == {(409, "restart_required", RESTART_REQUIRED)}
    assert refused.details == half.details == both
    assert opened_before == 2  # the two brains of the quiet start, and nothing since
    assert approved.restarted == allowed.restarted == (LEFT_REF, RIGHT_REF)
    assert approved.record.device is not None
    assert approved.record.device["restarted"] == [LEFT_REF, RIGHT_REF]
    assert held == RestartPlan(refs=(), subject_name=TWIN_NAME)  # it would attach: no restart
    assert approved.record.subject == BenchSubject(kind="robot", root_id=twin.robot, name=TWIN_NAME)
    assert bench.manager.started[-1]["device_refs"] == frozenset({LEFT_REF, RIGHT_REF})


async def test_hardware_kept_out_of_the_graph_is_its_onboarders_alone(
    bench: _SvcBench, db: AsyncSession
) -> None:
    """Hidden hardware (docs/api/hardware.md §1a): a teammate can neither start a session of it
    nor see, read or stop its onboarder's."""
    project, arm = await _svc_arm(db)
    lone = await _svc_lone_part(db, project)
    alice, bob = _svc_actor(project), _svc_actor(project)
    await _svc_hide(db, alice.user.id, arm.robot, *arm.parts, lone)
    by_entity = _svc_body("real", provider="hardware", entity_id=str(lone))
    bodies = [
        _svc_body("real", provider="robot", robot_entity_id=str(arm.robot)),
        by_entity,
        _svc_picked(arm.parts[0]),
        _svc_picked(lone),
    ]

    with bind_scope(GraphReadScope(project, viewer_id=bob.user.id)):
        refused = [
            await _svc_refused(open_bench_session(bench.deps, db, bob, body)) for body in bodies
        ]
        refused.append(await _svc_refused(planned_restart(bench.deps, db, bob, by_entity)))
    with bind_scope(GraphReadScope(project, viewer_id=alice.user.id)):
        started = await open_bench_session(bench.deps, db, alice, by_entity)
    mine = await visible_sessions(bench.deps, db, project, alice.user.id)
    theirs = await visible_sessions(bench.deps, db, project, bob.user.id)
    unseen = [
        await _svc_refused(
            visible_session(bench.deps, db, project, bob.user.id, started.record.id)
        ),
        await _svc_refused(close_bench_session(bench.deps, db, bob, started.record.id)),
    ]

    assert {(error.status_code, error.code) for error in refused} == {(404, "not_found")}
    assert len(bench.local.opened) == 1  # only its onboarder's start reached the runner
    assert [(record.id, record.mine) for record in mine] == [(started.record.id, True)]
    assert theirs == []
    assert {(error.status_code, error.code, error.message) for error in unseen} == {
        (404, "not_found", "Session not found")
    }
    assert bench.manager.get(project, started.record.id).status == "active"
