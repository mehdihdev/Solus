"""SOLUSDEV-330 P10-19: the record poller of a robot link and the pulls after a run (P10 spec 1.12
"While recording, on the laptop", "`RobotPulls` and the gate", "The write-up waits"). Fakes only:
no ssh is spawned, no socket opened, no model called (the write-up's `schedule` is a spy)."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import test_link_connection as tlc
from httpx import AsyncClient
from robot_link_peer import PEER_NONCE, PEER_SHA, RobotLinkPeer, default_peer_script
from solus_api.core.errors import APIError
from solus_api.hardware import ssh_hosts
from solus_api.livebench.media_units import AccessUnit
from solus_api.livebench.robot_link import link_recording as lr
from solus_api.livebench.robot_link import link_types as lt
from solus_api.livebench.robot_link.link_connection import (
    LinkStreamUnit,
    RobotLinkConnection,
    RobotLinkSetup,
)
from solus_api.livebench.robot_link.link_offer import LinkChannel, OfferSettings
from solus_api.livebench.robot_link.pull_client import PullEndWord, PullResult
from solus_api.livebench.robot_link.pull_filing import PullTarget
from solus_api.livebench.runs import run_recorder as rr
from solus_api.livebench.runs.recording_types import RobotPullOut
from solus_api.models import DataEvent, User
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_in_graph import _team

from livebench import local

P, U, B = uuid.UUID(int=1), uuid.UUID(int=2), uuid.UUID(int=3)
SESSION, RUN = uuid.UUID(int=4), uuid.UUID(int=5)
H264, VP8 = uuid.UUID(int=6), uuid.UUID(int=7)
_TLR_IDR = b"\x00\x00\x00\x01\x67\x42" + b"\x00\x00\x00\x01\x68\xce" + b"\x00\x00\x00\x01\x65\x88"


class Recorder:
    """The run's recorder: one link's skips in order (K34 c: keyed by the link)."""

    def __init__(self) -> None:
        self.skips: list[Callable[[str], bool] | None] = []

    def skip_devices(
        self, key: object, predicate: Callable[[str], bool] | None, *rest: object
    ) -> None:
        self.skips.append(predicate)

    def kept_skipped(self, key: object) -> None:
        return None

    def lose_skipped(self, key: object) -> int:
        return 0


class Sink:
    def __init__(self) -> None:
        self.units: list[AccessUnit] = []
        self.closed = False

    def put(self, unit: AccessUnit) -> bool:
        self.units.append(unit)
        return True

    async def close(self) -> None:
        self.closed = True


class Link:
    robot_link = True

    def __init__(self, recorder: Recorder, *, ok: bool = True) -> None:
        self.recorder, self.ok = recorder, ok
        rows = [SimpleNamespace(stream_id=H264, kind="video", codec="avc1.42E01E"),
                SimpleNamespace(stream_id=VP8, kind="video", codec="vp8")]  # fmt: skip
        self.streams = SimpleNamespace(rows=lambda: rows)
        self._channels = {
            1: LinkChannel(c=1, payload="ros", topic="/joint_states"),
            2: LinkChannel(c=2, payload="video", stream="video", topic="/cam", device_key="cam"),
        }
        self.transport = SimpleNamespace(link_offset_us=1500)
        self.recording_state: lt.CounterRec | None = None
        self.sent: list[tuple[str, uuid.UUID]] = []
        self.skip_at_send: Any = "unset"
        self.takers: dict[uuid.UUID, Callable[[LinkStreamUnit], object]] = {}
        self.gate: asyncio.Event | None = None  # the robot's answer waits for it

    async def send_record(self, run_id: uuid.UUID) -> lt.StreamerRecording:
        self.sent.append(("record", run_id))
        self.skip_at_send = self.recorder.skips[-1] if self.recorder.skips else None
        if self.gate is not None:
            await self.gate.wait()
        if self.ok:
            return lt.StreamerRecording(op="recording", run=run_id, ok=True, reason=None)
        return lt.StreamerRecording(op="recording", run=run_id, ok=False, reason="disk")

    async def send_record_stop(self, run_id: uuid.UUID) -> lt.StreamerRecorded:
        self.sent.append(("record_stop", run_id))
        return lt.StreamerRecorded(op="recorded", run=run_id, segments=1, bytes=9, stopped=None)

    def subscribe_stream(
        self, stream_id: uuid.UUID, taker: Callable[[LinkStreamUnit], object]
    ) -> Callable[[], None]:
        self.takers[stream_id] = taker
        return lambda: self.takers.pop(stream_id, None) and None


@dataclass
class Captures:
    spool_dir: Path
    link: Any = None
    found: tuple[uuid.UUID, Any] | None = None
    sinks: list[tuple[uuid.UUID, Sink]] = field(default_factory=list)
    active: dict[uuid.UUID, Any] = field(default_factory=dict)
    more: tuple[Any, ...] = ()  # a second robot computer's link in the same session

    def __post_init__(self) -> None:
        brains = SimpleNamespace(links=lambda: (self.link, *self.more))  # inside a BrainsConnection
        self.bench_sessions = SimpleNamespace(
            list=lambda project_id, status: [SimpleNamespace(id=SESSION)],
            _find=lambda project_id, session_id: SimpleNamespace(conn=brains),
        )

    def recording_of(self, session_id: uuid.UUID) -> tuple[uuid.UUID, Any] | None:
        return self.found if session_id == SESSION else None

    def video_sink(self, session_id: uuid.UUID, row: Any) -> Sink:
        sink = Sink()
        self.sinks.append((row.stream_id, sink))
        return sink


class Filing:
    def __init__(self) -> None:
        self.states: list[tuple[str, str | None, bool]] = []
        self.robots: list[RobotPullOut] = []
        self.forgot: list[uuid.UUID] = []

    async def write_state(self, target: PullTarget, robot: RobotPullOut, *, changed: bool) -> None:
        self.states.append((robot.state, robot.stopped_reason, changed))
        self.robots.append(robot)

    async def file(
        self, target: PullTarget, pulled: Any, confirm: Any, robot_at: Any
    ) -> RobotPullOut:
        await confirm()
        robot: RobotPullOut = robot_at(1, 1000)
        return robot

    def forget(self, run_id: uuid.UUID) -> None:
        self.forgot.append(run_id)


class Client:
    """A pull client: files one segment, then ends with `end`, once `release` is set."""

    made: list[dict[str, Any]] = []

    def __init__(self, control: Any, **kw: Any) -> None:
        Client.made.append(kw)
        self.kw, self.end, self.release = kw, Client.end, Client.release
        self.halted = asyncio.Event()

    end: PullEndWord = "done"
    release: asyncio.Event | None = None

    async def run(self) -> PullResult:
        confirmed: list[bool] = []

        async def confirm() -> None:
            confirmed.append(True)

        await self.kw["filer"](SimpleNamespace(index=0), confirm)
        if self.release is not None:  # as `RobotPull`: a cancel ends its control, `run` returns
            waits = {asyncio.ensure_future(e.wait()) for e in (self.release, self.halted)}
            await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
            for wait in waits:
                wait.cancel()
        return PullResult(int(bool(confirmed)), 1, 9, 9, self.end)

    def cancel(self) -> None:
        self.end = "cancelled"
        self.halted.set()


@dataclass
class Rig:
    pulls: lr.RobotPulls
    captures: Captures
    filing: Filing
    spawned: list[Any]
    written: list[tuple[uuid.UUID, uuid.UUID]]
    recorder: Recorder
    link: Link
    clock: list[float]  # the pull limiter's monotonic clock (K33 (f))
    failures: list[Exception]  # the next spawns' errors

    def schedule(self, project_id: uuid.UUID, run_id: uuid.UUID) -> None:
        self.written.append((project_id, run_id))


@pytest.fixture
async def rig(engine: AsyncEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    async with tlr_rig(engine, tmp_path, monkeypatch) as built:
        yield built


@asynccontextmanager
async def tlr_rig(
    engine: AsyncEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Rig]:
    """The rig (also `test_run_recorder_skip`'s): pulls over fakes, closed at the end."""
    monkeypatch.setattr(lr, "LRC_POLL_S", 3600.0)  # the test drives every tick
    Client.end, Client.release, Client.made = "done", None, []

    async def target(*args: Any) -> tuple[dict[str, Any], str]:
        return {"user": "robot", "host": "127.0.0.1"}, "SHA256:fp"

    monkeypatch.setattr(ssh_hosts, "target", target)
    spawned: list[Any] = []
    clock: list[float] = [0.0]
    failures: list[Exception] = []

    async def control(local: Any, target: Any, fingerprint: str) -> Any:
        if failures:
            raise failures.pop()
        spawned.append(target)
        return object()

    recorder = Recorder()
    link, captures, filing = Link(recorder), Captures(tmp_path), Filing()
    captures.link = link
    pulls = lr.RobotPulls(
        async_sessionmaker(engine, expire_on_commit=False), object(), captures, object(),
        conversions=None, ttl_seconds=3600, filing=filing,
        seams=lr.PullSeams(control=control, client=Client), clock=lambda: clock[0],
    )  # fmt: skip
    try:
        yield Rig(pulls, captures, filing, spawned, [], recorder, link, clock, failures)
    finally:
        await pulls.aclose()


def _tlr_poller(rig: Rig) -> lr.LinkRecording:
    """As `LinkRunner` passes it: `partial(recording_for, user_id=, project_id=, brain_id=)`."""
    made = partial(rig.pulls.recording_for, user_id=U, project_id=P, brain_id=B)(rig.link)
    assert isinstance(made, lr.LinkRecording)
    return made


async def _tlr_recorded(rig: Rig) -> lr.LinkRecording:
    poller = _tlr_poller(rig)
    rig.captures.found = (RUN, rig.recorder)
    rig.captures.active[RUN] = SimpleNamespace(user_id=U)
    await poller.tick()
    return poller


async def _tlr_stopped(rig: Rig, poller: lr.LinkRecording) -> None:
    rig.captures.found = None
    await poller.tick()
    rig.pulls.after_pull(rig.schedule)(P, RUN)
    await asyncio.wait_for(rig.pulls.idle(), 5)


# ── while recording ───────────────────────────────────────────────────────────────────────────


async def test_record_goes_out_with_the_skip_already_set(rig: Rig) -> None:
    poller = await _tlr_recorded(rig)
    assert rig.link.sent == [("record", RUN)]
    skip = rig.link.skip_at_send
    assert callable(skip)
    assert skip("/joint_states") and skip("/joint_states/arm") and skip(lt.LINK_PROTO) is False
    rig.link._folds = {"/solus/lib/arm": "ref"}  # (ruling b) a library line that came on this link
    assert skip("/solus/lib/arm") and not skip("/solus/lib/other")  # recorded on its robot
    assert not skip("cam") and not skip("/cam") and not skip("usb:BOARD-1")  # stills: the laptop's
    await poller.tick()
    assert rig.link.sent == [("record", RUN)]  # once a run
    assert rig.captures.sinks == []  # while the robot records, no unit reaches a sink
    await poller.aclose()


async def test_a_refused_record_clears_the_skip_and_hands_h264_to_the_sink(rig: Rig) -> None:
    rig.link.ok = False
    poller = await _tlr_recorded(rig)
    assert rig.recorder.skips[-1] is None
    assert [stream for stream, _ in rig.captures.sinks] == [H264]  # never the VP8 stream
    rig.link.takers[H264](LinkStreamUnit(H264, "video", True, 1_000, _TLR_IDR))
    rig.link.takers[H264](LinkStreamUnit(H264, "still", False, 1_000, b"\xff\xd8\xff"))
    units = rig.captures.sinks[0][1].units
    assert len(units) == 1 and units[0].key and units[0].capture_us == 1_000
    await poller.aclose()
    assert rig.captures.sinks[0][1].closed and rig.link.takers == {}


async def test_a_robot_recording_stopped_on_a_cap_falls_back_to_the_laptop(rig: Rig) -> None:
    poller = await _tlr_recorded(rig)
    rig.link.recording_state = lt.CounterRec(state="stopped", run=RUN, bytes=5, reason="disk")
    await poller.tick()
    assert rig.recorder.skips[-1] is None
    assert [stream for stream, _ in rig.captures.sinks] == [H264]
    await poller.tick()
    assert len(rig.captures.sinks) == 1  # once
    await _tlr_stopped(rig, poller)
    assert rig.filing.states[-1] == ("done", "disk", True)  # the copy is partial: its cap said
    await poller.aclose()


async def test_the_run_s_stop_sends_record_stop_and_hands_the_run_over(rig: Rig) -> None:
    poller = await _tlr_recorded(rig)
    await _tlr_stopped(rig, poller)
    assert rig.link.sent == [("record", RUN), ("record_stop", RUN)]
    assert rig.recorder.skips[-1] is None
    assert len(rig.spawned) == 1
    states = [state for state, _, changed in rig.filing.states if changed]
    assert states == ["waiting", "pulling", "converting", "filing", "done"]
    assert Client.made[0]["run_id"] == RUN
    assert rig.filing.forgot == [RUN]
    await poller.aclose()


async def test_a_link_that_closes_while_recording_stops_the_robot_and_hands_over(rig: Rig) -> None:
    poller = await _tlr_recorded(rig)
    await poller.aclose()
    await poller.aclose()  # idempotent
    assert rig.link.sent == [("record", RUN), ("record_stop", RUN)]
    rig.pulls.after_pull(rig.schedule)(P, RUN)
    await asyncio.wait_for(rig.pulls.idle(), 5)
    assert len(rig.spawned) == 1 and rig.written == [(P, RUN)]


@asynccontextmanager
async def _tlr_real_link(
    factory: Callable[[RobotLinkConnection], Any], log: list[str]
) -> AsyncIterator[Any]:
    """P10-13's connection over the scripted robot, with `factory` as its `recording_factory`
    (`peer` and `conn`: what `test_link_connection`'s end helpers read of its `_Tlc`)."""

    def decoder(deliver: Any, _tag: str) -> tlc._Decoder:
        return tlc._Decoder(deliver, log)

    setup = RobotLinkSetup(
        brain_id=tlc.BRAIN_ID, brain_ref=tlc.BRAIN, nonce=PEER_NONCE, sha=PEER_SHA,
        planner=tlc._Planner(), settings=OfferSettings(telemetry_port=5005), ssh_only=True,
        can_feeds={"vcan0": local.robot_streams().FrameFeed()}, decoder_factory=decoder,
    )  # fmt: skip

    async def target(port: int) -> tuple[str, int]:
        return ("127.0.0.1", port)

    async with RobotLinkPeer(default_peer_script()) as peer:
        out, inp = await peer.laptop_streams()
        process = tlc._PeerProcess(peer, out, inp)
        conn = RobotLinkConnection(process, setup, udp_target=target, recording_factory=factory)
        try:
            yield SimpleNamespace(peer=peer, conn=conn)
        finally:
            await conn.aclose()


@pytest.mark.parametrize("end", ["eof", "error", "aclose"])
async def test_the_poller_is_attached_once_and_closed_first_on_every_end(
    rig: Rig, end: str
) -> None:
    """K33 (d): the link's `recording_factory` makes ONE poller after `opened`; on every end path
    it is closed before the link's other end steps (the decoder), its skip cleared, the run handed
    over; on the link's own close its `record_stop` reaches the robot before `bye`."""
    log: list[str] = []
    made: list[lr.LinkRecording] = []

    def factory(conn: RobotLinkConnection) -> lr.LinkRecording:
        made.append(rig.pulls.recording_for(conn, user_id=U, project_id=P, brain_id=B))
        closing = made[-1].aclose

        async def aclose() -> None:
            log.append("recording")
            await closing()

        made[-1].aclose = aclose  # type: ignore[method-assign]
        return made[-1]

    ends = {"eof": tlc._tlc_end_by_eof, "error": tlc._tlc_end_by_error,
            "aclose": tlc._tlc_end_by_aclose}  # fmt: skip
    async with _tlr_real_link(factory, log) as w:
        assert made == []
        await w.conn.start()
        assert len(made) == 1
        rig.captures.link, rig.captures.found = w.conn, (RUN, rig.recorder)
        rig.captures.active[RUN] = SimpleNamespace(user_id=U)
        await made[0].tick()
        assert (await w.peer.wait_line("record", tlc.WAIT_S)).run == RUN
        async with asyncio.timeout(tlc.WAIT_S * 2):
            await ends[end](w)
            await w.conn.aclose()
        assert len(made) == 1 and log[:2] == ["recording", "decoder"]
        assert rig.recorder.skips[-1] is None
        ops = [line.op for line in w.peer.received]
        assert end != "aclose" or ops.index("record_stop") < ops.index("bye")
    rig.pulls.after_pull(rig.schedule)(P, RUN)
    await asyncio.wait_for(rig.pulls.idle(), 5)
    assert len(rig.spawned) == 1 and rig.written == [(P, RUN)]


async def test_a_session_no_run_records_sends_nothing(rig: Rig) -> None:
    poller = _tlr_poller(rig)
    await poller.tick()
    await poller.aclose()
    assert rig.link.sent == [] and rig.recorder.skips == []


# ── the gate ──────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("refusal", ["unknown", "root"])
async def test_a_failed_gate_spawns_nothing_and_stops_unreachable(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, refusal: str
) -> None:
    async def target(*args: Any) -> tuple[dict[str, Any], str]:
        if refusal == "root":
            return {"user": "root"}, "SHA256:fp"
        raise APIError(404, "not_found", "Not found")

    monkeypatch.setattr(ssh_hosts, "target", target)
    poller = await _tlr_recorded(rig)
    await _tlr_stopped(rig, poller)
    assert rig.spawned == []
    assert rig.filing.states[-1] == ("failed", "unreachable", True)
    assert rig.written == [(P, RUN)]
    await poller.aclose()


async def test_the_gate_is_run_for_the_run_s_recorder(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[Any, ...]] = []

    async def target(*args: Any) -> tuple[dict[str, Any], str]:
        asked.append(args[1:3] + args[4:])
        return {"user": "robot"}, "SHA256:fp"

    monkeypatch.setattr(ssh_hosts, "target", target)
    poller = await _tlr_recorded(rig)
    await _tlr_stopped(rig, poller)
    assert asked == [(P, U, B)]
    await poller.aclose()


# ── the pull limits and R2 / R3's outcomes (K33 (f)) ──────────────────────────────────────────


def _tlr_copy(brain_id: uuid.UUID | None = B) -> RobotPullOut:
    return RobotPullOut(
        brain_id=brain_id, state="left", bytes_done=0, bytes_total=9, segments_done=0,
        segments_total=1, stopped_reason="cancelled", filled_ms=0, filled_gaps=0,
        updated_at=datetime.now(UTC),
    )  # fmt: skip


async def _tlr_pull(rig: Rig, run_id: uuid.UUID, user_id: uuid.UUID = U) -> lr.PullOutcome:
    robot = _tlr_copy()
    return await rig.pulls.pull_now(project_id=P, run_id=run_id, user_id=user_id, robot=robot)


async def test_pull_now_without_a_robot_copy_answers_no_robot_recording(rig: Rig) -> None:
    for robot in (None, _tlr_copy(None)):
        got = await rig.pulls.pull_now(project_id=P, run_id=RUN, user_id=U, robot=robot)
        assert got == lr.PullOutcome("no_robot_recording")
    assert rig.spawned == []


async def test_one_pull_in_flight_a_person_and_its_cancel(rig: Rig) -> None:
    Client.release = release = asyncio.Event()
    other = uuid.UUID(int=9)
    assert await _tlr_pull(rig, RUN) == lr.PullOutcome("started", state="pulling")
    assert await _tlr_pull(rig, RUN) == lr.PullOutcome("pull_in_flight")
    assert await _tlr_pull(rig, other) == lr.PullOutcome("pull_in_flight")
    assert (await _tlr_pull(rig, other, uuid.UUID(int=10))).word == "started"  # another person
    assert rig.pulls.cancel(uuid.UUID(int=11)) == lr.PullOutcome("not_pulling")
    await _tlr_until(lambda: len(Client.made) == 2)
    assert rig.pulls.cancel(RUN) == lr.PullOutcome("cancelled", state="cancelled")
    release.set()
    await asyncio.wait_for(rig.pulls.idle(), 5)
    assert len(rig.spawned) == 2 and rig.written == []  # a person's Pull writes nothing up
    assert (await _tlr_pull(rig, other)).word == "started"  # the first one ended
    await asyncio.wait_for(rig.pulls.idle(), 5)


async def test_past_the_rate_the_refusal_commits_its_event_first(
    rig: Rig, client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:  # fmt: skip
    team = await _team(client, alice_headers, bob_headers)
    for user in await db.scalars(select(User)):
        user.data_collection_consent = True
    await db.commit()
    runs = [uuid.UUID(int=100 + i) for i in range(lt.PULL_STARTS_PER_MINUTE + 1)]
    got = []
    for run_id in runs:
        got.append(await rig.pulls.pull_now(
            project_id=team.project_id, run_id=run_id, user_id=team.alice_id, robot=_tlr_copy(),
        ))  # fmt: skip
        await asyncio.wait_for(rig.pulls.idle(), 5)
        rig.clock[0] += 1.0
    assert [g.word for g in got] == ["started"] * lt.PULL_STARTS_PER_MINUTE + ["rate_limited"]
    retry = got[-1].retry_after_seconds
    assert retry is not None and 1 <= retry <= 60
    assert len(rig.spawned) == lt.PULL_STARTS_PER_MINUTE
    async with rig.pulls._sessions() as session:  # another session: it was committed
        events = await session.scalars(
            select(DataEvent).where(DataEvent.event_type == "rate_limit.exceeded")
        )
        assert [e.payload for e in events] == [
            {"budget": "robot_pull", "retry_after_seconds": retry}
        ]
    rig.clock[0] += 60.0  # a sliding minute later the person may pull again
    assert (await _tlr_pull(rig, runs[-1], team.alice_id)).word == "started"
    await asyncio.wait_for(rig.pulls.idle(), 5)


async def test_pull_now_gates_the_caller_first_and_spawns_nothing_when_refused(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[Any, ...]] = []

    async def target(*args: Any) -> tuple[dict[str, Any], str]:
        asked.append(args[1:3] + args[4:])
        raise APIError(404, "not_found", "Not found")

    monkeypatch.setattr(ssh_hosts, "target", target)
    with pytest.raises(APIError) as refused:
        await _tlr_pull(rig, RUN, uuid.UUID(int=12))
    assert refused.value.status_code == 404 and asked == [(P, uuid.UUID(int=12), B)]
    assert rig.spawned == [] and Client.made == []
    monkeypatch.setattr(ssh_hosts, "target", lambda *a: _tlr_gate_root())
    assert await _tlr_pull(rig, RUN) == lr.PullOutcome("source_unavailable")  # never as root
    assert rig.spawned == []


async def _tlr_gate_root() -> tuple[dict[str, Any], str]:
    return {"user": "root"}, "SHA256:fp"


async def test_a_spawn_that_fails_answers_its_word(rig: Rig) -> None:
    missing = RuntimeError("setup")
    missing.outcome = "streamer_missing"  # type: ignore[attr-defined]
    rig.failures.extend([OSError("ssh"), missing])
    assert await _tlr_pull(rig, RUN) == lr.PullOutcome("streamer_missing")
    assert await _tlr_pull(rig, RUN) == lr.PullOutcome("source_unavailable")
    assert rig.spawned == [] and Client.made == []
    assert (await _tlr_pull(rig, RUN)).word == "started"  # nothing was left in flight
    await asyncio.wait_for(rig.pulls.idle(), 5)


async def test_the_automatic_pull_goes_through_the_same_limits(rig: Rig) -> None:
    Client.release = release = asyncio.Event()
    assert (await _tlr_pull(rig, uuid.UUID(int=13))).word == "started"  # the person's own Pull
    poller = await _tlr_recorded(rig)
    await _tlr_stopped_without_waiting(rig, poller)
    await _tlr_until(lambda: rig.written)
    assert rig.filing.states[-1] == ("left", None, True)  # the robot keeps it for a Pull
    assert rig.written == [(P, RUN)] and len(rig.spawned) == 1
    release.set()
    await asyncio.wait_for(rig.pulls.idle(), 5)
    await poller.aclose()


async def test_the_automatic_pull_counts_against_the_rate(rig: Rig) -> None:
    for i in range(lt.PULL_STARTS_PER_MINUTE):
        assert (await _tlr_pull(rig, uuid.UUID(int=200 + i))).word == "started"
        await asyncio.wait_for(rig.pulls.idle(), 5)
    poller = await _tlr_recorded(rig)
    await _tlr_stopped(rig, poller)
    assert rig.filing.states[-1] == ("left", None, True)
    assert len(rig.spawned) == lt.PULL_STARTS_PER_MINUTE and rig.written == [(P, RUN)]
    await poller.aclose()


# ── the write-up waits ────────────────────────────────────────────────────────────────────────

_TLR_ENDS: list[PullEndWord] = [
    "done", "cancelled", "interrupted", "refused", "digest", "session_cap", "project_cap",
    "converter_failed", "over_budget", "failed",
]  # fmt: skip


@pytest.mark.parametrize("end", _TLR_ENDS)
async def test_the_write_up_is_scheduled_once_when_the_pull_ends(rig: Rig, end: str) -> None:
    Client.end = end  # type: ignore[assignment]
    poller = await _tlr_recorded(rig)
    await _tlr_stopped(rig, poller)
    assert rig.written == [(P, RUN)]
    final = rig.filing.states[-1]
    assert final[0] in ("done", "cancelled", "failed", "left") and final[2]
    await poller.aclose()


async def test_the_write_up_waits_at_most_its_bound_and_never_twice(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lt, "PULL_WRITE_UP_WAIT_S", 0.05)
    Client.release = release = asyncio.Event()
    poller = await _tlr_recorded(rig)
    rig.captures.found = None
    await poller.tick()
    rig.pulls.after_pull(rig.schedule)(P, RUN)
    for _ in range(100):
        if rig.written:
            break
        await asyncio.sleep(0.01)
    assert rig.written == [(P, RUN)]  # the bound passed: written without the robot's copy
    written_at = datetime.now(UTC)  # the write-up's `generated_at` is at or after this
    release.set()
    await asyncio.wait_for(rig.pulls.idle(), 5)
    assert rig.written == [(P, RUN)]  # the pull ended after it: no second model call
    assert rig.filing.states[-1] == ("done", None, True)
    final = rig.filing.robots[-1]  # K33 (e): "pulled after the write-up" is DERIVED, not stored:
    assert final.updated_at > written_at  # the copy's `updated_at` later than the write-up's time
    await poller.aclose()


async def test_a_run_with_no_robot_copy_is_written_up_at_once(rig: Rig) -> None:
    rig.pulls.after_pull(rig.schedule)(P, RUN)
    assert rig.written == [(P, RUN)]
    assert rig.spawned == [] and rig.filing.states == []


async def test_closing_the_pulls_ends_a_pull_in_flight_and_writes_it_up(rig: Rig) -> None:
    Client.release = asyncio.Event()
    poller = await _tlr_recorded(rig)
    await _tlr_stopped_without_waiting(rig, poller)
    await asyncio.wait_for(rig.pulls.aclose(), 5)
    assert rig.filing.states[-1] == ("cancelled", "cancelled", True)
    assert rig.written == [(P, RUN)] and rig.pulls._tasks == set()
    await poller.aclose()


async def test_closing_the_pulls_leaves_a_run_not_yet_pulled_for_a_pull_and_writes_it_up(
    rig: Rig,
) -> None:
    poller = await _tlr_recorded(rig)
    rig.pulls.after_pull(rig.schedule)(P, RUN)  # stopped; its link has not handed it over yet
    await asyncio.wait_for(rig.pulls.aclose(), 5)
    assert rig.filing.states[-1] == ("left", None, True) and rig.written == [(P, RUN)]
    await poller.aclose()  # the link's later hand-over: nothing spawned, nothing written again
    assert rig.link.sent[-1] == ("record_stop", RUN)
    assert rig.spawned == [] and rig.pulls._tasks == set() and rig.written == [(P, RUN)]


async def test_once_closed_nothing_records_pulls_or_waits(rig: Rig) -> None:
    await rig.pulls.aclose()
    assert await _tlr_pull(rig, RUN) == lr.PullOutcome("source_unavailable")
    poller = await _tlr_recorded(rig)
    assert rig.link.sent == [] and RUN not in rig.pulls._runs  # no `record`: the laptop keeps all
    rig.pulls.handed(RUN, offset_us=0)
    rig.pulls.after_pull(rig.schedule)(P, RUN)
    await poller.aclose()
    assert rig.written == [(P, RUN)] and rig.spawned == [] and rig.pulls._tasks == set()


# ── K34 (b): a teammate's run; (c) what a skip, a stop, a resumed Pull and the cap account ───────


async def test_a_teammate_s_run_stays_on_the_laptop_and_the_robot_records_nothing(rig: Rig) -> None:
    poller = _tlr_poller(rig)
    teammate = SimpleNamespace(user_id=uuid.UUID(int=20))  # not who connected the computer
    rig.captures.found, rig.captures.active[RUN] = (RUN, rig.recorder), teammate
    await poller.tick()
    assert rig.link.sent == [] and not any(rig.recorder.skips)
    assert [stream for stream, _ in rig.captures.sinks] == [H264] and RUN not in rig.pulls._runs
    await _tlr_stopped(rig, poller)
    assert rig.link.sent == [] and rig.spawned == [] and rig.written == [(P, RUN)]
    await poller.aclose()


@pytest.mark.parametrize("ok", [True, False], ids=["taken", "refused"])
async def test_a_stop_while_record_is_pending_still_pulls_or_writes_up_once(
    rig: Rig, ok: bool
) -> None:
    poller, rig.link.ok, rig.link.gate = _tlr_poller(rig), ok, asyncio.Event()
    rig.captures.found, rig.captures.active[RUN] = (RUN, rig.recorder), SimpleNamespace(user_id=U)
    ticking = asyncio.create_task(poller.tick())
    await _tlr_until(lambda: rig.link.sent)
    rig.captures.found = None
    rig.pulls.after_pull(rig.schedule)(P, RUN)
    assert rig.written == []  # held until the robot answers
    rig.link.gate.set()
    await asyncio.wait_for(ticking, 5)
    await poller.tick()
    await asyncio.wait_for(rig.pulls.idle(), 5)
    assert rig.written == [(P, RUN)] and len(rig.spawned) == int(ok)
    assert rig.filing.states == [] if not ok else rig.filing.states[-1][0] == "done"
    assert RUN not in rig.pulls._runs
    await poller.aclose()


async def test_a_sink_that_fails_to_close_still_hands_the_run_over(rig: Rig) -> None:
    poller = await _tlr_recorded(rig)
    rig.link.recording_state = lt.CounterRec(state="stopped", run=RUN, bytes=5, reason="disk")
    await poller.tick()
    rig.captures.sinks[0][1].close = AsyncMock(side_effect=OSError("close"))  # type: ignore[method-assign]
    await _tlr_stopped(rig, poller)
    assert len(rig.spawned) == 1 and rig.written == [(P, RUN)]
    await poller.aclose()


async def test_an_entry_never_stopped_or_never_handed_is_pulled_or_released_by_a_bound(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lt, "PULL_WRITE_UP_WAIT_S", 0.0)
    poller = await _tlr_recorded(rig)
    rig.captures.found = None
    del rig.captures.active[RUN]  # the capture left with no `on_stopped` (a failed checkpoint)
    await poller.tick()  # handed, never stopped
    await _tlr_until(lambda: rig.spawned and not rig.pulls._runs)
    assert rig.written == []  # no stop said so: no write-up
    rig.pulls.expect(other := uuid.UUID(int=21), U, P, B)
    rig.pulls.recorded(other)
    rig.pulls.after_pull(rig.schedule)(P, other)  # stopped, never handed over
    await _tlr_until(lambda: other not in rig.pulls._runs)
    await asyncio.wait_for(rig.pulls.idle(), 5)  # its `left` flush, spawned by the bound
    assert rig.written == [(P, other)] and rig.filing.states[-1] == ("left", None, True)
    assert (await _tlr_pull(rig, other)).word == "started"  # a Pull may take it now
    await asyncio.wait_for(rig.pulls.idle(), 5)
    await poller.aclose()


async def test_a_resumed_pull_adds_to_what_the_run_already_filed(rig: Rig) -> None:
    filed = {"segments_done": 3, "bytes_done": 30, "bytes_total": 39, "filled_gaps": 2,
             "filled_ms": 500}  # 30 bytes filed, 9 still on the robot  # fmt: skip
    robot = _tlr_copy().model_copy(update=filed)
    assert (await rig.pulls.pull_now(project_id=P, run_id=RUN, user_id=U, robot=robot)).word
    await asyncio.wait_for(rig.pulls.idle(), 5)
    final = rig.filing.robots[-1]  # this pull filed 1 segment of 9 bytes, 1 gap of 1,000 ms
    assert (final.filled_gaps, final.filled_ms) == (3, 1500)
    assert (final.segments_done, final.segments_total, final.bytes_done) == (4, 4, 39)


async def test_the_project_cap_counts_every_held_byte_of_the_project_s_runs(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept, foreign = uuid.UUID(int=30), uuid.UUID(int=31)  # a cancelled pull's; another project's
    for run_id, size in ((kept, 7), (foreign, 11), (RUN, 5)):
        folder = rig.captures.spool_dir / "robot" / str(run_id)
        folder.mkdir(parents=True)
        (folder / "0001.mcap.part").write_bytes(b"x" * size)

    async def among(db: Any, project_id: uuid.UUID, ids: Any) -> frozenset[uuid.UUID]:
        return frozenset(i for i in ids if i != foreign and project_id == P)

    monkeypatch.setattr(rr, "project_runs_among", among)  # where `RobotSpoolQuota` reads it
    Client.release = asyncio.Event()
    poller = await _tlr_recorded(rig)
    await _tlr_stopped_without_waiting(rig, poller)
    await (quota := Client.made[0]["quota"]).filed_bytes()
    assert await asyncio.to_thread(quota.held_bytes) == 7 + 5
    Client.release.set()
    await asyncio.wait_for(rig.pulls.idle(), 5)
    await poller.aclose()


async def _tlr_stopped_without_waiting(rig: Rig, poller: lr.LinkRecording) -> None:
    rig.captures.found = None
    await poller.tick()
    rig.pulls.after_pull(rig.schedule)(P, RUN)
    await _tlr_until(lambda: Client.made)


async def _tlr_until(ready: Callable[[], object]) -> None:
    """Yields to the loop until `ready()` (no sleep on real time), bounded by a timeout."""
    async with asyncio.timeout(5):
        while not ready():
            await asyncio.sleep(0)
