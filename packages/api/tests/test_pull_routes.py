"""SOLUSDEV-330 P10-20 (P10 spec 1.13 R1 to R4, 1.12 "Leftovers", 1.15, 1.16): the leftovers read
and the pull, cancel and delete of a run's robot copy, each status and code.

No ssh is spawned: the gate (`ssh_hosts.target`) is a fake that admits the member who connected a
computer, and `RobotPulls`' control and client seams are fakes, or the P10-10 peer in `pull` mode
for the tests that need the robot's side (the cancel keeps the robot's copy, the delete removes
it). Who may call each route is `test_pull_routes_access.py`."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
import test_link_connection as tlc
from fastapi import FastAPI
from httpx import AsyncClient, Response
from robot_link_peer import PEER_NONCE, PEER_RUN, PEER_SHA, RobotLinkPeer, default_peer_script
from solus_api.connectors.live import LiveStatus
from solus_api.core.errors import APIError
from solus_api.graph.packet import MAX_SAFE_INT
from solus_api.graph.read_scope import GraphReadScope, bind_scope, visibility_attrs
from solus_api.hardware import ssh_hosts
from solus_api.livebench.robot_link import link_recording as lr
from solus_api.livebench.robot_link import link_types as lt
from solus_api.livebench.robot_link import pull_client as pc
from solus_api.livebench.robot_link import pull_filing as pf
from solus_api.livebench.robot_link.link_control import LinkControl
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import RunSubject, RunSummary
from solus_api.livebench.sessions import SessionNotFoundError
from solus_api.models import DataEvent, User
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_in_graph import _Team, _team
from test_link_recording import _tlr_real_link

WAIT_S = 30.0
T0 = datetime(2026, 11, 24, 9, 0, tzinfo=UTC)
BRAIN, OTHER_BRAIN = uuid.UUID(int=0xB1), uuid.UUID(int=0xB2)
SESSION, PART = uuid.UUID(int=0x5E55), uuid.UUID(int=0xA1)


class TprSpawnError(Exception):
    """The streamer could not be launched; `outcome` as onboarding's runner words it."""

    def __init__(self, outcome: str) -> None:
        super().__init__(outcome)
        self.outcome = outcome


class TprPull:
    """A pull client that runs until it is cancelled or the test finishes it."""

    def __init__(self) -> None:
        self.stop, self.end = asyncio.Event(), "done"

    async def run(self) -> pc.PullResult:
        await asyncio.wait_for(self.stop.wait(), WAIT_S)
        return pc.PullResult(0, 1, 0, 9, self.end)  # type: ignore[arg-type]

    def cancel(self) -> None:
        self.end = "cancelled"
        self.stop.set()


class TprFiling:
    """`PullFiling` as `RobotPulls` uses it; `hold` keeps a segment's filing until set."""

    def __init__(self) -> None:
        self.states: list[str] = []
        self.hold: asyncio.Event | None = None
        self.filing = asyncio.Event()

    async def write_state(self, target: Any, robot: rt.RobotPullOut, *, changed: bool) -> None:
        self.states.append(robot.state)

    async def file(self, target: Any, pulled: Any, confirm: Any, robot_at: Any) -> Any:
        self.filing.set()
        if self.hold is not None:
            await asyncio.wait_for(self.hold.wait(), WAIT_S)
        return robot_at(0, 0)

    def forget(self, run_id: uuid.UUID) -> None:
        return None


@dataclass
class TprLink:
    """A robot link as R1 reads it: live or not, its brain and its hello's leftovers."""

    brain_id: uuid.UUID
    leftovers: list[lt.HelloLeftover]
    live: bool = True
    robot_link: ClassVar[bool] = True

    def __post_init__(self) -> None:
        self._setup = SimpleNamespace(brain_id=self.brain_id)
        hello = SimpleNamespace(leftovers=self.leftovers)
        self.transport = SimpleNamespace(control=SimpleNamespace(hello=hello))

    def status(self) -> LiveStatus:
        return LiveStatus.CONNECTED if self.live else LiveStatus.DISCONNECTED


@dataclass
class TprSessions:
    """The session manager as R1 reads it: one session, its owner and its connection."""

    project_id: uuid.UUID
    owner: uuid.UUID
    conn: Any = None

    def _held(self, project_id: uuid.UUID, session_id: uuid.UUID) -> None:
        if (project_id, session_id) != (self.project_id, SESSION):
            raise SessionNotFoundError(str(session_id))

    def owner_of(self, project_id: uuid.UUID, session_id: uuid.UUID) -> uuid.UUID:
        self._held(project_id, session_id)
        return self.owner

    def _find(self, project_id: uuid.UUID, session_id: uuid.UUID) -> Any:
        self._held(project_id, session_id)
        return SimpleNamespace(conn=self.conn)


class TprProcess:
    """The peer's pipes as the ssh process."""

    def __init__(self, peer: RobotLinkPeer, out: asyncio.StreamReader, inp: Any) -> None:
        self.peer, self.stdout, self.stdin = peer, out, inp

    async def wait(self) -> object:
        return await self.peer.wait_ended(WAIT_S)

    def kill_group(self) -> None:
        return None


@dataclass
class Rig:
    app: FastAPI
    client: AsyncClient
    team: _Team
    maker: async_sessionmaker[AsyncSession]
    pulls: lr.RobotPulls
    filing: TprFiling
    sessions: TprSessions
    spool: Path
    log: list[tuple[str, uuid.UUID | None]] = field(default_factory=list)
    clients: list[TprPull] = field(default_factory=list)
    failures: list[Exception] = field(default_factory=list)
    connected: dict[uuid.UUID, uuid.UUID] = field(default_factory=dict)  # brain -> connector
    make_control: Callable[[], Awaitable[Any]] | None = None
    real_client: bool = False

    def url(self, *parts: str) -> str:
        return self.team.url("bench", *parts)


@pytest.fixture
async def rig(
    app: FastAPI, client: AsyncClient, engine: AsyncEngine, db: AsyncSession,
    alice_headers: dict[str, str], bob_headers: dict[str, str], tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[Rig]:  # fmt: skip
    team = await _team(client, alice_headers, bob_headers)
    for user in await db.scalars(select(User)):
        user.data_collection_consent = True
    await db.commit()
    maker = async_sessionmaker(engine, expire_on_commit=False)
    spool, filing = tmp_path / "spool", TprFiling()
    spool.mkdir()
    holder: list[Rig] = []

    async def gate(*args: Any) -> tuple[dict[str, Any], str]:
        _db, _project_id, user_id, _local, brain_id = args
        holder[0].log.append(("gate", user_id))
        if holder[0].connected.get(brain_id) != user_id:
            raise APIError(404, "not_found", "Robot computer not found")
        return {"user": "robot", "host": "127.0.0.1"}, "SHA256:fp"

    async def control(local: Any, target: Any, fingerprint: str) -> Any:
        w = holder[0]
        if w.failures:
            raise w.failures.pop()
        w.log.append(("spawn", None))
        return await w.make_control() if w.make_control is not None else object()

    def pull_client(control: Any, **kw: Any) -> Any:
        if holder[0].real_client:
            return pc.RobotPull(control, **kw)
        holder[0].clients.append(TprPull())
        return holder[0].clients[-1]

    captures = SimpleNamespace(spool_dir=spool, active={})
    pulls = lr.RobotPulls(
        maker, object(), captures, object(), conversions=None, ttl_seconds=3600, filing=filing,
        seams=lr.PullSeams(control=control, client=pull_client), clock=lambda: 0.0,
    )  # fmt: skip
    sessions = TprSessions(team.project_id, team.alice_id)
    monkeypatch.setattr(ssh_hosts, "target", gate)
    monkeypatch.setattr(app.state, "robot_pulls", pulls)
    monkeypatch.setattr(app.state, "bench_sessions", sessions)
    monkeypatch.setattr(app.state, "bench_local", SimpleNamespace())
    holder.append(Rig(app, client, team, maker, pulls, filing, sessions, spool))
    holder[0].connected[BRAIN] = team.alice_id
    try:
        yield holder[0]
    finally:
        await pulls.aclose()


def tpr_copy(brain_id: uuid.UUID | None = BRAIN, state: str = "left") -> rt.RobotPullOut:
    return rt.RobotPullOut(
        brain_id=brain_id, state=state, bytes_done=0, bytes_total=0, segments_done=0,  # type: ignore[arg-type]
        segments_total=0, stopped_reason=None, filled_ms=0, filled_gaps=0, updated_at=T0,
    )  # fmt: skip


async def tpr_run(
    rig: Rig, recorder: uuid.UUID, *, robot: rt.RobotPullOut | None = None,
    run_id: uuid.UUID | None = None, only_for: uuid.UUID | None = None,
) -> uuid.UUID:  # fmt: skip
    """A finished run of a real session recorded by `recorder`, with `robot` as its stored copy."""
    run_id = run_id or uuid.uuid4()
    info = RunSummary(
        id=run_id, robot_id=None, subject=RunSubject(kind="parts", root_id=None, part_ids=[PART]),
        name="Run", origin="live", status="completed", started_at=T0,
        ended_at=T0 + timedelta(seconds=3), session_ids=[SESSION],
    )  # fmt: skip
    recording = rt.RunRecording(mode="full", robot=robot)
    async with rig.maker() as session:
        entity = run_store.new_record(
            rig.team.project_id, info, recorder, only_for=only_for, real=True
        )
        hidden = visibility_attrs(in_graph=False, onboarded_by=only_for) if only_for else {}
        stored = {run_store.RECORDING: recording.model_dump(mode="json"), **hidden}
        entity.attrs = {**entity.attrs, **stored}  # `save`'s flags of a one-member run
        session.add(entity)
        await session.commit()
    return run_id


def tpr_left(run_id: uuid.UUID, size: int = 1000, segments: int = 2) -> lt.HelloLeftover:
    return lt.HelloLeftover(
        run=run_id, bytes=size, segments=segments, complete=True, started_us=1_763_900_000_000_000
    )


def tpr_run_url(rig: Rig, run_id: uuid.UUID, *tail: str) -> str:
    return rig.url("runs", str(run_id), "robot-recording", *tail)


async def tpr_events(rig: Rig, event_type: str) -> list[dict[str, Any]]:
    async with rig.maker() as session:  # another session: the event was committed
        rows = await session.scalars(select(DataEvent).where(DataEvent.event_type == event_type))
        return [row.payload for row in rows]


def tpr_refused(resp: Response, status: int, code: str) -> None:
    assert resp.status_code == status, resp.text
    assert resp.json()["error"]["code"] == code


@asynccontextmanager
async def tpr_peer(rig: Rig) -> AsyncIterator[RobotLinkPeer]:
    """The scripted robot in `pull` mode holding `PEER_RUN` (3 segments) as the seam's control."""
    async with RobotLinkPeer(default_peer_script(mode="pull")) as peer:

        async def make() -> LinkControl:
            out, inp = await peer.laptop_streams()
            proc = TprProcess(peer, out, inp)
            return LinkControl(proc, nonce=PEER_NONCE, sha=PEER_SHA, mode="pull", grace_s=0.2)

        rig.make_control = make
        yield peer


# ── R1: the leftovers read ────────────────────────────────────────────────────────────────────
async def test_r1_names_only_the_caller_s_runs_and_counts_the_rest(
    rig: Rig, alice_headers: dict[str, str]
) -> None:
    mine = await tpr_run(rig, rig.team.alice_id)
    theirs = await tpr_run(rig, uuid.UUID(rig.team.bob["id"]))
    unknown = uuid.uuid4()  # a run of another project, or one deleted
    lefts = [tpr_left(mine, 700, 3), tpr_left(theirs, 200), tpr_left(unknown, 100)]
    rig.sessions.conn = SimpleNamespace(links=lambda: (TprLink(BRAIN, lefts),))

    resp = await rig.client.get(rig.url("sessions", str(SESSION), "robot-recordings"),
                                headers=alice_headers)  # fmt: skip

    assert resp.status_code == 200, resp.text
    body = resp.json()["data"]
    assert body["recordings"] == [{
        "brain_id": str(BRAIN), "run_id": str(mine), "started_at": "2025-11-23T12:13:20Z",
        "bytes": 700, "segments": 3, "complete": True, "state": "left",
    }]  # fmt: skip
    assert (body["others"], body["others_bytes"]) == (2, 300)
    assert str(theirs) not in resp.text and str(unknown) not in resp.text


async def test_r1_finds_the_link_when_it_is_the_session_s_connection(
    rig: Rig, alice_headers: dict[str, str]
) -> None:
    mine = await tpr_run(rig, rig.team.alice_id)
    rig.sessions.conn = TprLink(BRAIN, [tpr_left(mine)])

    resp = await rig.client.get(rig.url("sessions", str(SESSION), "robot-recordings"),
                                headers=alice_headers)  # fmt: skip

    assert resp.status_code == 200, resp.text
    assert [r["run_id"] for r in resp.json()["data"]["recordings"]] == [str(mine)]


async def test_r1_reads_a_real_link_s_hello_and_brain(
    rig: Rig, alice_headers: dict[str, str]
) -> None:
    """P10-13's connection over the scripted robot, which holds `PEER_RUN` (3 segments)."""
    await tpr_run(rig, rig.team.alice_id, run_id=PEER_RUN)
    rig.connected[tlc.BRAIN_ID] = rig.team.alice_id

    async def detach() -> None:
        return None

    async with _tlr_real_link(lambda conn: SimpleNamespace(aclose=detach), []) as w:
        await asyncio.wait_for(w.conn.start(), WAIT_S)
        rig.sessions.conn = SimpleNamespace(links=lambda: (w.conn,))
        resp = await rig.client.get(rig.url("sessions", str(SESSION), "robot-recordings"),
                                    headers=alice_headers)  # fmt: skip

    assert resp.status_code == 200, resp.text
    (row,) = resp.json()["data"]["recordings"]
    assert (row["brain_id"], row["run_id"], row["segments"]) == (
        str(tlc.BRAIN_ID),
        str(PEER_RUN),
        3,
    )


@pytest.mark.parametrize("conn", ["none", "plain", "ended", "brains_none"])
async def test_r1_without_a_live_link_is_409_no_robot_link(
    rig: Rig, alice_headers: dict[str, str], conn: str
) -> None:
    ended = TprLink(BRAIN, [], live=False)
    rig.sessions.conn = {
        "none": None, "plain": SimpleNamespace(), "ended": ended,
        "brains_none": SimpleNamespace(links=lambda: ()),
    }[conn]  # fmt: skip

    resp = await rig.client.get(rig.url("sessions", str(SESSION), "robot-recordings"),
                                headers=alice_headers)  # fmt: skip

    tpr_refused(resp, 409, "no_robot_link")


async def test_r1_is_404_for_an_unknown_session(rig: Rig, alice_headers: dict[str, str]) -> None:
    rig.sessions.conn = TprLink(BRAIN, [])
    resp = await rig.client.get(rig.url("sessions", str(uuid.uuid4()), "robot-recordings"),
                                headers=alice_headers)  # fmt: skip
    tpr_refused(resp, 404, "not_found")


async def test_r1_leaves_out_a_computer_the_caller_may_not_reach(
    rig: Rig, alice_headers: dict[str, str]
) -> None:
    """Owner-only where it names a robot computer: a brain the gate refuses is neither named nor
    counted."""
    mine, also = await tpr_run(rig, rig.team.alice_id), await tpr_run(rig, rig.team.alice_id)
    links = (TprLink(BRAIN, [tpr_left(mine)]), TprLink(OTHER_BRAIN, [tpr_left(also, 5000)]))
    rig.sessions.conn = SimpleNamespace(links=lambda: links)

    resp = await rig.client.get(rig.url("sessions", str(SESSION), "robot-recordings"),
                                headers=alice_headers)  # fmt: skip

    body = resp.json()["data"]
    assert [r["run_id"] for r in body["recordings"]] == [str(mine)]
    assert (body["others"], body["others_bytes"]) == (0, 0)


async def test_r1_marks_a_run_being_pulled_and_leaves_out_one_deleted(
    rig: Rig, alice_headers: dict[str, str]
) -> None:
    pulled = await tpr_run(rig, rig.team.alice_id, robot=tpr_copy())
    gone = await tpr_run(rig, rig.team.alice_id, robot=tpr_copy())
    rig.sessions.conn = TprLink(BRAIN, [tpr_left(pulled), tpr_left(gone)])
    async with tpr_peer(rig):
        rig.make_control = None
        deleted = await _tpr_delete_on_peer(rig, gone, alice_headers)
    assert deleted.status_code == 200, deleted.text
    assert (
        await rig.client.post(tpr_run_url(rig, pulled, "pull"), headers=alice_headers)
    ).status_code == 202

    resp = await rig.client.get(rig.url("sessions", str(SESSION), "robot-recordings"),
                                headers=alice_headers)  # fmt: skip

    rows = resp.json()["data"]["recordings"]
    assert [(r["run_id"], r["state"]) for r in rows] == [(str(pulled), "pulling")]
    assert resp.json()["data"]["others"] == 0


async def _tpr_delete_on_peer(rig: Rig, run_id: uuid.UUID, headers: dict[str, str]) -> Response:
    """R4 of `run_id` against a fake robot that answers `rec_deleted` (no ssh)."""

    class _Control:
        async def start(self) -> None:
            return None

        async def ask(self, line: Any, answer: Any, timeout: float = 0) -> Any:
            return lt.StreamerRecDeleted(op="rec_deleted", run=line.run, removed=2)

        async def aclose(self) -> None:
            return None

    async def make() -> Any:
        return _Control()

    rig.make_control = make
    try:
        return await rig.client.delete(tpr_run_url(rig, run_id), headers=headers)
    finally:
        rig.make_control = None


# ── R2: the pull ──────────────────────────────────────────────────────────────────────────────
async def test_r2_gates_the_caller_then_spawns_and_answers_202_pulling(
    rig: Rig, alice_headers: dict[str, str]
) -> None:
    run_id = await tpr_run(rig, rig.team.alice_id, robot=tpr_copy())

    resp = await rig.client.post(tpr_run_url(rig, run_id, "pull"), headers=alice_headers)

    assert resp.status_code == 202, resp.text
    assert resp.json()["data"] == {"state": "pulling"}
    assert rig.log == [("gate", rig.team.alice_id), ("spawn", None)]


async def test_r2_without_a_robot_copy_is_409_no_robot_recording(
    rig: Rig, alice_headers: dict[str, str]
) -> None:
    for robot in (None, tpr_copy(brain_id=None)):
        run_id = await tpr_run(rig, rig.team.alice_id, robot=robot)
        resp = await rig.client.post(tpr_run_url(rig, run_id, "pull"), headers=alice_headers)
        tpr_refused(resp, 409, "no_robot_recording")
    assert rig.log == []


async def test_r2_a_second_pull_while_one_runs_is_409_pull_in_flight(
    rig: Rig, alice_headers: dict[str, str]
) -> None:
    first = await tpr_run(rig, rig.team.alice_id, robot=tpr_copy())
    second = await tpr_run(rig, rig.team.alice_id, robot=tpr_copy())
    assert (
        await rig.client.post(tpr_run_url(rig, first, "pull"), headers=alice_headers)
    ).status_code == 202

    again = await rig.client.post(tpr_run_url(rig, first, "pull"), headers=alice_headers)
    other = await rig.client.post(tpr_run_url(rig, second, "pull"), headers=alice_headers)

    tpr_refused(again, 409, "pull_in_flight")
    tpr_refused(other, 409, "pull_in_flight")  # one pull in flight a person
    assert [entry for entry in rig.log if entry[0] == "spawn"] == [("spawn", None)]


async def test_r2_the_fifth_start_in_a_minute_is_429_with_its_event_committed(
    rig: Rig, alice_headers: dict[str, str]
) -> None:
    runs = [await tpr_run(rig, rig.team.alice_id, robot=tpr_copy()) for _ in range(5)]
    for run_id in runs[: lt.PULL_STARTS_PER_MINUTE]:
        resp = await rig.client.post(tpr_run_url(rig, run_id, "pull"), headers=alice_headers)
        assert resp.status_code == 202, resp.text
        rig.clients[-1].stop.set()
        await asyncio.wait_for(rig.pulls.idle(), WAIT_S)

    resp = await rig.client.post(tpr_run_url(rig, runs[-1], "pull"), headers=alice_headers)

    tpr_refused(resp, 429, "rate_limited")
    retry = int(resp.headers["Retry-After"])
    assert 1 <= retry <= 60
    assert await tpr_events(rig, "rate_limit.exceeded") == [
        {"budget": "robot_pull", "retry_after_seconds": retry}
    ]
    assert len([entry for entry in rig.log if entry[0] == "spawn"]) == lt.PULL_STARTS_PER_MINUTE


@pytest.mark.parametrize(("outcome", "code"), [
    ("streamer_missing", "streamer_missing"), ("ssh_failed", "source_unavailable"),
])  # fmt: skip
async def test_r2_a_spawn_that_fails_is_503_with_its_word(
    rig: Rig, alice_headers: dict[str, str], outcome: str, code: str
) -> None:
    run_id = await tpr_run(rig, rig.team.alice_id, robot=tpr_copy())
    rig.failures.append(TprSpawnError(outcome))

    resp = await rig.client.post(tpr_run_url(rig, run_id, "pull"), headers=alice_headers)

    tpr_refused(resp, 503, code)
    again = await rig.client.post(tpr_run_url(rig, run_id, "pull"), headers=alice_headers)
    assert again.status_code == 202  # nothing was left held


async def test_r2_a_refused_gate_answers_its_own_error_and_spawns_nothing(
    rig: Rig, alice_headers: dict[str, str]
) -> None:
    run_id = await tpr_run(rig, rig.team.alice_id, robot=tpr_copy(brain_id=OTHER_BRAIN))

    resp = await rig.client.post(tpr_run_url(rig, run_id, "pull"), headers=alice_headers)

    tpr_refused(resp, 404, "not_found")
    assert rig.log == [("gate", rig.team.alice_id)]


# ── R3: the cancel ────────────────────────────────────────────────────────────────────────────
async def test_r3_cancels_a_running_pull_the_robot_and_the_laptop_keep_their_copies(
    rig: Rig, alice_headers: dict[str, str]
) -> None:
    run_id = await tpr_run(rig, rig.team.alice_id, robot=tpr_copy(), run_id=PEER_RUN)
    rig.real_client, rig.filing.hold = True, asyncio.Event()
    async with tpr_peer(rig) as peer:
        started = await rig.client.post(tpr_run_url(rig, run_id, "pull"), headers=alice_headers)
        assert started.status_code == 202, started.text
        await asyncio.wait_for(rig.filing.filing.wait(), WAIT_S)  # segment 0 is on the laptop

        resp = await rig.client.post(tpr_run_url(rig, run_id, "cancel"), headers=alice_headers)
        rig.filing.hold.set()
        await asyncio.wait_for(rig.pulls.idle(), WAIT_S)
        ops = [line.op for line in peer.received]

    assert resp.status_code == 200, resp.text
    assert resp.json()["data"] == {"state": "cancelled"}
    assert rig.filing.states[-1] == "cancelled"
    assert "rec_done" not in ops and "rec_delete" not in ops  # the robot keeps every segment
    assert any((rig.spool / "robot" / str(run_id)).iterdir())  # kept for a later Pull


async def test_r3_with_no_pull_running_is_409_not_pulling(
    rig: Rig, alice_headers: dict[str, str]
) -> None:
    run_id = await tpr_run(rig, rig.team.alice_id, robot=tpr_copy())
    resp = await rig.client.post(tpr_run_url(rig, run_id, "cancel"), headers=alice_headers)
    tpr_refused(resp, 409, "not_pulling")


async def test_r3_and_r4_allow_30_a_minute_a_person_then_429_with_the_event_committed(
    rig: Rig, alice_headers: dict[str, str]
) -> None:
    run_id = await tpr_run(rig, rig.team.alice_id)
    for i in range(30):
        url = tpr_run_url(rig, run_id, "cancel") if i % 2 else tpr_run_url(rig, run_id)
        call = rig.client.post if i % 2 else rig.client.delete
        assert (await call(url, headers=alice_headers)).status_code == 409

    resp = await rig.client.post(tpr_run_url(rig, run_id, "cancel"), headers=alice_headers)

    tpr_refused(resp, 429, "rate_limited")
    retry = int(resp.headers["Retry-After"])
    assert 1 <= retry <= 60
    assert await tpr_events(rig, "rate_limit.exceeded") == [
        {"budget": "robot_recording", "retry_after_seconds": retry}
    ]


# ── R4: the delete ────────────────────────────────────────────────────────────────────────────
async def test_r4_removes_the_copy_on_the_robot_and_emits_its_event(
    rig: Rig, alice_headers: dict[str, str]
) -> None:
    run_id = await tpr_run(rig, rig.team.alice_id, robot=tpr_copy(), run_id=PEER_RUN)
    async with tpr_peer(rig) as peer:
        resp = await rig.client.delete(tpr_run_url(rig, run_id), headers=alice_headers)
        asked = [line for line in peer.received if line.op == "rec_delete"]

    assert resp.status_code == 200, resp.text
    assert resp.json()["data"] == {"removed": 3}  # the peer's three segments
    assert [getattr(line, "run", None) for line in asked] == [PEER_RUN]
    assert rig.log == [("gate", rig.team.alice_id), ("spawn", None)]
    assert await tpr_events(rig, "bench.robot_recording_deleted") == [
        {"run_id": str(run_id), "brain_id": str(BRAIN), "removed": 3}
    ]


async def tpr_robot(rig: Rig, run_id: uuid.UUID, viewer: uuid.UUID) -> dict[str, Any]:
    """`recording.robot` as the run read gives it to `viewer` (its stored recording through
    `robot_seen`, in the viewer's scope; these runs hold no manifest for the whole read)."""
    async with rig.maker() as session:
        with bind_scope(GraphReadScope(rig.team.project_id, viewer_id=viewer)):
            entity = await run_store.record(session, rig.team.project_id, run_id)
            stored = rt.RunRecording.model_validate(entity.attrs[run_store.RECORDING])
            seen = await pf.robot_seen(session, rig.team.project_id, stored)
    assert seen is not None and seen.robot is not None
    return seen.robot.model_dump(mode="json")


async def test_r4_sets_the_stored_copy_deleted_then_r2_and_r4_are_409_and_r1_leaves_it_out(
    rig: Rig, alice_headers: dict[str, str]
) -> None:
    run_id = await tpr_run(rig, rig.team.alice_id, robot=tpr_copy())
    deleted = await _tpr_delete_on_peer(rig, run_id, alice_headers)
    assert deleted.status_code == 200, deleted.text
    robot = await tpr_robot(rig, run_id, rig.team.alice_id)
    assert (robot["state"], robot["brain_id"]) == ("deleted", str(BRAIN))
    rig.log.clear()

    pulled = await rig.client.post(tpr_run_url(rig, run_id, "pull"), headers=alice_headers)
    again = await rig.client.delete(tpr_run_url(rig, run_id), headers=alice_headers)

    tpr_refused(pulled, 409, "no_robot_recording")
    tpr_refused(again, 409, "no_robot_recording")
    assert rig.log == []
    rig.app.state.robot_recording_routes.deleted.clear()  # a restarted API: only the store says
    rig.sessions.conn = TprLink(BRAIN, [tpr_left(run_id)])
    resp = await rig.client.get(rig.url("sessions", str(SESSION), "robot-recordings"),
                                headers=alice_headers)  # fmt: skip
    assert resp.json()["data"] == {"recordings": [], "others": 0, "others_bytes": 0}


async def test_r4_answers_the_robot_s_count_when_the_deleted_write_fails(
    rig: Rig, alice_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    async def broken(*_args: Any, **_kw: Any) -> None:
        raise RuntimeError("the store is down")

    run_id = await tpr_run(rig, rig.team.alice_id, robot=tpr_copy())
    monkeypatch.setattr(pf.PullFiling, "_write", staticmethod(broken))

    resp = await _tpr_delete_on_peer(rig, run_id, alice_headers)

    assert resp.status_code == 200, resp.text
    assert resp.json()["data"] == {"removed": 2}
    assert (await tpr_robot(rig, run_id, rig.team.alice_id))["state"] == "left"
    said = [r.getMessage() for r in caplog.records if "not written" in r.getMessage()]
    assert said == [f"robot pull state not written: run={run_id} state=deleted error=RuntimeError"]


async def test_r4_while_a_pull_runs_is_409_pull_in_flight(
    rig: Rig, alice_headers: dict[str, str]
) -> None:
    run_id = await tpr_run(rig, rig.team.alice_id, robot=tpr_copy())
    assert (
        await rig.client.post(tpr_run_url(rig, run_id, "pull"), headers=alice_headers)
    ).status_code == 202

    resp = await rig.client.delete(tpr_run_url(rig, run_id), headers=alice_headers)

    tpr_refused(resp, 409, "pull_in_flight")
    assert [entry for entry in rig.log if entry[0] == "spawn"] == [("spawn", None)]


async def test_r4_without_a_robot_copy_is_409_and_touches_no_robot(
    rig: Rig, alice_headers: dict[str, str]
) -> None:
    run_id = await tpr_run(rig, rig.team.alice_id)
    resp = await rig.client.delete(tpr_run_url(rig, run_id), headers=alice_headers)
    tpr_refused(resp, 409, "no_robot_recording")
    assert rig.log == []


async def test_r4_refuses_a_root_login_before_anything_is_spawned(
    rig: Rig, alice_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def root(*args: Any) -> tuple[dict[str, Any], str]:
        return {"user": "root", "host": "127.0.0.1"}, "SHA256:fp"

    monkeypatch.setattr(ssh_hosts, "target", root)
    run_id = await tpr_run(rig, rig.team.alice_id, robot=tpr_copy())

    resp = await rig.client.delete(tpr_run_url(rig, run_id), headers=alice_headers)

    tpr_refused(resp, 503, "source_unavailable")
    assert rig.log == []


async def test_r1_names_at_most_64_and_counts_the_rest(
    rig: Rig, alice_headers: dict[str, str]
) -> None:
    runs = [await tpr_run(rig, rig.team.alice_id) for _ in range(lt.ROBOT_RECORDINGS_MAX + 1)]
    rig.sessions.conn = TprLink(BRAIN, [tpr_left(run_id, 10) for run_id in runs])

    resp = await rig.client.get(rig.url("sessions", str(SESSION), "robot-recordings"),
                                headers=alice_headers)  # fmt: skip

    body = resp.json()["data"]
    assert len(body["recordings"]) == lt.ROBOT_RECORDINGS_MAX
    assert (body["others"], body["others_bytes"]) == (1, 10)


async def test_r1_a_robot_s_out_of_range_start_or_bytes_are_counted_never_a_500(
    rig: Rig, alice_headers: dict[str, str]
) -> None:
    """Ruling (d) of the third review: a leftover whose start no date can hold is left out and
    counted; the others' bytes are clamped at the model's bound; R1 answers 200."""
    mine, kept = await tpr_run(rig, rig.team.alice_id), await tpr_run(rig, rig.team.alice_id)
    far = [tpr_left(mine).model_copy(update={"started_us": us}) for us in (2**62, -(2**63))]
    huge = [tpr_left(uuid.uuid4(), MAX_SAFE_INT) for _ in range(2)]
    rig.sessions.conn = TprLink(BRAIN, [*far, *huge, tpr_left(kept, 10)])

    resp = await rig.client.get(rig.url("sessions", str(SESSION), "robot-recordings"),
                                headers=alice_headers)  # fmt: skip

    assert resp.status_code == 200, resp.text
    body = resp.json()["data"]
    assert [row["run_id"] for row in body["recordings"]] == [str(kept)]
    assert (body["others"], body["others_bytes"]) == (4, MAX_SAFE_INT)


@pytest.mark.parametrize(("outcome", "code"), [
    ("streamer_missing", "streamer_missing"), ("ssh_failed", "source_unavailable"),
])  # fmt: skip
async def test_r4_a_robot_it_cannot_reach_is_503_and_nothing_is_said_deleted(
    rig: Rig, alice_headers: dict[str, str], outcome: str, code: str
) -> None:
    run_id = await tpr_run(rig, rig.team.alice_id, robot=tpr_copy())
    rig.failures.append(TprSpawnError(outcome))

    resp = await rig.client.delete(tpr_run_url(rig, run_id), headers=alice_headers)

    tpr_refused(resp, 503, code)
    assert await tpr_events(rig, "bench.robot_recording_deleted") == []
