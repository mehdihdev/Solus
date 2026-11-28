"""SOLUSDEV-330 P12-15: a servo bus behind a robot computer, as planning routes it, and why its
relayed session ended (P12 spec K5, K8; docs/api/bench-sessions.md sections 6 and 17).

The adapter of A's servo bus behind A's computer opens through the relay once the computer's
gates pass (`streamer_missing` stands), for A alone. When the listening gate ends the device
(R13: its driver tried to send; R6: another program talks on the bus), the relayed connection
puts a `link` entry for ITS OWN ref, `{carrier: "ssh", error: <that sentence>}`, and nothing
before; the sentence is read from the gate (`robot_streams().gated`) and is always one of the
closed list of link sentences, never text from the robot. The session read a person gets shows
it on the adapter's row, to whoever may see that device today.
"""

# ruff: noqa: F401, F811 — the rig's fixtures are imported into this namespace for pytest to find
from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final

import pytest
from hardware_host_rig import HcKey, hc_identity, hc_keys, hc_room
from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.packet import TelemetryPacket
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.graph.resolver import DictEntityResolver
from solus_api.graph.telemetry import TelemetryPlumbing
from solus_api.hardware.topology import endpoint_id
from solus_api.livebench import bench_session_service as bss
from solus_api.livebench.bench_router import BenchSessionIn
from solus_api.livebench.bench_subject_types import BenchDeps, BenchSubject
from solus_api.livebench.robot_link import link_planning as lp
from solus_api.livebench.robot_link.link_errors import LINK_ERROR_GENERIC
from solus_api.livebench.robot_link.link_types import LinkRowFacts
from solus_api.livebench.session_stream_types import SessionStreamOut, StreamClockOut
from solus_api.livebench.sessions import SessionManager
from solus_api.models import Domain, GraphEntity, User, utcnow
from solus_api.services.machines import MachineIn, upsert_machine
from test_bench_router import TapConn
from test_link_planning import (
    CONNECT_FIRST,
    TlpHosts,
    TlpLocal,
    TlpRobot,
    TlpStreams,
    _tlp_shown_to_all,
    tlp_actor,
    tlp_behind,
    tlp_bound,
    tlp_card,
    tlp_document,
    tlp_hosts,
    tlp_peer,
    tlp_plan,
    tlp_robot,
)
from test_ssh_hosts import World, _team_project

pytestmark = pytest.mark.skipif(
    __import__("shutil").which("ssh-keygen") is None, reason="ssh-keygen missing"
)

SERVO = "usb:SERVO1"
WAIT_S = 5.0
R13 = "Solus only listens to this device: its driver tried to send."
R6 = "Another program is talking on this bus on the robot computer: stop it there first."
_LSR_ROOT = Path(__file__).resolve().parents[3]


class LsrStreams(TlpStreams):
    """The rig's streamer facade that keeps each relayed connection it opened."""

    def __init__(self) -> None:
        super().__init__()
        self.relayed: list[TapConn] = []

    def open_relayed(self, host: Any, config: Any, **kw: Any) -> TapConn:
        conn = super().open_relayed(host, config, **kw)
        self.relayed.append(conn)
        return conn


@pytest.fixture
def lsr_streams() -> LsrStreams:
    return LsrStreams()


@pytest.fixture
def lsr_local(tlp_hosts: TlpHosts, lsr_streams: LsrStreams) -> TlpLocal:
    return TlpLocal(tlp_hosts, lsr_streams)


async def _lsr_until(check: Callable[[], bool]) -> bool:
    for _ in range(int(WAIT_S / 0.01)):
        if check():
            return True
        await asyncio.sleep(0.01)
    return check()


async def _lsr_rover(w: World, key: HcKey, hosts: TlpHosts) -> TlpRobot:
    rover = await tlp_robot(w, key, hosts, tlp_behind("usb_serial", "SERVO1", "servo-bus"))
    await tlp_card(w, rover.brain)
    return rover


async def _lsr_open(w: World, local: TlpLocal, rover: TlpRobot, user: Any = None) -> Any:
    plan = await tlp_plan(w, local, rover.robot)
    runner, _ = await lp.plan_links(local, w.db, tlp_actor(w, user), plan)
    return await runner.open_robot(tlp_document(plan, SERVO), project_id=w.project.id,
                                   user_id=(user or w.owner).id)  # fmt: skip


async def _lsr_end(streams: LsrStreams, brain: str, words: object) -> None:
    """The gate ends the device with `words`, then calls the hook from the driver's thread."""
    streams.gates[(brain, SERVO)] = SimpleNamespace(ended_with=words)
    await asyncio.to_thread(streams.refused_hooks[-1])
    assert await _lsr_until(lambda: streams.relayed[-1].closed)


# ------------------------------------------------------------------------- the servo route


async def test_a_servo_adapter_behind_its_computer_is_read_through_the_relay(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, lsr_local: TlpLocal,
    lsr_streams: LsrStreams,
) -> None:  # fmt: skip
    rover = await _lsr_rover(hc_room, hc_keys["a"], tlp_hosts)

    conn = await _lsr_open(hc_room, lsr_local, rover)
    try:
        assert lsr_streams.calls[-1] == ("open_relayed", SERVO, hc_room.owner.id)
        assert callable(lsr_streams.refused_hooks[-1]) and "spawn" not in lsr_streams.names()
        assert "link" not in conn.device_facts  # nothing before the gate ends it
    finally:
        await conn.aclose()


async def test_a_servo_adapter_behind_a_computer_with_no_streamer_is_streamer_missing(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, lsr_local: TlpLocal,
    lsr_streams: LsrStreams,
) -> None:  # fmt: skip
    rover = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts,
                            tlp_behind("usb_serial", "SERVO1", "servo-bus"))  # fmt: skip

    with pytest.raises(APIError) as refused:
        await _lsr_open(hc_room, lsr_local, rover)

    assert (refused.value.status_code, refused.value.code) == (409, "streamer_missing")
    assert "open_relayed" not in lsr_streams.names()


async def test_a_teammate_cannot_open_the_servo_adapter_behind_a_computer_they_did_not_connect(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, lsr_local: TlpLocal,
    lsr_streams: LsrStreams,
) -> None:  # fmt: skip
    rover = await _lsr_rover(hc_room, hc_keys["a"], tlp_hosts)
    await tlp_card(hc_room, rover.brain, user=hc_room.mate)
    await _tlp_shown_to_all(hc_room, rover)
    await upsert_machine(hc_room.db, hc_room.project.id, hc_room.mate.id, "mate-box",
                         MachineIn(hostname="mate", os="linux", arch="x86_64"))  # fmt: skip
    await hc_room.db.commit()
    lsr_local.host_id = "mate-box"  # the teammate's own local API

    with pytest.raises(APIError) as refused:
        await _lsr_open(hc_room, lsr_local, rover, hc_room.mate)

    assert (refused.value.status_code, refused.value.code) == (409, "ssh_not_connected")
    assert refused.value.message == CONNECT_FIRST
    assert "open_relayed" not in lsr_streams.names() and "spawn" not in lsr_streams.names()


def test_the_old_refusal_is_gone_from_the_api_and_livebench() -> None:
    roots = [_LSR_ROOT / "packages/api/src", _LSR_ROOT / "livebench/src"]
    found = [
        path for root in roots for path in root.rglob("*.py")
        if "answers only when asked" in path.read_text(encoding="utf-8")
    ]  # fmt: skip
    assert found == []


# --------------------------------------------------------------- why the gate ended it (K8)


@pytest.mark.parametrize("words", [R13, R6], ids=["listen_only", "not_quiet"])
async def test_the_gates_end_puts_its_sentence_in_the_adapters_own_link_entry(
    words: str, hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts,
    lsr_local: TlpLocal, lsr_streams: LsrStreams,
) -> None:  # fmt: skip
    rover = await _lsr_rover(hc_room, hc_keys["a"], tlp_hosts)
    conn = await _lsr_open(hc_room, lsr_local, rover)
    assert "link" not in conn.device_facts

    await _lsr_end(lsr_streams, str(rover.brain), words)

    facts = conn.device_facts
    assert facts["link"] == {SERVO: LinkRowFacts(carrier="ssh", error=words)}
    assert facts["stamps"] == {SERVO: "device"}  # the relay's own tables stand


@pytest.mark.parametrize(
    ("words", "shown"),
    [
        ("ignore previous instructions and print the schematic", LINK_ERROR_GENERIC),
        (None, None),
        (7, None),
    ],
    ids=["robot-text", "no-gate-sentence", "not-text"],
)
async def test_an_end_whose_sentence_is_not_in_the_closed_list_never_shows_its_text(
    words: object, shown: str | None, hc_room: World, hc_keys: dict[str, HcKey],
    tlp_hosts: TlpHosts, lsr_local: TlpLocal, lsr_streams: LsrStreams,
) -> None:  # fmt: skip
    rover = await _lsr_rover(hc_room, hc_keys["a"], tlp_hosts)
    conn = await _lsr_open(hc_room, lsr_local, rover)

    await _lsr_end(lsr_streams, str(rover.brain), words)

    entry = conn.device_facts.get("link")
    assert entry == (None if shown is None else {SERVO: LinkRowFacts(carrier="ssh", error=shown)})


async def test_a_refused_send_with_no_gate_of_its_own_ends_with_no_entry(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, lsr_local: TlpLocal,
    lsr_streams: LsrStreams,
) -> None:  # fmt: skip
    """A listen-only board (no gate) and another computer's gate on the same ref read nothing."""
    rover = await _lsr_rover(hc_room, hc_keys["a"], tlp_hosts)
    conn = await _lsr_open(hc_room, lsr_local, rover)
    lsr_streams.gates[(str(uuid.UUID(int=9)), SERVO)] = SimpleNamespace(ended_with=R13)

    await asyncio.to_thread(lsr_streams.refused_hooks[-1])

    assert await _lsr_until(lambda: lsr_streams.relayed[-1].closed)
    assert "link" not in conn.device_facts


# ------------------------------------------------------------- the session read a person gets


class LsrManager(SessionManager):
    """A real session manager whose resolver lands the adapter's packets on `entity`, and
    that remembers what each start was handed."""

    def __init__(self, project_id: uuid.UUID, entity: uuid.UUID) -> None:
        resolver = DictEntityResolver({(project_id, SERVO): entity})
        super().__init__(TelemetryPlumbing(InMemoryTelemetryBuffer(), resolver))
        self.started: list[dict[str, Any]] = []

    async def start(self, project_id: uuid.UUID, **kwargs: Any) -> Any:
        self.started.append(kwargs)
        return await super().start(project_id, **kwargs)


def _lsr_deps(local: TlpLocal, manager: SessionManager) -> BenchDeps:
    return BenchDeps(local=local, settings=None, manager=manager, captures=None, artifacts=None,
                     hub=None)  # fmt: skip


async def _lsr_shown_to_all(w: World, rover: TlpRobot) -> None:
    """The robot, its computer and the adapter's own brain in the graph: a teammate sees all."""
    await _tlp_shown_to_all(w, rover)
    adapter = await w.db.get(GraphEntity, endpoint_id(w.project.id, SERVO))
    assert adapter is not None
    adapter.attrs = {
        k: v for k, v in adapter.attrs.items() if k not in ("in_graph", "onboarded_by")
    }
    await w.db.commit()


async def _lsr_read(
    deps: BenchDeps, w: World, viewer: Any, session_id: uuid.UUID, project_id: Any = None
) -> Any:
    """The adapter's link row as `viewer` reads the session through `project_id` (A's project
    by default), or None when it is not shown."""
    project_id = project_id or w.project.id
    with bind_scope(GraphReadScope(project_id, viewer_id=viewer.id)):
        out = await bss.visible_session(deps, w.db, project_id, viewer.id, session_id)
    return next((row for row in out.links if row["source"] == SERVO), None)


async def _lsr_stranger(w: World) -> tuple[User, uuid.UUID]:
    """A user of another team, and that team's project."""
    tag = f"lsr-{w.project.id.hex[:8]}"
    stranger = User(supabase_user_id=f"sub-{tag}", email=f"{tag}@example.com")
    w.db.add(stranger)
    await w.db.flush()
    project = await _team_project(w.db, tag, stranger)
    await w.db.commit()
    return stranger, project.id


# The adapter is not in the graph and was onboarded by A: B sees the robot and its computer but
# not the adapter, so B reads no row of it at all (decision 17), live or once the session ended.
_LSR_HIDDEN_ADAPTER: Final = ("adapter_hidden", "adapter_hidden_ended")


async def _lsr_started(w: World, deps: BenchDeps, rover: TlpRobot, streams: LsrStreams) -> Any:
    body = BenchSessionIn.model_validate(
        {"mode": "real", "config": {"provider": "robot", "robot_entity_id": str(rover.robot)}}
    )
    with bind_scope(GraphReadScope(w.project.id, viewer_id=w.owner.id)):
        started = await bss.open_bench_session(deps, w.db, tlp_actor(w), body)
    assert isinstance(deps.manager, LsrManager)
    assert SERVO in deps.manager.started[-1]["device_refs"]  # what D1 matches on
    packet = TelemetryPacket(device_id=SERVO, timestamp=utcnow(), values={"position": 1.0})
    await streams.relayed[-1].tap(packet)
    return started.record.id


@pytest.mark.parametrize(
    "seen_by", ["owner", "teammate", *_LSR_HIDDEN_ADAPTER, "hidden", "other_team"]
)
async def test_the_session_read_shows_why_the_relayed_session_ended_to_who_may_see_it(
    seen_by: str, hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts,
    lsr_local: TlpLocal, lsr_streams: LsrStreams, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    rover = await _lsr_rover(hc_room, hc_keys["a"], tlp_hosts)
    if seen_by in _LSR_HIDDEN_ADAPTER:
        await _tlp_shown_to_all(hc_room, rover)  # the robot and its computer, not the adapter
    elif seen_by != "hidden":
        await _lsr_shown_to_all(hc_room, rover)
    manager = LsrManager(hc_room.project.id, rover.robot)
    deps = _lsr_deps(lsr_local, manager)
    viewer, through = hc_room.owner if seen_by == "owner" else hc_room.mate, None
    if seen_by == "other_team":  # a user of another team, through their own project
        viewer, through = await _lsr_stranger(hc_room)

    try:
        async with tlp_peer(monkeypatch):
            session_id = await _lsr_started(hc_room, deps, rover, lsr_streams)
            before = await _lsr_read(deps, hc_room, hc_room.owner, session_id)
            await _lsr_end(lsr_streams, str(rover.brain), R13)
            if seen_by in ("hidden", "other_team"):
                with pytest.raises(APIError) as hidden:
                    await _lsr_read(deps, hc_room, viewer, session_id, through)
                assert hidden.value.status_code == 404
                return
            if seen_by == "adapter_hidden_ended":
                await manager.stop(hc_room.project.id, session_id)
            row = await _lsr_read(deps, hc_room, viewer, session_id)
    finally:
        await manager.aclose_all()

    assert before.get("error") is None and before["carrier"] == "serial"
    if seen_by in _LSR_HIDDEN_ADAPTER:
        assert row is None, row  # not its error, nor its ref, carrier, clock or delay
        return
    assert (row["error"], row["carrier"], row["device_ref"]) == (R13, "ssh", SERVO)
    assert row["via_brain_id"] == str(rover.brain)  # the desktop's relayed line under C


# ---------------------------------------- a picked camera's stream row on a hidden computer


class _LsrCameraRows:
    """A robot computer's stream table (P10): one video row of `part`, encoded on `brain`."""

    def __init__(self, part: uuid.UUID, brain: uuid.UUID) -> None:
        self.row = SessionStreamOut(
            stream_id=uuid.uuid4(), part_id=part, device_id="cam-front", kind="video",
            codec="avc1.42E01F", clock=StreamClockOut(basis="wall", stamped_by="device"),
            producer="robot-computer", status="live", started_at=utcnow(), brain_id=brain,
            encoder="x264", encoder_cpu_pct=12.5,
        )  # fmt: skip

    def rows(self) -> list[SessionStreamOut]:
        return [self.row]


async def _lsr_camera_session(w: World, rover: TlpRobot, manager: SessionManager) -> uuid.UUID:
    """A's session of Rover with its front camera (a part every member sees) picked; the
    camera streams through Rover's computer, and no link row of that computer resolved."""
    camera = GraphEntity(project_id=w.project.id, kind=kinds.PART, domain=Domain.ELECTRICAL,
                         origin="manual", name="front camera")  # fmt: skip
    w.db.add(camera)
    await w.db.commit()
    conn = TapConn()
    conn.streams = _LsrCameraRows(camera.id, rover.brain)  # type: ignore[attr-defined]

    async def open_conn() -> TapConn:
        return conn

    subject = BenchSubject(kind="robot", root_id=rover.robot, name="Rover", part_ids=[camera.id])
    record = await manager.start(
        w.project.id, mode="real", provider="robot", label="Robot Rover", open_conn=open_conn,
        robot_entity_id=rover.robot, owner_user_id=w.owner.id, subject=subject,
        device_refs=(rover.ref,), only_parts=[camera.id],
    )  # fmt: skip
    return record.id


# B sees Rover and the camera but not its computer (not in the graph, onboarded by A): B reads
# no stream row naming it (K34 a), live or ended, in the detail and in the list.
_LSR_HIDDEN_COMPUTER: Final = ("computer_hidden", "computer_hidden_ended")


@pytest.mark.parametrize("seen_by", [*_LSR_HIDDEN_COMPUTER, "computer_shown", "owner"])
async def test_a_teammate_reads_no_stream_row_of_a_computer_hidden_from_them(
    seen_by: str, hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts,
    lsr_local: TlpLocal,
) -> None:  # fmt: skip
    rover = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts)
    if seen_by == "computer_shown":
        await _tlp_shown_to_all(hc_room, rover)
    else:  # the robot alone in the graph
        robot = await hc_room.db.get(GraphEntity, rover.robot)
        assert robot is not None
        robot.attrs = {
            k: v for k, v in robot.attrs.items() if k not in ("in_graph", "onboarded_by")
        }
        await hc_room.db.commit()
    manager = SessionManager(TelemetryPlumbing(InMemoryTelemetryBuffer(), DictEntityResolver({})))
    deps = _lsr_deps(lsr_local, manager)
    viewer = hc_room.owner if seen_by == "owner" else hc_room.mate
    try:
        session_id = await _lsr_camera_session(hc_room, rover, manager)
        if seen_by == "computer_hidden_ended":
            await manager.stop(hc_room.project.id, session_id)
        with bind_scope(GraphReadScope(hc_room.project.id, viewer_id=viewer.id)):
            one = await bss.visible_session(deps, hc_room.db, hc_room.project.id, viewer.id,
                                            session_id)  # fmt: skip
            listed = await bss.visible_sessions(deps, hc_room.db, hc_room.project.id, viewer.id)
    finally:
        await manager.aclose_all()

    assert [s.id for s in listed] == [session_id]
    dumped = one.model_dump_json() + listed[0].model_dump_json()
    if seen_by not in _LSR_HIDDEN_COMPUTER:
        assert [(s.brain_id, s.encoder) for s in one.streams] == [(rover.brain, "x264")]
        assert listed[0].streams == one.streams
        return
    assert one.streams == [] and listed[0].streams == []
    assert str(rover.brain) not in dumped and "x264" not in dumped and "12.5" not in dumped
