"""SOLUSDEV-330 P1-12: the one service that starts and stops a recording
(docs/api/bench-runs.md, "Recording" and "Model calls on a run").

`POST /bench/runs`, `POST /bench/runs/{id}/stop` and SOL's `bench.record` all go through
`start_recording` and `stop_recording`, so a recording starts, is refused and is saved the same
way whoever asked. Stage A: one robot session records as the routes recorded it. Stage B: a lone
part, several sessions in one run, the subject rules, who may record and stop, the findings of
every session and the model-call ledger.

The bench here is real but small: a session manager over an in-memory telemetry plumbing, and a
capture manager over the test database and the app's artifact store. Sessions are started on the
manager directly and judge nothing (`evaluate=False`). Each service call runs in its own database
session under the caller's read scope, as a request or a tool call does.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fixtures.fake_arm import DEVICE_REF, FakeArm
from httpx import AsyncClient
from solus_api.core.errors import APIError
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.packet import TelemetryPacket
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.graph.telemetry import IngestedPacket, TelemetryPlumbing
from solus_api.hardware.config import part_ref
from solus_api.livebench.bench_subject_types import BenchActor, BenchDeps, BenchSubject
from solus_api.livebench.runs import store
from solus_api.livebench.runs.capture import Capture, RunCaptureManager, findings_during
from solus_api.livebench.runs.models import RunManifest, RunSubject, RunSummary, SimRunInfo
from solus_api.livebench.runs.run_recording_service import start_recording, stop_recording
from solus_api.livebench.sessions import BenchSessionOut, SessionManager
from solus_api.models import DataEvent, GraphEntity, User, utcnow
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_bench_router import TapConn
from test_hardware_router import _hw_project
from test_in_graph import _Team, _team
from test_run_subject import _arm, _attrs, _hide, _lone_part
from test_runs_findings import _observed

_RRS_TTL = 3600
_RRS_LONE_REF = "usb:LONE-BOARD-0001"
_RRS_OTHER_REF = "usb:LONE-BOARD-0002"


class _RrsResolver:
    """Device id to part, as the test names them: what the session's packets resolve to."""

    def __init__(self) -> None:
        self.known: dict[str, uuid.UUID] = {}

    async def resolve(
        self, project_id: uuid.UUID, device_id: str, *, source: str | None = None
    ) -> uuid.UUID | None:
        return self.known.get(device_id)


@dataclass
class _RrsRig:
    """One API process's bench for one team's project: Alice (the onboarder) and Bob."""

    team: _Team
    alice: User
    bob: User
    settings: Any
    maker: async_sessionmaker[AsyncSession]
    manager: SessionManager
    captures: RunCaptureManager
    resolver: _RrsResolver
    conns: dict[uuid.UUID, TapConn] = field(default_factory=dict)

    @property
    def project(self) -> uuid.UUID:
        return self.team.project_id

    @property
    def deps(self) -> BenchDeps:
        return BenchDeps(
            local=None,
            settings=self.settings,
            manager=self.manager,
            captures=self.captures,
            artifacts=self.captures.artifacts,
            hub=None,
        )

    def actor(self, user: User | None = None) -> BenchActor:
        return BenchActor(
            project_id=self.project,
            team_id=uuid.UUID(self.team.team),
            user=user or self.alice,
            via="bench",
        )

    async def start(
        self,
        session_ids: Sequence[uuid.UUID],
        name: str = "Sweep",
        *,
        actor: BenchActor | None = None,
        deps: BenchDeps | None = None,
        **options: Any,
    ) -> store.RunRead:
        """`start_recording` as a request runs it: its own session, the caller's read scope."""
        who = actor or self.actor()
        async with self.maker() as fresh:
            with bind_scope(GraphReadScope(who.project_id, viewer_id=who.user.id)):
                return await start_recording(
                    deps or self.deps, fresh, who, session_ids, name, **options
                )

    async def stop(
        self, *, actor: BenchActor | None = None, deps: BenchDeps | None = None, **named: Any
    ) -> store.RunRead:
        """`stop_recording` as a request runs it, with the commit the caller owes."""
        who = actor or self.actor()
        async with self.maker() as fresh:
            with bind_scope(GraphReadScope(who.project_id, viewer_id=who.user.id)):
                read = await stop_recording(deps or self.deps, fresh, who, **named)
            await fresh.commit()
            return read


@pytest.fixture
async def rig(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    engine: AsyncEngine,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    tmp_path: Path,
) -> AsyncIterator[_RrsRig]:
    team = await _team(client, alice_headers, bob_headers)
    alice = await db.get(User, team.alice_id)
    bob = await db.get(User, uuid.UUID(team.bob["id"]))
    assert alice is not None and bob is not None
    alice.data_collection_consent = True
    await db.commit()
    resolver = _RrsResolver()
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), resolver)
    manager = SessionManager(plumbing, max_active_per_project=8)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    # P4: the rig's own spool, never the shared default another process may be sweeping
    spool = tmp_path / "spool"
    captures = RunCaptureManager(maker, app.state.artifact_store, manager, spool_dir=spool)
    plumbing.capture_sink = captures.ingest
    made = _RrsRig(team, alice, bob, app.state.settings, maker, manager, captures, resolver)
    try:
        yield made
    finally:
        await captures.aclose()
        await manager.aclose_all()


async def _session(
    rig: _RrsRig,
    subject: BenchSubject | None,
    *,
    owner: User | None = None,
    provider: str = "robot",
    device: dict[str, Any] | None = None,
) -> BenchSessionOut:
    """An active real session on the rig's manager, started as the session service starts one."""
    conn = TapConn()

    async def opener() -> TapConn:
        return conn

    record = await rig.manager.start(
        rig.project,
        mode="real",
        provider=provider,
        label="a session",
        open_conn=opener,
        device=device,
        robot_entity_id=subject.root_id if subject is not None else None,
        owner_user_id=(owner or rig.alice).id,
        evaluate=False,
        subject=subject,
        started_via="bench",
    )
    rig.conns[record.id] = conn
    return record


async def _robot_session(rig: _RrsRig, arm: FakeArm) -> BenchSessionOut:
    subject = BenchSubject(kind="robot", root_id=arm.robot, name="Fake arm")
    return await _session(rig, subject, device={"device_ref": DEVICE_REF})


async def _stream(
    rig: _RrsRig, session_id: uuid.UUID, device_id: str, part: uuid.UUID | None, **values: float
) -> TelemetryPacket:
    """One packet through the session's tap; `part` is what its device resolves to from now."""
    if part is not None:
        rig.resolver.known[device_id] = part
    packet = TelemetryPacket(
        device_id=device_id,
        timestamp=utcnow(),
        values=values,
        units=dict.fromkeys(values, "deg"),
    )
    await rig.conns[session_id].tap(packet)
    return packet


async def _part_session(
    rig: _RrsRig, part: GraphEntity, *, owner: User | None = None
) -> BenchSessionOut:
    """A lone part's session that has resolved its part (one packet streamed)."""
    subject = BenchSubject(kind="part", root_id=part.id, name=part.name)
    bench = await _session(rig, subject, owner=owner, provider="hardware")
    assert part.external_ref is not None
    await _stream(rig, bench.id, part.external_ref, part.id, **{"board.position": 0.0})
    return rig.manager.get(rig.project, bench.id)


async def _refusal(call: Any) -> tuple[int, str]:
    with pytest.raises(APIError) as caught:
        await call
    return caught.value.status_code, caught.value.code


async def _lost_run(db: AsyncSession, rig: _RrsRig, robot: uuid.UUID) -> RunSummary:
    """A run whose record says `running` and whose capture is gone (the API restarted)."""
    info = RunSummary(
        id=uuid.uuid4(),
        robot_id=robot,
        name="Lost process",
        origin="live",
        status="running",
        started_at=utcnow(),
    )
    record = store.new_record(rig.project, info, rig.alice.id)
    db.add(record)
    await db.flush()
    manifest = RunManifest(robot_id=robot, started_at=info.started_at)
    await store.save(db, rig.captures.artifacts, record, info, manifest, rig.alice.id, final=False)
    return info


async def _loaded(db: AsyncSession, rig: _RrsRig, run_id: uuid.UUID) -> RunManifest:
    """The run's stored manifest, read fresh."""
    record = await db.get(GraphEntity, run_id, populate_existing=True)
    assert record is not None
    return await store.load(db, rig.captures.artifacts, record, rig.alice.id, _RRS_TTL)


async def _events(db: AsyncSession, rig: _RrsRig, event_type: str) -> list[dict[str, Any]]:
    rows = await db.scalars(
        select(DataEvent).where(
            DataEvent.project_id == rig.project, DataEvent.event_type == event_type
        )
    )
    return [row.payload for row in rows]


# ═══════════════════════════════════════════════════════════════════════════════════════
# Stage A: the routes' start and stop, behind one service
# ═══════════════════════════════════════════════════════════════════════════════════════


async def test_a_robot_session_records_and_stops_as_the_routes_did(
    rig: _RrsRig, db: AsyncSession
) -> None:
    arm = await _arm(db, rig.project)
    bench = await _robot_session(rig, arm)

    started = await rig.start([bench.id], robot_id=arm.robot)

    assert isinstance(started, store.RunRead)
    assert (started.robot_id, started.session_id, started.name) == (arm.robot, bench.id, "Sweep")
    assert (started.origin, started.status, started.packet_count) == ("live", "running", 0)
    assert (started.baseline, started.pinned, started.ended_at, started.artifact_id) == (
        False,
        False,
        None,
        None,
    )
    assert rig.captures.contains(started.id)
    attrs = await _attrs(db, started.id)
    assert attrs["summary"]["status"] == "running" and attrs["checkpoint_id"]
    assert attrs["created_by"] == str(rig.alice.id)

    kept = await _stream(
        rig, bench.id, part_ref(DEVICE_REF, "1"), arm.parts[0], **{"servo1.position": 4.0}
    )
    part = arm.parts[0]  # another session's packet, then another project's
    rig.captures.ingest(IngestedPacket(rig.project, uuid.uuid4(), kept, None, part, None))
    rig.captures.ingest(IngestedPacket(uuid.uuid4(), bench.id, kept, None, part, None))
    stopped = await rig.stop(run_id=started.id)
    again = await rig.stop(run_id=started.id)

    assert (stopped.id, stopped.status, stopped.packet_count) == (started.id, "completed", 1)
    assert stopped.artifact_id is not None and stopped.ended_at is not None
    assert not rig.captures.contains(started.id)
    assert again.model_dump(mode="json") == stopped.model_dump(mode="json")  # idempotent
    manifest = await _loaded(db, rig, started.id)
    assert [packet.values for packet in manifest.packets] == [{"servo1.position": 4.0}]
    assert manifest.snapshots and manifest.robot_id == arm.robot
    assert (await _attrs(db, started.id))["summary"]["artifact_id"] == str(stopped.artifact_id)


async def test_a_start_is_refused_as_the_route_refused_it(rig: _RrsRig, db: AsyncSession) -> None:
    arm = await _arm(db, rig.project)
    ended = await _robot_session(rig, arm)
    await rig.manager.stop(rig.project, ended.id)

    unknown = await _refusal(rig.start([uuid.uuid4()], robot_id=arm.robot))
    inactive = await _refusal(rig.start([ended.id], robot_id=arm.robot))

    assert unknown == (404, "not_found")
    assert inactive == (409, "session_inactive")
    assert rig.captures.active == {}


async def test_four_active_runs_of_a_project_or_sixty_four_captures_are_the_run_limit(
    rig: _RrsRig, db: AsyncSession
) -> None:
    arm = await _arm(db, rig.project)
    bench = await _robot_session(rig, arm)
    lost = [await _lost_run(db, rig, arm.robot) for _ in range(4)]
    await db.commit()
    manifest = RunManifest(robot_id=arm.robot, started_at=utcnow())

    try:
        # four records say `running` but nothing captures them: they hold no slot
        fifth = await rig.start([bench.id], "Fifth", robot_id=arm.robot)
        assert fifth.status == "running"
        await rig.stop(run_id=fifth.id)
        for info in lost:
            rig.captures.active[info.id] = Capture(rig.project, rig.alice.id, info, manifest, 100)
        assert await _refusal(rig.start([bench.id], robot_id=arm.robot)) == (409, "run_limit")
        rig.captures.active.clear()
        elsewhere = uuid.uuid4()
        for info in [lost[0].model_copy(update={"id": uuid.uuid4()}) for _ in range(64)]:
            rig.captures.active[info.id] = Capture(elsewhere, rig.alice.id, info, manifest, 100)
        assert await _refusal(rig.start([bench.id], robot_id=arm.robot)) == (409, "run_limit")
    finally:
        rig.captures.active.clear()


async def test_stopping_a_run_whose_capture_was_lost_marks_it_interrupted(
    rig: _RrsRig, db: AsyncSession
) -> None:
    arm = await _arm(db, rig.project)
    info = await _lost_run(db, rig, arm.robot)
    await db.commit()

    stopped = await rig.stop(run_id=info.id)
    again = await rig.stop(run_id=info.id)
    unknown = await _refusal(rig.stop(run_id=uuid.uuid4()))

    assert (stopped.status, stopped.packet_count) == ("interrupted", 0)
    assert stopped.artifact_id is not None and stopped.ended_at is not None
    assert again.model_dump(mode="json") == stopped.model_dump(mode="json")
    assert unknown == (404, "not_found")
    # the stop that closed it says so once; the repeat stopped nothing
    assert await _events(db, rig, "bench.run_stopped") == [
        {"run_id": str(info.id), "status": "interrupted"}
    ]


async def test_another_teams_project_never_records_or_stops_this_ones(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, bob_headers: dict[str, str]
) -> None:
    arm = await _arm(db, rig.project)
    bench = await _robot_session(rig, arm)
    started = await rig.start([bench.id], "Mine", robot_id=arm.robot)
    theirs = replace(
        rig.actor(rig.bob), project_id=uuid.UUID((await _hw_project(client, bob_headers))[0])
    )

    start = await _refusal(rig.start([bench.id], "Theirs", actor=theirs, robot_id=arm.robot))
    stop = await _refusal(rig.stop(actor=theirs, run_id=started.id))
    by_session = await _refusal(rig.stop(actor=theirs, session_id=bench.id))

    assert (start, stop, by_session) == ((404, "not_found"),) * 3
    assert rig.captures.contains(started.id)
    assert (await _attrs(db, started.id))["summary"]["status"] == "running"


async def test_an_api_with_no_capture_manager_refuses_to_record(rig: _RrsRig) -> None:
    bare = replace(rig.deps, captures=None)

    start = await _refusal(rig.start([uuid.uuid4()], deps=bare, robot_id=uuid.uuid4()))
    stop = await _refusal(rig.stop(deps=bare, run_id=uuid.uuid4()))

    assert (start, stop) == ((503, "source_unavailable"), (503, "source_unavailable"))


# ═══════════════════════════════════════════════════════════════════════════════════════
# Stage B: a lone part, several sessions, the subject rules, who may record
# ═══════════════════════════════════════════════════════════════════════════════════════


async def test_a_lone_part_session_records_and_stops(rig: _RrsRig, db: AsyncSession) -> None:
    part = await _lone_part(db, rig.project, ref=_RRS_LONE_REF)
    bench = await _part_session(rig, part)

    started = await rig.start([bench.id], "Board")

    of_the_part = RunSubject(kind="part", root_id=part.id, part_ids=[part.id])
    assert (started.subject, started.robot_id) == (of_the_part, None)
    assert (started.session_ids, started.session_id) == ([bench.id], bench.id)
    attrs = await _attrs(db, started.id)
    assert (attrs["subject_ids"], attrs["subject_roots"], attrs["subject_key"]) == (
        [str(part.id)],
        [str(part.id)],
        str(part.id),
    )
    for value in (1.0, 2.0):
        await _stream(rig, bench.id, _RRS_LONE_REF, None, **{"board.position": value})
    stopped = await rig.stop(run_id=started.id)

    assert (stopped.status, stopped.packet_count, stopped.robot_id) == ("completed", 2, None)
    assert stopped.subject == of_the_part
    manifest = await _loaded(db, rig, started.id)
    assert (manifest.subject, manifest.robot_id) == (of_the_part, None)
    assert [evidence.entity_id for evidence in manifest.parts] == [part.id]
    assert [packet.values["board.position"] for packet in manifest.packets] == [1.0, 2.0]


async def test_a_robot_session_with_no_robot_named_records_the_robot_and_its_parts(
    rig: _RrsRig, db: AsyncSession
) -> None:
    arm = await _arm(db, rig.project)
    bench = await _robot_session(rig, arm)

    started = await rig.start([bench.id])

    assert started.subject == RunSubject(kind="robot", root_id=arm.robot, part_ids=list(arm.parts))
    assert (started.robot_id, started.session_ids) == (arm.robot, [bench.id])
    attrs = await _attrs(db, started.id)
    assert attrs["subject_key"] == str(arm.robot)
    assert set(attrs["subject_ids"]) == {str(arm.robot), *(str(part) for part in arm.parts)}
    assert (await _loaded(db, rig, started.id)).subject == started.subject


async def test_two_sessions_in_one_call_are_one_run_interrupted_only_when_both_ended(
    rig: _RrsRig, db: AsyncSession
) -> None:
    left = await _lone_part(db, rig.project, "left board", _RRS_LONE_REF)
    right = await _lone_part(db, rig.project, "right board", _RRS_OTHER_REF)
    first, second = await _part_session(rig, left), await _part_session(rig, right)
    rig.captures.interval = 0.02

    started = await rig.start([first.id, second.id], "Both")

    both = sorted([left.id, right.id])
    assert (started.session_ids, started.session_id) == ([first.id, second.id], first.id)
    assert started.subject == RunSubject(kind="parts", part_ids=both)
    attrs = await _attrs(db, started.id)
    assert attrs["subject_roots"] == [str(part) for part in both]  # each part is its own root
    assert len(attrs["subject_key"]) == 64 and attrs["subject_ids"] == attrs["subject_roots"]
    capture = rig.captures.active[started.id]
    assert capture.session_ids == frozenset({first.id, second.id})
    await _stream(rig, first.id, _RRS_LONE_REF, None, **{"board.position": 1.0})
    await _stream(rig, second.id, _RRS_OTHER_REF, None, **{"board.position": 2.0})
    assert sorted(packet.device_id for packet in capture.sample.packets()) == [
        _RRS_LONE_REF,
        _RRS_OTHER_REF,
    ]

    await rig.manager.stop(rig.project, first.id)
    await asyncio.sleep(0.25)  # several checkpoints pass with one session still streaming
    assert rig.captures.contains(started.id) and capture.info.status == "running"
    await rig.manager.stop(rig.project, second.id)
    assert capture.task is not None
    await asyncio.wait_for(capture.task, timeout=10)  # the checkpoint that files the run
    assert not rig.captures.contains(started.id)

    summary = (await _attrs(db, started.id))["summary"]
    assert (summary["status"], summary["packet_count"]) == ("interrupted", 2)
    assert summary["artifact_id"] is not None


async def test_a_robot_id_that_is_not_the_sessions_root_is_a_subject_mismatch(
    rig: _RrsRig, db: AsyncSession
) -> None:
    arm = await _arm(db, rig.project)
    part = await _lone_part(db, rig.project, ref=_RRS_LONE_REF)
    robot_bench = await _robot_session(rig, arm)
    part_bench = await _part_session(rig, part)
    picked = BenchSubject(kind="parts", root_id=arm.robot, name="Fake arm", part_ids=[arm.parts[0]])
    picked_bench = await _session(rig, picked, provider="parts", device={"device_ref": DEVICE_REF})
    await _stream(rig, picked_bench.id, part_ref(DEVICE_REF, "1"), arm.parts[0], x=1.0)

    wrong_robot = await _refusal(rig.start([robot_bench.id], robot_id=uuid.uuid4()))
    wrong_part = await _refusal(rig.start([part_bench.id], robot_id=arm.robot))
    two_roots = await _refusal(rig.start([robot_bench.id, part_bench.id], robot_id=arm.robot))

    assert (wrong_robot, wrong_part, two_roots) == ((422, "subject_mismatch"),) * 3
    assert rig.captures.active == {}
    # the root itself is accepted, whatever the sessions are of: the picked parts stay the subject
    of_parts = await rig.start([picked_bench.id], robot_id=arm.robot)
    assert of_parts.subject == RunSubject(kind="parts", root_id=arm.robot, part_ids=[arm.parts[0]])
    assert of_parts.robot_id is None


async def test_rootless_sessions_with_a_robot_id_leave_it_to_the_snapshots_identity_check(
    rig: _RrsRig, db: AsyncSession
) -> None:
    arm = await _arm(db, rig.project)
    raw = await _session(rig, None, provider="serial", device={"device_ref": DEVICE_REF})
    stray = await _session(rig, None, provider="serial", device={"device_ref": "usb:ELSEWHERE"})

    refused = await _refusal(rig.start([stray.id], robot_id=arm.robot))
    started = await rig.start([raw.id], robot_id=arm.robot)

    assert refused == (404, "not_found")
    assert (started.robot_id, started.subject and started.subject.kind) == (arm.robot, "robot")
    assert started.session_ids == [raw.id]


async def test_nothing_resolved_an_already_recorded_session_and_five_sessions_are_refused(
    rig: _RrsRig, db: AsyncSession
) -> None:
    part = await _lone_part(db, rig.project, ref=_RRS_LONE_REF)
    raw = await _session(rig, None, provider="serial")
    bench = await _part_session(rig, part)
    running = await rig.start([bench.id])

    assert await _refusal(rig.start([raw.id])) == (409, "nothing_to_record")
    with pytest.raises(APIError) as again:
        await rig.start([bench.id, raw.id], "Again")
    assert (again.value.status_code, again.value.code) == (409, "already_recording")
    assert again.value.details == [{"run_id": str(running.id)}]
    five = [uuid.uuid4() for _ in range(5)]
    assert await _refusal(rig.start(five)) == (422, "validation_error")
    assert await _refusal(rig.start([])) == (422, "validation_error")
    assert list(rig.captures.active) == [running.id]
    # a refused start emits nothing; the one that started says so once
    assert await _events(db, rig, "bench.run_started") == [
        {"run_id": str(running.id), "session_ids": [str(bench.id)], "subject_kind": "part"}
    ]


async def test_a_teammate_never_records_stops_or_reads_a_run_of_hidden_hardware(
    rig: _RrsRig, db: AsyncSession
) -> None:
    part = await _lone_part(db, rig.project, ref=_RRS_LONE_REF)
    await _hide(db, rig.alice.id, part.id)
    bench = await _part_session(rig, part)
    raw = await _session(rig, None, provider="serial")  # names nothing: its opener's alone
    as_bob = rig.actor(rig.bob)

    hidden_part = await _refusal(rig.start([bench.id], actor=as_bob))
    raw_device = await _refusal(rig.start([raw.id], actor=as_bob, robot_id=part.id))
    started = await rig.start([bench.id])
    stop = await _refusal(rig.stop(actor=as_bob, run_id=started.id))
    stop_by_session = await _refusal(rig.stop(actor=as_bob, session_id=bench.id))
    with bind_scope(GraphReadScope(rig.project, viewer_id=rig.bob.id)):
        read = await _refusal(store.record(db, rig.project, started.id))

    assert (hidden_part, raw_device, stop, stop_by_session, read) == ((404, "not_found"),) * 5
    assert rig.captures.contains(started.id)
    assert (await _attrs(db, started.id))["summary"]["status"] == "running"
    assert await _events(db, rig, "bench.run_stopped") == []
    assert (await rig.stop(session_id=bench.id)).status == "completed"  # its owner stops it


async def test_a_run_is_stopped_by_one_of_its_sessions(rig: _RrsRig, db: AsyncSession) -> None:
    part = await _lone_part(db, rig.project, ref=_RRS_LONE_REF)
    bench = await _part_session(rig, part)
    idle = await _session(rig, None, provider="serial")
    started = await rig.start([bench.id])

    assert await _refusal(rig.stop(session_id=idle.id)) == (404, "not_found")
    stopped = await rig.stop(session_id=bench.id)
    gone = await _refusal(rig.stop(session_id=bench.id))  # no running run names it any more

    assert (stopped.id, stopped.status) == (started.id, "completed")
    assert gone == (404, "not_found")
    unclear: list[dict[str, Any]] = [{}, {"run_id": started.id, "session_id": bench.id}]
    for named in unclear:
        with pytest.raises(ValueError, match="exactly one"):
            await rig.stop(**named)
    assert await _events(db, rig, "bench.run_started") == [
        {"run_id": str(started.id), "session_ids": [str(bench.id)], "subject_kind": "part"}
    ]
    assert await _events(db, rig, "bench.run_stopped") == [
        {"run_id": str(started.id), "status": "completed"}
    ]


async def test_a_recording_takes_the_origin_and_the_simulator_it_is_told(
    rig: _RrsRig, db: AsyncSession
) -> None:
    part = await _lone_part(db, rig.project, ref=_RRS_LONE_REF)
    bench = await _part_session(rig, part)

    started = await rig.start([bench.id], origin="sim", sim=SimRunInfo(provider="scripted"))

    assert started.origin == "sim"
    stored = (await _loaded(db, rig, started.id)).sim
    assert stored is not None and stored.provider == "scripted"


# ═══════════════════════════════════════════════════════════════════════════════════════
# Stage B: the capture — its sessions, the findings of each, the model-call ledger
# ═══════════════════════════════════════════════════════════════════════════════════════


def test_a_capture_still_takes_five_positional_arguments_and_follows_its_summary() -> None:
    first, second = uuid.uuid4(), uuid.uuid4()
    info = RunSummary(
        id=uuid.uuid4(),
        robot_id=uuid.uuid4(),
        session_id=first,
        name="Positional",
        origin="live",
        status="running",
        started_at=utcnow(),
    )
    manifest = RunManifest(robot_id=info.robot_id, started_at=info.started_at)

    capture = Capture(uuid.uuid4(), uuid.uuid4(), info, manifest, 100)

    assert (capture.session_ids, capture.calls_at_start) == (frozenset({first}), {})
    info.session_ids = [second, first]
    assert capture.session_ids == frozenset({first, second})
    capture.info = info.model_copy(update={"session_ids": [], "session_id": None})
    assert capture.session_ids == frozenset()


async def test_findings_during_collects_every_session_of_the_run_for_a_part_root(
    rig: _RrsRig, db: AsyncSession
) -> None:
    part = await _lone_part(db, rig.project, ref=_RRS_LONE_REF)
    other = await _lone_part(db, rig.project, "another board", _RRS_OTHER_REF)
    first, second, elsewhere = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    started = utcnow()
    by_first = await _observed(db, rig.project, part, first, "sensor_frozen")
    by_second = await _observed(db, rig.project, part, second, "stream_gap")
    await _observed(db, rig.project, part, elsewhere, "stream_gap")  # a session not in the run
    off_subject = await _observed(db, rig.project, other, first, "stream_gap")
    await db.commit()

    def summary(subject: RunSubject, *sessions: uuid.UUID) -> RunSummary:
        return RunSummary(
            id=uuid.uuid4(),
            subject=subject,
            session_ids=list(sessions),
            name="Findings",
            origin="live",
            status="running",
            started_at=started,
        )

    of_part = RunSubject(kind="part", root_id=part.id, part_ids=[part.id])
    found = await findings_during(db, rig.project, summary(of_part, first, second))
    one = await findings_during(db, rig.project, summary(of_part, second))
    none = await findings_during(db, rig.project, summary(of_part))
    rootless = RunSubject(kind="parts", part_ids=[part.id, other.id])
    across = await findings_during(db, rig.project, summary(rootless, first, second))

    # read per root: a finding on a part outside the subject is never paged in
    assert {item.finding_id for item in found} == {by_first.id, by_second.id}
    assert [item.finding_id for item in one] == [by_second.id]
    assert none == []
    assert {item.finding_id for item in across} == {by_first.id, by_second.id, off_subject.id}
    assert len(across) == 3  # each finding once


async def test_the_final_save_carries_the_model_calls_made_while_the_recording_ran(
    rig: _RrsRig, db: AsyncSession
) -> None:
    left = await _lone_part(db, rig.project, "left board", _RRS_LONE_REF)
    right = await _lone_part(db, rig.project, "right board", _RRS_OTHER_REF)
    first, second = await _part_session(rig, left), await _part_session(rig, right)
    for _ in range(2):  # made before the recording began: never on the run
        rig.manager.note_model_call(rig.project, first.id, "narrator")

    alone = await rig.start([first.id], "One session")
    rig.manager.note_model_call(rig.project, first.id, "narrator")
    await rig.stop(run_id=alone.id)
    assert (await _attrs(db, alone.id))["model_calls"] == {"narrator": 1}

    both = await rig.start([first.id, second.id], "Two sessions")
    assert rig.captures.active[both.id].calls_at_start == {first.id: {"narrator": 3}, second.id: {}}
    assert "model_calls" not in await _attrs(db, both.id)
    rig.manager.note_model_call(rig.project, first.id, "narrator")
    for kind in ("narrator", "narrator", "notice"):
        rig.manager.note_model_call(rig.project, second.id, kind)
    # a session the manager no longer knows counts nothing
    rig.captures.active[both.id].calls_at_start[uuid.uuid4()] = {"narrator": 0}
    await rig.stop(run_id=both.id)

    assert (await _attrs(db, both.id))["model_calls"] == {"narrator": 3, "notice": 1}


async def test_a_model_made_run_narration_counts_one_summary_call_on_the_run(
    rig: _RrsRig,
    db: AsyncSession,
    app: FastAPI,
    client: AsyncClient,
    alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    part = await _lone_part(db, rig.project, ref=_RRS_LONE_REF)
    bench = await _part_session(rig, part)
    run = await rig.start([bench.id], "Narrated")
    await rig.stop(run_id=run.id)
    url = rig.team.url("bench", "runs", str(run.id))
    replies = ['{"blocks": {}}', "not a JSON object"]

    async def complete(query: str, **kwargs: Any) -> Any:
        return SimpleNamespace(text=replies.pop(0))

    monkeypatch.setattr(app.state.write_ups, "complete", complete)

    model_made = await client.post(f"{url}/narrate", headers=alice_headers)
    fallback = await client.post(f"{url}/narrate", headers=alice_headers)

    assert (model_made.status_code, fallback.status_code) == (200, 200)
    assert model_made.json()["data"]["write_up"]["model_made"] is False  # no line of its own
    assert fallback.json()["data"]["stored"] is False
    # P4 6.B11: every reply that came back was billed, parsed or not
    assert (await _attrs(db, run.id))["model_calls"] == {"summary": 2}
    read_back = await client.get(url, headers=alice_headers)
    assert read_back.status_code == 200, read_back.text
    assert (await _attrs(db, run.id))["model_calls"] == {"summary": 2}
