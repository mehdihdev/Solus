"""`bench.run_test`'s start, the service half (SOLUSDEV-330 P9-11, spec 1.9 start).

A test runs IN SIMULATION only, in the caller's own world Solus started: the runner opens a
listening session there (or uses the caller's own), records it, arms the look seam, marks the
test running and answers the routed routine call built from the STORED routine. It never moves
anything itself, and on a failure it undoes only what it opened. A real session manager and the
service's own open run here over a fake local runner; the recorder and the seam are fakes."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from solus_api.agent.tools.gazebo_models import RunRoutine
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.agent.turn_context import bind_action_mode
from solus_api.core.errors import APIError
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.edges import write_edge
from solus_api.graph.read_scope import GraphReadScope, bind_scope, visibility_attrs
from solus_api.graph.resolver import DictEntityResolver
from solus_api.graph.telemetry import TelemetryPlumbing
from solus_api.hardware.store import ROBOT_KIND
from solus_api.livebench.bench_router import BenchSessionIn
from solus_api.livebench.bench_session_service import open_bench_session
from solus_api.livebench.bench_subject_types import BenchActor, BenchDeps, StartedSession
from solus_api.livebench.runs import run_recording_service
from solus_api.livebench.runs.run_recording_service import ALREADY_RECORDING
from solus_api.livebench.sessions import BenchSessionOut, SessionManager
from solus_api.livebench.sim_runs import _NOT_INPUTS
from solus_api.livebench.sim_tests import sim_test_runner
from solus_api.livebench.sim_tests.sim_test_runner import (
    ALREADY_RUNNING,
    CHANGED_WHILE_STARTING,
    JUDGE_NEXT,
    NEED_WORLD,
    NO_STREAM,
    NO_WORLD_NAME,
    NOT_VALID,
    PART_HIDDEN,
    SEVERAL_MODELS,
    TEAMMATE_WORLD,
    UNMAPPED,
    start_test,
)
from solus_api.livebench.sim_tests.sim_test_store import TEST_NOT_FOUND, load_test, save_test
from solus_api.livebench.sim_tests.sim_test_types import (
    ROUTINE_KEYS,
    RUN_GRACE_SECONDS,
    BenchTestSpec,
    StoredBenchTest,
    routed_digest,
)
from solus_api.models import DataEvent, Domain, GraphEntity, Project, SolusEntry, Team, User
from solus_api.simulation.sessions_ledger import SessionsLedger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_bench_router import FakeLocal

Maker = async_sessionmaker[AsyncSession]
Clock = Callable[[], datetime]

PROVIDER = "gazebo"  # the routine tool's target; the runner itself never names one
NO_STREAM_PROVIDER = "isaac"  # a ledger provider the bench cannot stream at HEAD
WORLD = "arm_world"
MODEL = "arm"
SIM_SESSION = "gz-0001"
SCENE_REF = "worlds/arm_world.sdf"
NAME = "Sweep the shoulder"
RULE = "current_over_rating"
PART_NAMES = ("Shoulder servo", "Wrist servo", "Elbow servo", "Base servo", "Drive motor")
HIDDEN_NAME = "Secret gripper"


# ----------------------------------------------------------------------------- the world


@dataclass(frozen=True)
class TstrWorld:
    project: uuid.UUID
    team: uuid.UUID
    member: uuid.UUID
    mate: uuid.UUID
    arm: uuid.UUID  # shoulder joint of MODEL in WORLD
    wrist: uuid.UUID  # wrist joint of MODEL in WORLD
    elbow: uuid.UUID  # a joint of ANOTHER model in WORLD
    base: uuid.UUID  # a joint in another world only
    motor: uuid.UUID  # no alias: watched only
    hidden: uuid.UUID  # kept out of the graph by the mate


def _tstr_alias(provider: str, device_id: str) -> dict[str, str]:
    return {"provider": provider, "device_id": device_id}


def _tstr_part(
    project: uuid.UUID, name: str, aliases: Sequence[dict[str, str]], **attrs: Any
) -> GraphEntity:
    return GraphEntity(
        project_id=project,
        kind="component",
        domain=Domain.ELECTRICAL,
        origin="manual",
        name=name,
        attrs={"sim_aliases": list(aliases), **attrs},
    )


def _tstr_user(label: str) -> User:
    tag = uuid.uuid4().hex[:8]
    email = f"{label}-{tag}@example.com"
    return User(supabase_user_id=f"sub-{tag}", email=email, data_collection_consent=True)


async def tstr_contains(
    db: AsyncSession, project: uuid.UUID, robot: uuid.UUID, part: uuid.UUID
) -> None:
    await write_edge(
        db,
        project_id=project,
        src_id=robot,
        dst_id=part,
        relation_type="contains",
        origin="manual",
        confidence=1.0,
        evidence=[],
        created_by=None,
    )


async def tstr_seed(maker: Maker) -> TstrWorld:
    """A team's project, the member and a teammate, and the parts every test names."""
    async with maker() as db:
        team = Team(name="T")
        member, mate = _tstr_user("runner"), _tstr_user("mate")
        db.add_all([team, member, mate])
        await db.flush()
        project = Project(team_id=team.id, name="Rover")
        db.add(project)
        await db.flush()
        joint, at = f"{WORLD}/{MODEL}", project.id
        shoulder = [_tstr_alias(p, f"{joint}/shoulder") for p in (PROVIDER, NO_STREAM_PROVIDER)]
        hidden = visibility_attrs(in_graph=False, onboarded_by=mate.id)
        parts = [
            _tstr_part(at, PART_NAMES[0], shoulder),
            _tstr_part(at, PART_NAMES[1], [_tstr_alias(PROVIDER, f"{joint}/wrist")]),
            _tstr_part(at, PART_NAMES[2], [_tstr_alias(PROVIDER, f"{WORLD}/other/elbow")]),
            _tstr_part(at, PART_NAMES[3], [_tstr_alias(PROVIDER, "far_world/arm/base")]),
            _tstr_part(at, PART_NAMES[4], []),
            _tstr_part(at, HIDDEN_NAME, [_tstr_alias(PROVIDER, f"{joint}/grip")], **hidden),
        ]
        robot = GraphEntity(
            project_id=at, kind=ROBOT_KIND, domain=Domain.PROJECT, origin="manual", name="Rover"
        )
        db.add_all([*parts, robot])
        await db.flush()
        for part in parts:  # a sim Run is filed only for a robot (`sim_runs.NO_ROBOT`)
            await tstr_contains(db, at, robot.id, part.id)
        await db.commit()
        ids = [part.id for part in parts]
        return TstrWorld(project.id, team.id, member.id, mate.id, *ids)


def tstr_spec(
    driven: Sequence[uuid.UUID], watched: Sequence[uuid.UUID] = (), *, sweep: bool = False
) -> BenchTestSpec:
    """Watched parts come FIRST in `part_ids`, so `joints` must follow `part_ids` order."""
    targets = [{"part_id": str(part), "rad": 0.5 + index} for index, part in enumerate(driven)]
    routine: dict[str, Any] = {
        "kind": "joint_trajectory",
        "duration_s": 2.0,
        "waypoints": [{"t_s": 1.0, "targets": targets}, {"t_s": 2.0, "targets": targets[:1]}],
        "sweep": None,
    }
    if sweep:
        swept = {"part_id": str(driven[0]), "lower_rad": -1.0, "upper_rad": 1, "speed_rad_s": 0.5}
        routine = {"kind": "sweep", "duration_s": 4, "waypoints": None, "sweep": swept}
    return BenchTestSpec.model_validate(
        {
            "part_ids": [str(part) for part in (*watched, *driven)],
            "routine": routine,
            "pass_rule": [{"rule_ids": [RULE], "part_ids": [], "severity_at_least": "warning"}],
            "notes": None,
        }
    )


async def tstr_save(
    maker: Maker,
    world: TstrWorld,
    spec: BenchTestSpec,
    *,
    by: uuid.UUID | None = None,
    name: str = NAME,
) -> uuid.UUID:
    async with maker() as db:
        entry, _ = await save_test(
            db,
            world.project,
            name=name,
            spec=spec,
            created_by=by or world.member,
            now=datetime.now(UTC),
        )
        await db.commit()
        return entry.id


async def tstr_stored(maker: Maker, world: TstrWorld, entry_id: uuid.UUID) -> StoredBenchTest:
    async with maker() as db:
        return (await load_test(db, world.project, entry_id)).test


async def tstr_events(maker: Maker, project: uuid.UUID, event_type: str) -> list[dict[str, Any]]:
    async with maker() as db:
        rows = await db.scalars(
            select(DataEvent).where(
                DataEvent.project_id == project, DataEvent.event_type == event_type
            )
        )
        return [dict(row.payload) for row in rows]


# ----------------------------------------------------------------------------- the bench


class TstrManager(SessionManager):
    """A real session manager that remembers what each start was handed."""

    def __init__(self) -> None:
        super().__init__(TelemetryPlumbing(InMemoryTelemetryBuffer(), DictEntityResolver({})))
        self.started: list[dict[str, Any]] = []

    async def start(self, project_id: uuid.UUID, **kwargs: Any) -> BenchSessionOut:
        self.started.append(kwargs)
        return await super().start(project_id, **kwargs)


class TstrLooks:
    """P7's scheduler as the seam sees it: every call recorded, False answered (a sim session)."""

    def __init__(self) -> None:
        self.calls: list[tuple[uuid.UUID, uuid.UUID, bool]] = []

    def set_test_running(
        self, project_id: uuid.UUID, session_id: uuid.UUID, on: bool, until: datetime | None = None
    ) -> bool:
        self.calls.append((project_id, session_id, on))
        return False

    def status(self, project_id: uuid.UUID, session_id: uuid.UUID) -> None:
        """What the session service reads for a session's wire shape (P7-12): a sim session
        has no looks."""
        return None


@dataclass
class TstrRecorder:
    """The recording service as the runner calls it: each start and stop recorded. As in
    production, a session that a running recording already captures refuses a second one
    (`409 already_recording`) until that recording is stopped."""

    refusal: APIError | None = None
    started: list[dict[str, Any]] = field(default_factory=list)
    stopped: list[dict[str, Any]] = field(default_factory=list)
    recording: dict[uuid.UUID, uuid.UUID] = field(default_factory=dict)  # session -> its run

    async def start(
        self,
        deps: BenchDeps,
        db: AsyncSession,
        actor: BenchActor,
        session_ids: Sequence[uuid.UUID],
        name: str,
        **options: Any,
    ) -> Any:
        if self.refusal is not None:
            raise self.refusal
        if any(session_id in self.recording for session_id in session_ids):
            raise APIError(409, "already_recording", ALREADY_RECORDING)
        run_id = uuid.uuid4()
        self.started.append({"run_id": run_id, "session_ids": list(session_ids), "name": name})
        self.started[-1].update(options)
        self.recording.update(dict.fromkeys(session_ids, run_id))
        return SimpleNamespace(id=run_id)

    async def stop(self, deps: BenchDeps, db: AsyncSession, actor: BenchActor, **named: Any) -> Any:
        self.stopped.append(named)
        self.recording = {s: r for s, r in self.recording.items() if r != named.get("run_id")}
        return SimpleNamespace(id=named.get("run_id"))


class TstrHub:
    def __init__(self) -> None:
        self.frames: list[dict[str, Any]] = []

    async def publish(self, project_id: uuid.UUID, frame: dict[str, Any]) -> None:
        self.frames.append(frame)


@dataclass(frozen=True)
class TstrDeps(BenchDeps):
    """`BenchDeps` with P7-11's `looks` field, which the runner reads through `getattr`."""

    looks: Any = None


@dataclass
class TstrBench:
    local: FakeLocal = field(default_factory=FakeLocal)
    manager: TstrManager = field(default_factory=TstrManager)
    looks: TstrLooks = field(default_factory=TstrLooks)
    recorder: TstrRecorder = field(default_factory=TstrRecorder)
    hub: TstrHub = field(default_factory=TstrHub)

    @property
    def deps(self) -> BenchDeps:
        return TstrDeps(
            local=self.local,
            settings=SimpleNamespace(bench_data_root=None, bench_replay_root=None),
            manager=self.manager,
            captures=None,
            artifacts=None,
            hub=cast(Any, self.hub),
            looks=self.looks,
        )

    def active(self, project: uuid.UUID) -> list[uuid.UUID]:
        return [record.id for record in self.manager.list(project, status="active")]


@pytest.fixture
def maker(engine: AsyncEngine) -> Maker:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
async def world(maker: Maker) -> TstrWorld:
    return await tstr_seed(maker)


@pytest.fixture
async def bench(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[TstrBench]:
    made = TstrBench()
    monkeypatch.setattr(sim_test_runner, "start_recording", made.recorder.start)
    monkeypatch.setattr(sim_test_runner, "stop_recording", made.recorder.stop)
    try:
        yield made
    finally:
        await made.manager.aclose_all()


@pytest.fixture
def ledger(maker: Maker) -> SessionsLedger:
    return SessionsLedger(maker)


async def tstr_owned_world(
    ledger: SessionsLedger,
    world: TstrWorld,
    by: uuid.UUID,
    *,
    provider: str = PROVIDER,
    scene_name: str | None = WORLD,
) -> None:
    await ledger.record_owned_start(
        project_id=world.project,
        provider=provider,
        session_id=SIM_SESSION,
        call_id=None,
        scene_ref=SCENE_REF,
        created_by=by,
        scene_name=scene_name,
    )


async def tstr_start(
    maker: Maker,
    bench: TstrBench,
    ledger: SessionsLedger,
    world: TstrWorld,
    entry_id: uuid.UUID,
    *,
    by: uuid.UUID | None = None,
    clock: Clock | None = None,
) -> dict[str, Any]:
    """`start_test` as the tool calls it: the member's scope bound, a `sol` actor."""
    user_id = by or world.member
    async with maker() as db:
        user = await db.get(User, user_id)
        assert user is not None
        actor = BenchActor(project_id=world.project, team_id=world.team, user=user, via="sol")
        with bind_scope(GraphReadScope(world.project, viewer_id=user_id)):
            return await start_test(
                bench.deps,
                db,
                actor,
                ledger,
                entry_id,
                clock=clock or (lambda: datetime.now(UTC)),
            )


async def tstr_refused(call: Awaitable[Any]) -> ToolException:
    with pytest.raises(ToolException) as caught:
        await call
    return caught.value


def tstr_nothing_opened(bench: TstrBench, world: TstrWorld) -> None:
    assert bench.local.opened == []
    assert bench.manager.started == []
    assert bench.recorder.started == []
    assert bench.looks.calls == []


# ----------------------------------------------------------------------------- refusals


async def test_a_guide_turn_refuses_the_start(
    maker: Maker, bench: TstrBench, ledger: SessionsLedger, world: TstrWorld
) -> None:
    await tstr_owned_world(ledger, world, world.member)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))
    with bind_action_mode("guide"):
        refused = await tstr_refused(tstr_start(maker, bench, ledger, world, entry_id))
    assert refused.code == ToolErrorCode.UNAUTHORIZED
    tstr_nothing_opened(bench, world)


async def test_an_unknown_test_and_an_unreadable_one_are_refused(
    maker: Maker, bench: TstrBench, ledger: SessionsLedger, world: TstrWorld
) -> None:
    await tstr_owned_world(ledger, world, world.member)
    missing = await tstr_refused(tstr_start(maker, bench, ledger, world, uuid.uuid4()))
    assert (missing.message, missing.code) == (TEST_NOT_FOUND, ToolErrorCode.NOT_FOUND)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))
    async with maker() as db:
        entry = await db.get(SolusEntry, entry_id)
        assert entry is not None
        entry.payload = {"spec": "not a test"}
        await db.commit()
    unreadable = await tstr_refused(tstr_start(maker, bench, ledger, world, entry_id))
    assert (unreadable.message, unreadable.code) == (NOT_VALID, ToolErrorCode.INVALID_ARGS)
    tstr_nothing_opened(bench, world)


async def test_with_no_owned_world_the_answer_routes_to_starting_one(
    maker: Maker, bench: TstrBench, ledger: SessionsLedger, world: TstrWorld
) -> None:
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))
    answer = await tstr_start(maker, bench, ledger, world, entry_id)
    assert answer == {"routed": True, "say": NEED_WORLD}
    tstr_nothing_opened(bench, world)


@pytest.mark.parametrize(
    ("owner", "provider", "scene_name", "driven", "sentence"),
    [
        ("mate", PROVIDER, WORLD, "arm", TEAMMATE_WORLD),
        # `base` has no joint in any world it could name: reading aliases would be UNMAPPED
        ("member", PROVIDER, None, "base", NO_WORLD_NAME),
        ("member", NO_STREAM_PROVIDER, WORLD, "arm", NO_STREAM),
    ],
    ids=["teammates_world", "world_with_no_name_before_any_alias", "provider_cannot_stream"],
)
async def test_a_world_the_test_cannot_run_in_refuses_and_leaves_nothing_open(
    maker: Maker,
    bench: TstrBench,
    ledger: SessionsLedger,
    world: TstrWorld,
    owner: str,
    provider: str,
    scene_name: str | None,
    driven: str,
    sentence: str,
) -> None:
    by = world.mate if owner == "mate" else world.member
    await tstr_owned_world(ledger, world, by, provider=provider, scene_name=scene_name)
    entry_id = await tstr_save(maker, world, tstr_spec([getattr(world, driven)]))
    refused = await tstr_refused(tstr_start(maker, bench, ledger, world, entry_id))
    assert (refused.message, refused.code) == (sentence, ToolErrorCode.UNAVAILABLE)
    tstr_nothing_opened(bench, world)
    assert bench.active(world.project) == []


async def test_a_driven_part_with_no_joint_in_this_world_is_unmapped(
    maker: Maker, bench: TstrBench, ledger: SessionsLedger, world: TstrWorld
) -> None:
    await tstr_owned_world(ledger, world, world.member)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm, world.base]))
    refused = await tstr_refused(tstr_start(maker, bench, ledger, world, entry_id))
    assert refused.code == ToolErrorCode.INVALID_ARGS
    assert refused.message.startswith(UNMAPPED)
    assert str(world.base) in refused.message and str(world.arm) not in refused.message
    tstr_nothing_opened(bench, world)


async def test_driven_parts_of_two_models_are_refused(
    maker: Maker, bench: TstrBench, ledger: SessionsLedger, world: TstrWorld
) -> None:
    await tstr_owned_world(ledger, world, world.member)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm, world.elbow]))
    refused = await tstr_refused(tstr_start(maker, bench, ledger, world, entry_id))
    assert (refused.message, refused.code) == (SEVERAL_MODELS, ToolErrorCode.INVALID_ARGS)
    tstr_nothing_opened(bench, world)


@pytest.mark.parametrize("role", ["driven", "watched"])
async def test_a_part_hidden_from_the_runner_refuses_and_is_never_named(
    maker: Maker, bench: TstrBench, ledger: SessionsLedger, world: TstrWorld, role: str
) -> None:
    await tstr_owned_world(ledger, world, world.member)
    spec = (
        tstr_spec([world.arm, world.hidden])
        if role == "driven"
        else tstr_spec([world.arm], [world.hidden])
    )
    entry_id = await tstr_save(maker, world, spec, by=world.mate)
    refused = await tstr_refused(tstr_start(maker, bench, ledger, world, entry_id))
    assert (refused.message, refused.code) == (PART_HIDDEN, ToolErrorCode.NOT_FOUND)
    assert HIDDEN_NAME not in refused.message and str(world.hidden) not in refused.message
    tstr_nothing_opened(bench, world)


# ----------------------------------------------------------------------------- the start


async def test_a_start_routes_the_stored_routine_and_marks_the_test_running(
    maker: Maker, bench: TstrBench, ledger: SessionsLedger, world: TstrWorld
) -> None:
    await tstr_owned_world(ledger, world, world.member)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm, world.wrist], [world.motor]))
    started_at = datetime.now(UTC)
    answer = await tstr_start(maker, bench, ledger, world, entry_id, clock=lambda: started_at)

    routed = answer["next_args"]
    assert set(routed) == {"session_id", *ROUTINE_KEYS}
    assert routed == {
        "session_id": SIM_SESSION,
        "model": MODEL,
        "routine": "joint_trajectory",
        "duration_s": 2.0,
        "joints": ["shoulder", "wrist"],
        "waypoints": [
            {"t_s": 1.0, "positions": {"shoulder": 0.5, "wrist": 1.5}},
            {"t_s": 2.0, "positions": {"shoulder": 0.5}},
        ],
        "sweep": None,
    }
    dumped = RunRoutine.model_validate(routed).model_dump()
    filed = {key: value for key, value in dumped.items() if key not in _NOT_INPUTS}
    session_id = uuid.UUID(answer["session_id"])
    assert answer["next_tool"] == f"{PROVIDER}.run_routine"
    assert answer["then"] == JUDGE_NEXT and answer["routed"] is True
    assert answer["test_id"] == str(entry_id)

    running = (await tstr_stored(maker, world, entry_id)).running
    assert running is not None
    assert running.routed_digest == routed_digest(filed)
    assert running.session_id == session_id and running.started_by == world.member
    assert running.started_at == started_at
    assert running.expires_at == started_at + timedelta(seconds=2.0 + RUN_GRACE_SECONDS)
    assert (running.provider, running.scene_ref) == (PROVIDER, SCENE_REF)  # the routed world
    assert running.opened_session is True and running.opened_recording is True
    assert str(running.run_id) == answer["run_id"]

    opened = bench.manager.get(world.project, session_id)
    assert opened.started_via == "sol" and opened.mode == "sim" and opened.status == "active"
    assert bench.local.opened[0]["world"] == WORLD and bench.local.opened[0]["model"] == MODEL
    assert bench.looks.calls == [(world.project, session_id, True)]
    assert len(bench.hub.frames) == 1
    assert bench.hub.frames[0]["counts"]["entities_updated"] == 1
    started = await tstr_events(maker, world.project, "bench.test_started")
    assert started == [{"entry_id": str(entry_id), "session_id": answer["session_id"]}]  # ids


async def test_the_recording_is_a_sim_run_of_the_routed_routine(
    maker: Maker, bench: TstrBench, ledger: SessionsLedger, world: TstrWorld
) -> None:
    await tstr_owned_world(ledger, world, world.member)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm], sweep=True))
    answer = await tstr_start(maker, bench, ledger, world, entry_id)
    assert answer["next_args"]["sweep"] == {
        "joint": "shoulder",
        "lower": -1.0,
        "upper": 1.0,
        "speed_rad_s": 0.5,
    }
    assert answer["next_args"]["waypoints"] is None
    assert answer["next_args"]["joints"] == ["shoulder"]
    [recording] = bench.recorder.started
    assert recording["session_ids"] == [uuid.UUID(answer["session_id"])]
    assert recording["name"] == f"Test · {NAME}"
    assert recording["origin"] == "sim"
    sim = recording["sim"]
    assert (sim.provider, sim.scene_ref) == (PROVIDER, SCENE_REF)
    without_session = {k: v for k, v in answer["next_args"].items() if k != "session_id"}
    assert sim.routine == without_session
    assert str(recording["run_id"]) == answer["run_id"]


async def test_a_test_stored_by_one_member_runs_in_the_runners_own_world(
    maker: Maker, bench: TstrBench, ledger: SessionsLedger, world: TstrWorld
) -> None:
    await tstr_owned_world(ledger, world, world.mate)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]), by=world.member)
    answer = await tstr_start(maker, bench, ledger, world, entry_id, by=world.mate)
    assert answer["next_args"]["session_id"] == SIM_SESSION
    assert answer["next_args"]["waypoints"][0]["positions"] == {"shoulder": 0.5}
    running = (await tstr_stored(maker, world, entry_id)).running
    assert running is not None and running.started_by == world.mate
    owner = bench.manager.owner_of(world.project, uuid.UUID(answer["session_id"]))
    assert owner == world.mate


async def test_a_second_start_is_already_running(
    maker: Maker, bench: TstrBench, ledger: SessionsLedger, world: TstrWorld
) -> None:
    await tstr_owned_world(ledger, world, world.member)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))
    first = await tstr_start(maker, bench, ledger, world, entry_id)
    refused = await tstr_refused(tstr_start(maker, bench, ledger, world, entry_id))
    assert (refused.message, refused.code) == (ALREADY_RUNNING, ToolErrorCode.UNAVAILABLE)
    assert bench.active(world.project) == [uuid.UUID(first["session_id"])]
    assert len(bench.manager.started) == 1


async def test_two_starts_racing_past_the_check_leave_the_first_mark_standing(
    maker: Maker,
    bench: TstrBench,
    ledger: SessionsLedger,
    world: TstrWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await tstr_owned_world(ledger, world, world.member)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))
    first = await tstr_start(maker, bench, ledger, world, entry_id)

    # the second read the entry before the first's mark: it passes step 5 and opens; the
    # store's own read under the lock (`mark_running`) sees the mark
    async def before_the_mark(db: AsyncSession, project: uuid.UUID, entry: uuid.UUID) -> Any:
        loaded = await load_test(db, project, entry)
        return replace(loaded, test=loaded.test.model_copy(update={"running": None}))

    monkeypatch.setattr(sim_test_runner, "load_test", before_the_mark)
    refused = await tstr_refused(tstr_start(maker, bench, ledger, world, entry_id))
    assert (refused.message, refused.code) == (ALREADY_RUNNING, ToolErrorCode.UNAVAILABLE)
    first_session = uuid.UUID(first["session_id"])
    # the racing start attached to the first start's session (P9-11b): one session, none closed
    assert len(bench.manager.started) == 1
    assert bench.active(world.project) == [first_session]
    assert [s.id for s in bench.manager.list(world.project) if s.status == "ended"] == []
    assert bench.looks.calls == [(world.project, first_session, True)]  # the cadence stays on
    # the first's recording still captures the session: the second recorded nothing to stop
    assert len(bench.recorder.started) == 1 and bench.recorder.stopped == []
    running = (await tstr_stored(maker, world, entry_id)).running
    assert running is not None and running.session_id == first_session


async def test_with_no_recorder_or_a_session_already_recording_the_test_still_runs(
    maker: Maker,
    bench: TstrBench,
    ledger: SessionsLedger,
    world: TstrWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await tstr_owned_world(ledger, world, world.member)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))
    # no recorder: the real service, on deps with no capture manager
    monkeypatch.setattr(sim_test_runner, "start_recording", run_recording_service.start_recording)
    # started long ago, so its mark has expired and the second test may use the session (D5)
    long_ago = datetime.now(UTC) - timedelta(hours=1)
    answer = await tstr_start(maker, bench, ledger, world, entry_id, clock=lambda: long_ago)
    assert answer["run_id"] is None
    running = (await tstr_stored(maker, world, entry_id)).running
    assert running is not None and running.opened_recording is False and running.run_id is None

    other = await tstr_save(maker, world, tstr_spec([world.wrist]), name="Wrist check")
    monkeypatch.setattr(sim_test_runner, "start_recording", bench.recorder.start)
    bench.recorder.refusal = APIError(409, "already_recording", ALREADY_RECORDING)
    refused_recording = await tstr_start(maker, bench, ledger, world, other)
    assert refused_recording["run_id"] is None
    marked = (await tstr_stored(maker, world, other)).running
    assert marked is not None and marked.opened_recording is False


async def test_the_caller_own_session_is_used_and_kept_open_on_a_failure(
    maker: Maker,
    bench: TstrBench,
    ledger: SessionsLedger,
    world: TstrWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """At HEAD a sim open names no board, so `plan_attach` never attaches one: the attach
    answer is given by a stand-in for the service's open."""
    await tstr_owned_world(ledger, world, world.member)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))
    own = await tstr_open_own(maker, bench, world)

    async def attached(*args: Any, **kwargs: Any) -> StartedSession:
        return StartedSession(record=own, attached=True)

    monkeypatch.setattr(sim_test_runner, "open_bench_session", attached)
    # started long ago, so its mark has expired and the second test may use the session (D5)
    long_ago = datetime.now(UTC) - timedelta(hours=1)
    answer = await tstr_start(maker, bench, ledger, world, entry_id, clock=lambda: long_ago)
    assert answer["session_id"] == str(own.id)
    running = (await tstr_stored(maker, world, entry_id)).running
    assert running is not None and running.opened_session is False

    other = await tstr_save(maker, world, tstr_spec([world.wrist]), name="Wrist check")

    async def changed(*args: Any, **kwargs: Any) -> Any:
        raise APIError(409, "conflict", CHANGED_WHILE_STARTING)

    monkeypatch.setattr(sim_test_runner, "mark_running", changed)
    refused = await tstr_refused(tstr_start(maker, bench, ledger, world, other))
    assert (refused.message, refused.code) == (CHANGED_WHILE_STARTING, ToolErrorCode.UNAVAILABLE)
    assert bench.manager.get(world.project, own.id).status == "active"
    # the first test's recording still captures the session: the refused one recorded nothing
    assert len(bench.recorder.started) == 1 and bench.recorder.stopped == []
    # the refused start never armed: the first test's cadence on that session is left on
    assert bench.looks.calls == [(world.project, own.id, True)]


async def tstr_open_own(
    maker: Maker, bench: TstrBench, world: TstrWorld, *, model: str = MODEL
) -> BenchSessionOut:
    """The member's own session on the world, as a scene turn's `bench.start_session` opens it."""
    async with maker() as db:
        user = await db.get(User, world.member)
        assert user is not None
        actor = BenchActor(project_id=world.project, team_id=world.team, user=user, via="sol")
        body = BenchSessionIn.model_validate(
            {"mode": "sim", "config": {"provider": PROVIDER, "world": WORLD, "model": model}}
        )
        started = await open_bench_session(bench.deps, db, actor, body)
        await db.commit()
        return started.record


async def test_a_failure_after_the_open_undoes_only_what_this_start_opened(
    maker: Maker,
    bench: TstrBench,
    ledger: SessionsLedger,
    world: TstrWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await tstr_owned_world(ledger, world, world.member)
    entry_id = await tstr_save(maker, world, tstr_spec([world.arm]))
    # on ANOTHER model of the world: the start cannot attach to it and opens a second session
    own = await tstr_open_own(maker, bench, world, model="other")

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the store failed")

    monkeypatch.setattr(sim_test_runner, "mark_running", broken)
    with pytest.raises(RuntimeError):
        await tstr_start(maker, bench, ledger, world, entry_id)
    [opened] = [s for s in bench.manager.list(world.project) if s.id != own.id]
    assert opened.status == "ended"
    assert bench.manager.get(world.project, own.id).status == "active"
    assert bench.recorder.stopped == [{"run_id": bench.recorder.started[0]["run_id"]}]
    assert bench.looks.calls == []  # the mark was never stored, so the cadence was never armed
    assert (await tstr_stored(maker, world, entry_id)).running is None
