"""SOLUSDEV-330 P10-14: the robot opener's planning and runner
(`livebench/robot_link/link_planning.py`; P10 spec 1.13, 1.14, 1.16, 1.18; K24, K28).

`plan_links` is pure: it runs the gates of each robot computer (a local API, the member who
connected it, no root login, an approved `bench.install_streamer` card for the streamer this API
builds now) and reads the card, and it spawns nothing and counts nothing. `LinkRunner.open_robot`
raises a computer's refusal before anything else, takes the link-start token, then (only then)
launches the streamer and opens the link; the brains behind the computer open through its link
(CAN) or onboarding's relay, listen-only (serial). A fake `robot_streams()` and the scripted peer
stand in for the robot: no ssh, no relay, no decoder child.

The rig at the top is shared with the two session suites of this card.
"""

# ruff: noqa: F401, F811 — the rig's fixtures are imported into this namespace for pytest to find
from __future__ import annotations

import asyncio
import os
import shutil
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from hardware_host_rig import HcHosts, HcKey, hc_fake, hc_identity, hc_keys, hc_room
from livebench.remote.errors import RemoteHostError
from livebench.stream.spawn import StreamerStartError
from robot_link_peer import PEER_NONCE, PEER_SHA, RobotLinkPeer, default_peer_script
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.hardware.config import EntityHardwareConfig
from solus_api.hardware.local_runtime import SessionPlan, plan_session
from solus_api.hardware.ssh_host_facts import SshFacts
from solus_api.hardware.ssh_hosts import connect_brain, holding_robots
from solus_api.hardware.store import put_entity_config, read_entity_config
from solus_api.livebench.bench_subject_types import BenchActor
from solus_api.livebench.bench_subjects import restarting
from solus_api.livebench.robot_link import link_planning as lp
from solus_api.livebench.robot_link.link_connection import RobotLinkConnection
from solus_api.livebench.robot_link.link_types import INSTALL_STREAMER, LINK_STARTS_PER_MINUTE
from solus_api.models import ConfirmationStatus, DataEvent, GraphEntity, ToolConfirmation, utcnow
from sqlalchemy import select
from test_bench_router import FakeLocal, TapConn
from test_link_connection import _Decoder, _PeerProcess
from test_ssh_hosts import HOST_ID, World

from livebench import local as livebench_local

pytestmark = pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="ssh-keygen missing")

STREAMS = livebench_local.robot_streams()  # the real facade: its classes and R6's constant
WAIT_S = 5.0
USER = {"by": "user", "source": None}
LAPTOP = {
    "kind": "mcu",
    "binding": {"kind": "usb_serial", "binding": "AAA"},
    "protocol": {"driver_id": "left-driver", "params": {}},
}
CONNECT_FIRST = "Connect this robot computer yourself first"
AGENT_MISSING = "Install the agent first (hardware.install_agent)"


# ------------------------------------------------------------------------------------- the rig


class TlpStarted:
    """One launched streamer as P10-07's `spawn_streamer` answers it: its nonce and its exit."""

    def __init__(self, streams: TlpStreams) -> None:
        self.nonce, self.sha, self.streams = PEER_NONCE, PEER_SHA, streams

    def exit_error(self) -> Exception:
        self.streams.calls.append(("exit_error",))
        return StreamerStartError(self.streams.exit_word or "protocol")

    def end(self, grace: float = 0.0) -> None:
        self.streams.calls.append(("end", grace))


class TlpStreams:
    """`local.robot_streams()` in memory: the build's digest, the launch, the relay, CAN."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.spawn_error: Exception | None = None
        self.exit_word: str | None = None  # set: the launched process ends before its hello
        self.relayed_error: Exception | None = None
        self.restarts: dict[str, bool | Exception] = {}
        self.refused_hooks: list[Any] = []
        self.gates: dict[tuple[str, str], Any] = {}  # P12-15: a servo bus's gate by (brain, ref)
        self.feeds: list[Any] = []
        self.RemoteBusRefusedError = STREAMS.RemoteBusRefusedError
        self.SERVO_BUS_REFUSAL = STREAMS.SERVO_BUS_REFUSAL
        self.FrameFeed = STREAMS.FrameFeed

    def names(self) -> list[str]:
        return [str(call[0]) for call in self.calls]

    def build_streamer(self) -> Any:
        self.calls.append(("build",))
        return SimpleNamespace(sha256=PEER_SHA, pyz=b"PK")

    def spawn_streamer(self, target: dict[str, Any], fp: str, sha: str, mode: str = "link") -> Any:
        self.calls.append(("spawn", target["brain_id"], sha, mode))
        if self.spawn_error is not None:
            raise self.spawn_error
        return TlpStarted(self)

    def open_relayed(
        self, host: Any, config: Any, *, project_id: uuid.UUID, user_id: uuid.UUID, **kw: Any
    ) -> TapConn:
        self.calls.append(("open_relayed", config.identity.device_ref, user_id))
        self.refused_hooks.append(kw.get("on_refused"))
        if self.relayed_error is not None:
            raise self.relayed_error
        conn = TapConn()
        conn.device_facts = {"stamps": {config.identity.device_ref: "device"}}
        return conn

    def gated(self, brain_id: str, device_ref: str) -> Any:
        return self.gates.get((brain_id, device_ref))

    def open_link_can(self, config: Any, feed: Any, *, project_id: uuid.UUID, **kw: Any) -> TapConn:
        self.calls.append(("open_link_can", config.identity.binding))
        self.feeds.append(feed)
        return TapConn()

    def listen_restarts_remote(self, host: Any, device_ref: str) -> bool:
        self.calls.append(("listen_restarts_remote", device_ref))
        answer = self.restarts.get(device_ref, False)
        if isinstance(answer, Exception):
            raise answer
        return answer


class TlpHosts(HcHosts):
    """Onboarding's facade; `agent_gone` makes the relay answer `agent_missing`."""

    agent_gone = False

    def host(self, target: dict[str, Any], fp: str, *, home: Any = None) -> Any:
        self.record("host", target["brain_id"])
        if self.agent_gone:
            raise RemoteHostError("agent_missing")
        return SimpleNamespace(brain=target["brain_id"])


class TlpLocal(FakeLocal):
    """This API's local runner: its machine, onboarding's hosts, the streamer facade, and the
    laptop boards it opens itself."""

    def __init__(self, hosts: TlpHosts, streams: TlpStreams) -> None:
        super().__init__()
        self.host_id, self._hosts, self._streams = HOST_ID, hosts, streams

    def hosts(self) -> TlpHosts:
        return self._hosts

    def robot_streams(self) -> TlpStreams:
        return self._streams

    async def open_robot(
        self, config: dict[str, Any], *, project_id: uuid.UUID, user_id: uuid.UUID | None = None
    ) -> TapConn:
        return await self._open("robot", config=config, project_id=project_id, user_id=user_id)


@dataclass
class TlpRobot:
    """A robot whose computer the owner connected: its ids and refs."""

    robot: uuid.UUID
    brain: uuid.UUID
    ref: str
    behind: list[str] = field(default_factory=list)


@pytest.fixture
def tlp_hosts() -> TlpHosts:
    return TlpHosts()


@pytest.fixture
def tlp_streams() -> TlpStreams:
    return TlpStreams()


@pytest.fixture
def tlp_local(tlp_hosts: TlpHosts, tlp_streams: TlpStreams) -> TlpLocal:
    return TlpLocal(tlp_hosts, tlp_streams)


@pytest.fixture(autouse=True)
def tlp_bound(monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    """A local API's state bound for the runner, a fresh start budget, and no decoder child."""
    state = SimpleNamespace(settings=SimpleNamespace(app_env="dev"))
    monkeypatch.setattr(lp, "LINK_STARTS", lp.LinkStarts())
    lp.bind_link_app(state)
    try:
        yield state
    finally:
        lp.bind_link_app(None)


def tlp_actor(w: World, user: Any = None) -> BenchActor:
    return BenchActor(project_id=w.project.id, team_id=w.project.team_id, user=user or w.owner,
                      via="bench")  # fmt: skip


async def tlp_robot(
    w: World, key: HcKey, hosts: HcHosts, *items: dict[str, Any], user: str = "rover_ops"
) -> TlpRobot:
    """A robot whose computer the owner connected (pinned), then `items` added to its config;
    a `via` of "@" names the computer."""
    brain = await connect_brain(
        w.db, w.project.id, w.owner.id, local=TlpLocal(TlpHosts(), TlpStreams()),
        target_spec={"name": "Rover"}, key_type=key[0], key=key[1],
        ssh=SshFacts(host="rover.local", address="127.0.0.1", user=user, port=2222),
    )  # fmt: skip
    await w.db.commit()
    hosts.pins[str(brain)] = (key[0], key[1])
    robot = (await holding_robots(w.db, w.project.id, w.owner.id, brain))[0].id
    entry, current = await read_entity_config(w.db, w.project.id, robot)
    assert entry is not None and current is not None
    ref = next(i.device_ref for i in current.identity if i.binding and i.binding.kind == "ssh")
    assert ref is not None
    made = TlpRobot(robot, brain, ref)
    if items:
        added = [{**item, "via": ref} if item.get("via") == "@" else item for item in items]
        document = current.model_dump(mode="json")
        first = len(document["identity"])
        document["identity"] = [*document["identity"], *added]
        document["provenance"].update({f"identity.{first + i}": USER for i in range(len(added))})
        subject = await w.db.get(GraphEntity, robot)
        assert subject is not None
        with bind_scope(GraphReadScope(w.project.id, viewer_id=w.owner.id)):
            await put_entity_config(
                w.db, w.project.id, subject, EntityHardwareConfig.model_validate(document),
                expected_version=entry.config_version, created_by=w.owner.id,
            )  # fmt: skip
        await w.db.commit()
        made.behind = [f"{i['binding']['kind'].split('_')[-1]}" for i in added]
    return made


def tlp_behind(kind: str, binding: str, driver: str = "relay") -> dict[str, Any]:
    """A device behind the robot computer (`via` "@" is filled in by `tlp_robot`)."""
    return {"kind": "onboard", "binding": {"kind": kind, "binding": binding}, "via": "@",
            "protocol": {"driver_id": driver, "params": {}}}  # fmt: skip


async def tlp_card(
    w: World, brain: uuid.UUID, *, sha: str = PEER_SHA, user: Any = None, age_s: int = 0,
    status: ConfirmationStatus = ConfirmationStatus.APPROVED, for_brain: uuid.UUID | None = None,
    carrier: str = "ssh_only",
) -> uuid.UUID:  # fmt: skip
    """An install card as P10-17 stores it (1.18's `shown`, stamped at park)."""
    shown = {
        "brain_id": str(for_brain or brain), "computer": "rover_ops@127.0.0.1:2222",
        "user": "rover_ops", "sha256": sha, "bytes": 2, "carrier": carrier,
        "ros_workspace": None, "telemetry_port": 5005, "cipher": "chacha20poly1305",
        "encoders": {"h264": "x264", "vp8": True, "jpeg": True}, "distros": ["jazzy"],
        "python": "3.12.3", "can": [],
    }  # fmt: skip
    row = ToolConfirmation(
        project_id=w.project.id, team_id=w.project.team_id, user_id=(user or w.owner).id,
        tool=INSTALL_STREAMER, summary="Install Live Bench's streamer", status=status,
        args={"host_id": str(for_brain or brain), "carrier": carrier, "shown": shown},
        expires_at=utcnow() + timedelta(hours=1), created_at=utcnow() - timedelta(seconds=age_s),
    )  # fmt: skip
    w.db.add(row)
    await w.db.commit()
    return row.id


async def tlp_plan(w: World, local: Any, robot: uuid.UUID) -> SessionPlan:
    subject = await w.db.get(GraphEntity, robot)
    assert subject is not None
    return await plan_session(local, w.db, w.project.id, subject, computers=True)


@asynccontextmanager
async def tlp_peer(
    monkeypatch: pytest.MonkeyPatch, log: list[str] | None = None
) -> AsyncIterator[RobotLinkPeer]:
    """The scripted robot behind the runner's seams: the launched process's pipes are the
    peer's, and the decoder is a double (no child process)."""
    trail = log if log is not None else []

    async def process(_started: Any) -> Any:
        out, inp = await peer.laptop_streams()
        return _PeerProcess(peer, out, inp)

    def decoder(deliver: Any, _tag: str) -> _Decoder:
        return _Decoder(deliver, trail)

    async with RobotLinkPeer(default_peer_script()) as peer:
        monkeypatch.setattr(lp, "LINK_SEAMS", lp.LinkSeams(process=process, decoder=decoder))
        yield peer


def tlp_document(plan: SessionPlan, ref: str) -> dict[str, Any]:
    brain = next(b for b in plan.config.per_brain() if b.identity and b.identity.device_ref == ref)
    return brain.model_dump(mode="json")


# ---------------------------------------------------------------------------- planning is pure


async def test_plan_links_maps_each_computer_and_spawns_and_counts_nothing(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, tlp_local: TlpLocal,
    tlp_streams: TlpStreams, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    taken: list[uuid.UUID] = []
    monkeypatch.setattr(lp.LINK_STARTS, "take", lambda user: taken.append(user))
    rover = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts)
    await tlp_card(hc_room, rover.brain)
    plan = await tlp_plan(hc_room, tlp_local, rover.robot)

    for _ in range(2):  # SOL's start plans twice
        runner, routed = await lp.plan_links(tlp_local, hc_room.db, tlp_actor(hc_room), plan)
        assert isinstance(runner, lp.LinkRunner) and routed == {rover.ref: None}

    assert tlp_streams.names() == ["build", "build"]
    assert taken == [] and "host" not in tlp_hosts.names()
    assert runner.detect_devices() == tlp_local.detect_devices()  # every other name is local's


async def test_a_robot_with_no_computer_plans_with_the_local_runner_itself(
    hc_room: World, tlp_local: TlpLocal, tlp_streams: TlpStreams
) -> None:
    plan = SimpleNamespace(config=SimpleNamespace(per_brain=lambda: []))
    runner, routed = await lp.plan_links(tlp_local, hc_room.db, tlp_actor(hc_room), plan)  # type: ignore[arg-type]
    assert runner is tlp_local and routed is None and tlp_streams.calls == []


async def _tlp_refusal(runner: Any, plan: SessionPlan, ref: str, w: World) -> APIError:
    with pytest.raises(APIError) as refused:
        await runner.open_robot(tlp_document(plan, ref), project_id=w.project.id,
                                user_id=w.owner.id)  # fmt: skip
    return refused.value


@pytest.mark.parametrize(
    ("case", "status", "code", "words"),
    [
        ("no_card", 409, "streamer_missing", lp.STREAMER_MISSING),
        ("root", 409, "conflict", lp.NOT_AS_ROOT),
        ("production", 503, "source_unavailable", lp.LOCAL_ONLY),
        ("unbound", 503, "source_unavailable", lp.LOCAL_ONLY),
    ],
)
async def test_a_failed_gate_is_its_computers_refusal_and_nothing_is_spawned(
    case: str, status: int, code: str, words: str, hc_room: World, hc_keys: dict[str, HcKey],
    tlp_hosts: TlpHosts, tlp_local: TlpLocal, tlp_streams: TlpStreams,
    tlp_bound: SimpleNamespace,
) -> None:  # fmt: skip
    rover = await tlp_robot(
        hc_room, hc_keys["a"], tlp_hosts, user="root" if case == "root" else "pi"
    )
    if case != "no_card":
        await tlp_card(hc_room, rover.brain)
    if case == "production":
        tlp_bound.settings.app_env = "production"
    if case == "unbound":
        lp.bind_link_app(None)
    plan = await tlp_plan(hc_room, tlp_local, rover.robot)

    runner, routed = await lp.plan_links(tlp_local, hc_room.db, tlp_actor(hc_room), plan)

    assert routed == {rover.ref: None}  # the refusal is raised at the open, as its own APIError
    refused = await _tlp_refusal(runner, plan, rover.ref, hc_room)
    assert (refused.status_code, refused.code, refused.message) == (status, code, words)
    assert "spawn" not in tlp_streams.names()
    if case in ("production", "unbound"):
        assert tlp_streams.calls == []  # not even the build


async def test_a_teammate_who_did_not_connect_the_computer_reads_onboardings_sentence(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, tlp_local: TlpLocal,
    tlp_streams: TlpStreams,
) -> None:  # fmt: skip
    from solus_api.services.machines import MachineIn, upsert_machine

    rover = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts)
    await tlp_card(hc_room, rover.brain)
    await tlp_card(hc_room, rover.brain, user=hc_room.mate)
    await _tlp_shown_to_all(hc_room, rover)
    await upsert_machine(hc_room.db, hc_room.project.id, hc_room.mate.id, "mate-box",
                         MachineIn(hostname="mate", os="linux", arch="x86_64"))  # fmt: skip
    await hc_room.db.commit()
    tlp_local.host_id = "mate-box"  # the teammate's own local API
    plan = await tlp_plan(hc_room, tlp_local, rover.robot)

    runner, _ = await lp.plan_links(tlp_local, hc_room.db, tlp_actor(hc_room, hc_room.mate), plan)

    refused = await _tlp_refusal(runner, plan, rover.ref, hc_room)
    assert (refused.status_code, refused.code, refused.message) == (
        409, "ssh_not_connected", CONNECT_FIRST)  # fmt: skip
    assert "spawn" not in tlp_streams.names()


async def _tlp_shown_to_all(w: World, rover: TlpRobot) -> None:
    """The robot and its computer in the graph: a teammate may see both."""
    for entity_id in (rover.robot, rover.brain):
        entity = await w.db.get(GraphEntity, entity_id)
        assert entity is not None
        entity.attrs = {
            k: v for k, v in entity.attrs.items() if k not in ("in_graph", "onboarded_by")
        }
    await w.db.commit()


# -------------------------------------------------------------------------- the card's read


@pytest.mark.parametrize(
    "case",
    ["current", "older_card_current_digest", "pending", "rejected", "stale", "old_digest",
     "another_member", "another_brain"],
)  # fmt: skip
async def test_streamer_choice_reads_the_newest_approved_card_for_the_current_digest(
    case: str, hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts
) -> None:
    rover = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts)
    statuses = {"pending": ConfirmationStatus.PENDING, "rejected": ConfirmationStatus.REJECTED,
                "stale": ConfirmationStatus.STALE}  # fmt: skip
    old = "0f" * 32
    if case == "older_card_current_digest":  # a newer card for an older digest does not hide it
        await tlp_card(hc_room, rover.brain, age_s=120, carrier="udp")
        await tlp_card(hc_room, rover.brain, sha=old, age_s=10)
    elif case in statuses:
        await tlp_card(hc_room, rover.brain, status=statuses[case])
    else:
        await tlp_card(
            hc_room, rover.brain, sha=old if case == "old_digest" else PEER_SHA,
            user=hc_room.mate if case == "another_member" else None,
            for_brain=uuid.uuid4() if case == "another_brain" else None,
        )  # fmt: skip

    stored = await lp.streamer_choice(
        hc_room.db, hc_room.project.id, hc_room.owner.id, rover.brain, PEER_SHA
    )

    if case == "current":
        assert stored == {"carrier": "ssh_only", "ros_workspace": None, "telemetry_port": 5005}
    elif case == "older_card_current_digest":
        assert stored is not None and stored["carrier"] == "udp"
    else:
        assert stored is None


async def test_a_card_whose_install_failed_is_streamer_missing_at_the_launch(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, tlp_local: TlpLocal,
    tlp_streams: TlpStreams, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """`ConfirmationStatus` has no "executed": the card reads approved, the launch then finds no
    file (`can't open file`, P10-07's `streamer_missing`)."""
    rover = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts)
    await tlp_card(hc_room, rover.brain)
    tlp_streams.exit_word = "streamer_missing"
    monkeypatch.setattr(lp, "LINK_SEAMS", lp.LinkSeams(process=_tlp_dead_process))
    plan = await tlp_plan(hc_room, tlp_local, rover.robot)
    runner, _ = await lp.plan_links(tlp_local, hc_room.db, tlp_actor(hc_room), plan)

    refused = await _tlp_refusal(runner, plan, rover.ref, hc_room)

    assert (refused.status_code, refused.code, refused.message) == (
        409, "streamer_missing", lp.STREAMER_MISSING)  # fmt: skip
    assert tlp_streams.names()[-2:] == ["spawn", "exit_error"]


class _TlpDeadStdin:
    def write(self, data: bytes) -> None:
        raise AssertionError("nothing is written before the hello")

    def is_closing(self) -> bool:
        return True

    def close(self) -> None:
        return None


class _TlpDead:
    """A process that ended before its hello."""

    def __init__(self) -> None:
        self.stdout = asyncio.StreamReader()
        self.stdout.feed_eof()
        self.stdin = _TlpDeadStdin()

    async def wait(self) -> object:
        return 2

    def kill_group(self) -> None:
        return None


async def _tlp_dead_process(_started: Any) -> Any:
    return _TlpDead()


# ------------------------------------------------------------------------------- the runner


async def test_the_runner_opens_the_computer_as_a_robot_link_with_the_recording_factory(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, tlp_local: TlpLocal,
    tlp_streams: TlpStreams, tlp_bound: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    made: list[tuple[Any, dict[str, Any]]] = []

    def recording_for(conn: Any, **context: Any) -> Any:
        made.append((conn, context))
        return SimpleNamespace(aclose=_tlp_noop)

    tlp_bound.robot_pulls = SimpleNamespace(recording_for=recording_for)
    rover = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts)
    await tlp_card(hc_room, rover.brain)
    plan = await tlp_plan(hc_room, tlp_local, rover.robot)
    async with tlp_peer(monkeypatch) as peer:
        runner, _ = await lp.plan_links(tlp_local, hc_room.db, tlp_actor(hc_room), plan)
        conn = await runner.open_robot(tlp_document(plan, rover.ref), project_id=hc_room.project.id,
                                       user_id=hc_room.owner.id)  # fmt: skip
        try:
            assert isinstance(conn, RobotLinkConnection)
            assert tlp_streams.calls[-1] == ("spawn", str(rover.brain), PEER_SHA, "link")
            assert conn.device_facts["link"][rover.ref].carrier == "ssh"  # the card's ssh_only
            assert made == [(conn, {"user_id": hc_room.owner.id, "project_id": hc_room.project.id,
                                    "brain_id": rover.brain})]  # fmt: skip
        finally:
            await conn.aclose()
        assert (await peer.wait_line("bye", WAIT_S)).op == "bye"


async def _tlp_noop() -> None:
    return None


async def test_the_seventh_start_in_a_minute_is_429_and_its_event_is_committed_first(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, tlp_local: TlpLocal,
    tlp_streams: TlpStreams,
) -> None:  # fmt: skip
    rover = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts)
    await tlp_card(hc_room, rover.brain)
    tlp_streams.spawn_error = StreamerStartError("protocol")  # each start fails after its spawn
    plan = await tlp_plan(hc_room, tlp_local, rover.robot)
    runner, _ = await lp.plan_links(tlp_local, hc_room.db, tlp_actor(hc_room), plan)
    for _ in range(LINK_STARTS_PER_MINUTE):
        failed = await _tlp_refusal(runner, plan, rover.ref, hc_room)
        assert (failed.status_code, failed.message) == (503, lp.LINK_START_FAILED)

    limited = await _tlp_refusal(runner, plan, rover.ref, hc_room)
    await hc_room.db.rollback()  # the request's rollback does not take the event with it

    assert (limited.status_code, limited.code, limited.message) == (
        429, "rate_limited", lp.LINK_TOO_OFTEN)  # fmt: skip
    assert 1 <= int(limited.headers["Retry-After"]) <= 60
    assert tlp_streams.names().count("spawn") == LINK_STARTS_PER_MINUTE
    events = await hc_room.db.scalars(
        select(DataEvent).where(DataEvent.event_type == "rate_limit.exceeded")
    )
    payloads = [event.payload for event in events]
    assert payloads == [{"budget": "robot_link_start",
                         "retry_after_seconds": int(limited.headers["Retry-After"])}]  # fmt: skip


@pytest.mark.parametrize(
    ("error", "status", "words"),
    [
        (RemoteHostError("unreachable"), 503, "Solus could not reach the robot computer over SSH."),
        (StreamerStartError("streamer_missing"), 409, lp.STREAMER_MISSING),
        (StreamerStartError("timeout"), 503, lp.LINK_START_FAILED),
    ],
)
async def test_a_failed_launch_is_one_fixed_sentence(
    error: Exception, status: int, words: str, hc_room: World, hc_keys: dict[str, HcKey],
    tlp_hosts: TlpHosts, tlp_local: TlpLocal, tlp_streams: TlpStreams,
) -> None:  # fmt: skip
    rover = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts)
    await tlp_card(hc_room, rover.brain)
    tlp_streams.spawn_error = error
    plan = await tlp_plan(hc_room, tlp_local, rover.robot)
    runner, _ = await lp.plan_links(tlp_local, hc_room.db, tlp_actor(hc_room), plan)
    refused = await _tlp_refusal(runner, plan, rover.ref, hc_room)
    assert (refused.status_code, refused.message) == (status, words)


async def test_a_can_bus_behind_the_computer_reads_the_feed_its_link_fills(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, tlp_local: TlpLocal,
    tlp_streams: TlpStreams, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    rover = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts,
                            tlp_behind("usb_can", "vcan0", "can-driver"))  # fmt: skip
    await tlp_card(hc_room, rover.brain)
    plan = await tlp_plan(hc_room, tlp_local, rover.robot)
    can_ref = "can:vcan0"
    async with tlp_peer(monkeypatch):
        runner, routed = await lp.plan_links(tlp_local, hc_room.db, tlp_actor(hc_room), plan)
        assert routed == {rover.ref: None}
        bus = await runner.open_robot(tlp_document(plan, can_ref), project_id=hc_room.project.id,
                                      user_id=hc_room.owner.id)  # fmt: skip
        link = await runner.open_robot(
            tlp_document(plan, rover.ref), project_id=hc_room.project.id, user_id=hc_room.owner.id
        )
        try:
            assert isinstance(bus, TapConn) and tlp_streams.names().count("open_link_can") == 1
            assert link._setup.can_feeds == {"vcan0": tlp_streams.feeds[0]}
            assert await restarting(runner, [can_ref, rover.ref]) == ()
        finally:
            await link.aclose()


async def test_a_serial_board_behind_the_computer_is_read_through_the_relay_listen_only(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, tlp_local: TlpLocal,
    tlp_streams: TlpStreams,
) -> None:  # fmt: skip
    rover = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts, tlp_behind("usb_serial", "RELAY1"))
    await tlp_card(hc_room, rover.brain)
    plan = await tlp_plan(hc_room, tlp_local, rover.robot)
    runner, _ = await lp.plan_links(tlp_local, hc_room.db, tlp_actor(hc_room), plan)

    conn = await runner.open_robot(tlp_document(plan, "usb:RELAY1"), project_id=hc_room.project.id,
                                   user_id=hc_room.owner.id)  # fmt: skip

    facts = conn.device_facts
    assert facts["stamps"] == {"usb:RELAY1": "device"}
    assert "link" not in facts  # none until a servo bus's gate ends it (P12-15)
    assert tlp_streams.calls[-1] == ("open_relayed", "usb:RELAY1", hc_room.owner.id)
    assert "spawn" not in tlp_streams.names() and tlp_hosts.names()[-1] == "host"
    assert callable(tlp_streams.refused_hooks[-1])
    await conn.aclose()
    assert conn.closed


@pytest.mark.parametrize("case", ["servo_bus_not_quiet", "agent_missing"])
async def test_a_relayed_bus_that_cannot_open_says_its_fixed_sentence(
    case: str, hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts,
    tlp_local: TlpLocal, tlp_streams: TlpStreams,
) -> None:  # fmt: skip
    rover = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts, tlp_behind("usb_serial", "SERVO1"))
    await tlp_card(hc_room, rover.brain)
    if case == "servo_bus_not_quiet":  # R6's session sentence: a byte waited at the open
        tlp_streams.relayed_error = STREAMS.RemoteBusRefusedError(STREAMS.SERVO_BUS_REFUSAL)
    else:
        tlp_hosts.agent_gone = True
    plan = await tlp_plan(hc_room, tlp_local, rover.robot)
    runner, _ = await lp.plan_links(tlp_local, hc_room.db, tlp_actor(hc_room), plan)

    refused = await _tlp_refusal(runner, plan, "usb:SERVO1", hc_room)

    words = STREAMS.SERVO_BUS_REFUSAL if case == "servo_bus_not_quiet" else AGENT_MISSING
    assert refused.message == words
    assert "spawn" not in tlp_streams.names()


async def test_the_restart_check_asks_the_computer_for_a_relayed_board_and_fails_closed(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, tlp_local: TlpLocal,
    tlp_streams: TlpStreams,
) -> None:  # fmt: skip
    relays = (tlp_behind("usb_serial", "RELAY1"), tlp_behind("usb_serial", "RELAY2"))
    rover = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts, LAPTOP, *relays)
    await tlp_card(hc_room, rover.brain)
    tlp_streams.restarts = {"usb:RELAY1": True, "usb:RELAY2": OSError("gone")}
    tlp_local.restarts = {"usb:AAA"}
    plan = await tlp_plan(hc_room, tlp_local, rover.robot)
    runner, _ = await lp.plan_links(tlp_local, hc_room.db, tlp_actor(hc_room), plan)

    found = await restarting(runner, [rover.ref, "usb:AAA", "usb:RELAY1", "usb:RELAY2"])

    assert found == ("usb:AAA", "usb:RELAY1", "usb:RELAY2")  # an error counts as restarting
    asked = [call[1] for call in tlp_streams.calls if call[0] == "listen_restarts_remote"]
    assert asked == ["usb:RELAY1", "usb:RELAY2"] and "spawn" not in tlp_streams.names()


# --------------------------------------------------------------------- the process adapter


class _TlpProc:
    """A launched ssh process's pipes (real ones) and its exit."""

    def __init__(self) -> None:
        out_r, self.out_w = os.pipe()
        self.in_r, in_w = os.pipe()
        self.stdout = open(out_r, "rb", buffering=0)  # noqa: SIM115 — the adapter owns it
        self.stdin = open(in_w, "wb", buffering=0)  # noqa: SIM115
        self.code: int | None = None

    def wait(self) -> int:
        self.code = 0
        return 0


async def test_the_streamer_process_reads_and_writes_its_pipes_as_streams() -> None:
    proc = _TlpProc()
    kills: list[str] = []
    started = SimpleNamespace(proc=proc, kill_group=lambda: kills.append("kill"))
    try:
        process = await lp.streamer_link_process(started)
        os.write(proc.out_w, b"SOLUS-STREAM/1 hello\n")
        async with asyncio.timeout(WAIT_S):
            assert await process.stdout.readline() == b"SOLUS-STREAM/1 hello\n"
        process.stdin.write(b"bye\n")
        await process.stdin.drain()
        assert os.read(proc.in_r, 64) == b"bye\n"
        async with asyncio.timeout(WAIT_S):
            assert await process.wait() == 0
        process.kill_group()
        assert kills == ["kill"] and process.stdin.is_closing()
    finally:
        os.close(proc.out_w)
        os.close(proc.in_r)
        await asyncio.sleep(0)  # the pipe transports close their files on the next turn


# ------------------------------------------------- W4: one topic is streamed by one computer


def _tlp_offered(*topics: str) -> Any:
    from solus_api.livebench.robot_link import link_types as lt

    rows = [{"topic": t, "type": "std_msgs/msg/Float64", "pubs": 1} for t in topics]
    return lt.StreamerOffered.model_validate(
        {"op": "offered", "topics": rows, "refused": [], "workspace_used": False}
    )


async def test_a_topic_another_computer_of_the_session_streams_is_taken(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, tlp_local: TlpLocal,
    tlp_streams: TlpStreams,
) -> None:  # fmt: skip
    from dataclasses import replace

    rover = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts)
    await tlp_card(hc_room, rover.brain)
    plan = await tlp_plan(hc_room, tlp_local, rover.robot)
    runner, _ = await lp.plan_links(tlp_local, hc_room.db, tlp_actor(hc_room), plan)
    gate = runner._gates[rover.ref]
    other = replace(gate, ref="ssh:" + "B" * 43, brain_id=uuid.uuid4())
    started, hello = TlpStarted(tlp_streams), SimpleNamespace(cams=[], can=[])
    first = runner._setup(gate, started, lp.LINK_SEAMS).planner
    second = runner._setup(other, started, lp.LINK_SEAMS).planner

    one = await first.plan(hello, _tlp_offered("/joint_states", "/arm"))
    two = await second.plan(hello, _tlp_offered("/joint_states", "/arm/left", "/imu"))
    again = await first.plan(hello, _tlp_offered("/joint_states", "/arm"))  # its own restart

    assert [t.topic for t in one.topics] == ["/arm", "/joint_states"]
    assert [t.topic for t in two.topics] == ["/imu"]
    assert {("/joint_states", "taken"), ("/arm/left", "taken")} <= set(two.notes)
    assert [t.topic for t in again.topics] == ["/arm", "/joint_states"]
