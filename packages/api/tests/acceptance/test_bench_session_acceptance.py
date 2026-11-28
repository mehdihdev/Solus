"""SOLUSDEV-330 P4-21 — the P4 server acceptance: record, stop, what SOL writes, through the routes.

Every scenario but one replays a capture of `livebench/tests/fixtures` (the replay root) through
`POST /bench/sessions`, records it with `POST /bench/runs`, stops it and reads what P4 keeps:

    open_replay -> the lb06 driver -> part routing -> the session tap -> the capture (the sample,
    the overview, the full-rate MCAP segments) -> the final save -> the write-up -> the routes

The transport is gated as in the P3 acceptance (`test_bench_clock_acceptance.py`): it hands over
only the frames a test has released, each arriving at the axis's anchor plus its frame time; the
anchor is the real present, so placed times are today's. Each session starts its frames one second
after the last, so one shared arrival clock only runs forward. Scenario 3 has no capture holding
a `cam_temp` channel under the replay root (and `livebench/**` is not edited), so it taps a
session as the P3 acceptance's scenario 7 does.

Model calls are scripted only: the write-up's `complete` is a scripted provider (it stands in for
the gateway, so the gateway logs no `model call start` line, checked per scenario) and the stopped
notice's runner a counted one. Each scenario prints the scripted calls it made.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import pytest
from fastapi import FastAPI
from fixtures.fake_arm import FakeArm, seed_fake_arm
from fixtures.fake_systems import FakeSolSystems
from fixtures.session_clocks import FrameArrivalClock
from httpx import AsyncClient
from livebench.hardware import replay as replay_module
from livebench.hardware.channel import Channel, Frame, Opener
from livebench.hardware.replay import Recording, load_recording
from solus_api.agent.runtime import LlmRunner
from solus_api.connectors.httpcache import InMemoryCacheStore
from solus_api.connectors.secrets import InMemorySecretStore
from solus_api.graph import findings as graph_findings
from solus_api.graph import kinds
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.edges import write_edge
from solus_api.graph.packet import TelemetryPacket
from solus_api.graph.read_scope import system_view
from solus_api.graph.resolver import CachingEntityResolver, DbEntityResolver
from solus_api.graph.telemetry import TelemetryPlumbing
from solus_api.hardware.config import (
    BrainIdentity,
    BusMapEntry,
    EntityHardwareConfig,
    FieldProvenance,
    PartConfig,
    PortableTransportBinding,
    ProtocolBinding,
    ProvenanceRecord,
    TelemetryChannel,
    TransportKind,
    part_ref,
)
from solus_api.hardware.store import put_entity_config
from solus_api.livebench.bench_router import BenchEventRing
from solus_api.livebench.bench_subject_types import BenchSubject
from solus_api.livebench.findings.envelopes import EnvelopeCache
from solus_api.livebench.findings.rules import SIGNAL_RULES
from solus_api.livebench.findings.window_evaluator import WindowEvaluator
from solus_api.livebench.runs import capture as capture_module
from solus_api.livebench.runs import run_recording_service, snapshot
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.capture import RunCaptureManager
from solus_api.livebench.runs.recording_reader import ReadTally, iter_segment
from solus_api.livebench.runs.run_signal_reader import segment_fetcher
from solus_api.livebench.runs.write_up import WriteUpWriter
from solus_api.livebench.sessions import SessionManager, SessionView
from solus_api.models import Domain, GraphEntity, SolMode, User, utcnow
from solus_api.routers import sol, sol_bench_notice
from solus_contracts.relations import EdgeOrigin, RelationType
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_bench_clock_acceptance import SERVOS  # type: ignore[import-not-found]  # off mypy's path
from test_in_graph import _Team, _team
from test_run_file_routes import _trf_read, _trf_topics
from test_run_subject import _lone_part
from test_sessions import FakeConn
from test_sol import _create_conversation
from test_sol_bench_notice_write_up import _tnw_open_gate, _tnw_said, _TnwModel
from test_stall_replay import FIXTURES, PARTS, RECORDING, _Parked, _replay_body
from test_write_up import _TwuModel

if not TYPE_CHECKING:  # siblings are on pytest's path, not mypy's: autouse, this module too
    from test_sim_acceptance import _no_real_provider as _no_real_provider
Maker = async_sessionmaker[AsyncSession]

LINES: Final = "serial_lb06_lines.json"
SINCE_BOOT: Final = "serial_lb06_since_boot.json"
#: The board capture: one line a frame at 100 Hz for a second, three signals, its own identity.
BOARD: Final[Recording] = load_recording(FIXTURES / LINES)
BOARD_REF: Final = f"usb:{BOARD.identity.binding}"
BOARD_PART_REF: Final = part_ref(BOARD_REF, "0")
BOARD_SIGNALS: Final = (
    ("battery.voltage", "V"),
    ("left.velocity", "m/s"),
    ("right.velocity", "m/s"),
)
#: Record is pressed this far into the board capture: past the session clock's first hold (8
#: packets over 0.5 s, R9), so every packet before it has been placed, and between two frames.
BOARD_RECORD_AT: Final = 0.605
#: The board's lines from Record to the capture's end: what a board run records of a device.
BOARD_RECORDED: Final = sum(
    f.payload.count(b"\n") for f in BOARD.frames if f.at_s > BOARD_RECORD_AT
)
ROVER_NAME: Final = "Desk rover"
BOARD_PART: Final = "drive board"
#: The stall capture: servo 3 stalls 5 s into it (`make_fake_arm_stall.py`); Record at 1 s.
STALL_ONSET_MS: Final = 5000
STALL_RECORD_AT: Final = 1
CAM_REF: Final = "usb:ENCLOSURE-0001"
CAM_PART: Final = "enclosure board"
DRIVER_ID: Final = "lb06"
#: A reply that words the first fact (the board's signal count) of a one-part session. Unless a
#: scenario sets one, the scripted provider answers `{}`: no line parses, the fixed lines stand,
#: and it is still one counted `summary` call (6.B11).
WORDED: Final = json.dumps(
    {"blocks": {"what_happened": [{"text": "drive board recorded 3 signals.", "refs": ["f1"]}]}}
)
SAVED: Final = "Session saved. I wrote this from what the session had: {parts}."
COMPARED: Final = "There is an earlier session, so I compared them."
SETTLE: Final = 15.0
WITHIN: Final = 50  # ms
GATEWAY_LOGGER: Final = "solus.orchestration.gateway"
START_LINE: Final = "model call start"
_BSA_SET: Final = ProvenanceRecord(by=FieldProvenance.USER)
_BSA_REPORT: list[tuple[str, int, str]] = []


@pytest.fixture(scope="session", autouse=True)
def _bsa_print_report(request: pytest.FixtureRequest) -> Iterator[None]:
    yield
    reporter: Any = request.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is None or not _BSA_REPORT:
        return
    lines = [f"  {name:<30} scripted calls {made}  {note}" for name, made, note in _BSA_REPORT]
    for line in ("", "P4-21 session acceptance", *lines):
        reporter.write_line(line)


@pytest.fixture(autouse=True)
def _bsa_gateway_lines(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=GATEWAY_LOGGER)


def _bsa_told(caplog: pytest.LogCaptureFixture, scenario: str, made: int, note: str) -> None:
    """The scenario's scripted calls, printed at the end; the gateway itself made none."""
    real = sum(1 for r in caplog.records if r.getMessage().startswith(START_LINE))
    _BSA_REPORT.append((scenario, made, note))
    assert real == 0, scenario


async def _bsa_until(
    done: Callable[[], bool], what: str, seconds: float = 30, state: Callable[[], object] = str
) -> None:
    deadline = time.monotonic() + seconds
    while not done():
        if time.monotonic() > deadline:
            pytest.fail(f"timed out waiting for {what}: {state()}")
        await asyncio.sleep(0.005)


# ---------------------------------------------------------------------------- the gated transport


@dataclass
class _BsaFeed:
    """One session's frames: how many the test released, how many its channel took, and where
    on the shared arrival clock its frame 0 arrives."""

    offset: float
    allowed: int = 0
    taken: int = 0


class _BsaGate:
    def __init__(self, anchor: datetime) -> None:
        self.arrivals = FrameArrivalClock(anchor)
        self.feed = _BsaFeed(0.0)


class _BsaChannel:
    """The real replay channel behind its session's feed: each frame it hands over arrives at
    the feed's offset plus the frame's recorded time."""

    def __init__(self, inner: Channel, gate: _BsaGate, times: list[float]) -> None:
        self.kind, self.identity = inner.kind, inner.identity
        self._inner, self._arrivals, self._feed, self._times = (
            inner,
            gate.arrivals,
            gate.feed,
            times,
        )

    def recv(self, max_bytes: int = 4096) -> Frame | None:
        feed = self._feed
        if feed.taken >= feed.allowed:
            time.sleep(0.002)
            return None
        feed.taken += 1
        self._arrivals.move_to(feed.offset + self._times[feed.taken - 1])
        return self._inner.recv(max_bytes)

    def send(self, frame: Frame) -> None:
        self._inner.send(frame)

    def flush_input(self) -> None:
        self._inner.flush_input()

    def close(self) -> None:
        self._inner.close()


def _bsa_gate_transport(monkeypatch: pytest.MonkeyPatch, gate: _BsaGate) -> None:
    real = replay_module.replay_opener

    def gated(recording: Recording, *, realtime: bool = False) -> Opener:
        opener, times = real(recording, realtime=realtime), [f.at_s for f in recording.frames]
        return lambda binding, params: _BsaChannel(opener(binding, params), gate, times)

    monkeypatch.setattr(replay_module, "replay_opener", gated)


# ---------------------------------------------------------------------------- the bench


@dataclass
class _BsaBench:
    """The app's routes over a session manager, capture manager and write-up writer of the
    test's own, in a team of Alice (who records) and Bob (a teammate)."""

    client: AsyncClient
    team: _Team
    alice_headers: dict[str, str]
    bob_headers: dict[str, str]
    maker: Maker
    buffer: InMemoryTelemetryBuffer
    manager: SessionManager
    captures: RunCaptureManager
    writer: WriteUpWriter
    model: _TwuModel
    gate: _BsaGate
    anchor: datetime
    views: list[SessionView]
    ttl: int
    session_id: uuid.UUID = field(default_factory=uuid.uuid4)
    times: list[float] = field(default_factory=list)
    #: each frame's time and the lines it ends
    lines: list[tuple[float, int]] = field(default_factory=list)
    per_line: int = 1
    #: seconds of the axis so far: its present is `anchor` plus this
    at: float = 0.0

    @property
    def project(self) -> uuid.UUID:
        return self.team.project_id

    @property
    def alice(self) -> uuid.UUID:
        return self.team.alice_id

    def url(self, *parts: str) -> str:
        return self.team.url("bench", *parts)

    def now(self) -> datetime:
        return self.anchor + timedelta(seconds=self.at)

    async def replay(self, robot: uuid.UUID, recording: str, *, per_line: int) -> None:
        """A replay session of `recording` as `robot`, its frame 0 a second after the present;
        `per_line` packets come of each line (one a part the line names)."""
        self.gate.feed = _BsaFeed(offset=float(math.ceil(self.at)) + 1)
        self.at, self.per_line = self.gate.feed.offset, per_line
        frames = load_recording(FIXTURES / recording).frames
        self.times = [frame.at_s for frame in frames]
        self.lines = [(frame.at_s, frame.payload.count(b"\n")) for frame in frames]
        body = _replay_body(robot, recording)
        started = await self.client.post(
            self.url("sessions"), headers=self.alice_headers, json=body
        )
        assert started.status_code == 201, started.text
        self.session_id = uuid.UUID(started.json()["data"]["id"])

    def taken(self) -> int:
        counts = self.manager.get(self.project, self.session_id).counts
        return int(counts["ingested"]) + int(counts["unresolved"])

    async def release(self, until: float) -> None:
        """Hand over the frames recorded before `until` s; wait until the session took them."""
        feed = self.gate.feed
        feed.allowed = sum(1 for at in self.times if at < until)
        self.at = feed.offset + until
        want = sum(ended for at, ended in self.lines if at < until) * self.per_line
        await _bsa_until(
            lambda: feed.taken >= feed.allowed and self.taken() >= want,
            f"{want} packets in",
            state=lambda: (feed, self.manager.get(self.project, self.session_id)),
        )

    async def record(self, name: str) -> str:
        body = {"session_ids": [str(self.session_id)], "name": name}
        started = await self.client.post(self.url("runs"), headers=self.alice_headers, json=body)
        assert started.status_code == 201, started.text
        return str(started.json()["data"]["id"])

    async def stop(self, run_id: str, *, settle: bool = True) -> None:
        stopped = await self.client.post(
            self.url("runs", run_id, "stop"), headers=self.alice_headers
        )
        assert stopped.status_code == 200, stopped.text
        if settle:
            await self.writer.settled(uuid.UUID(run_id), SETTLE)

    async def end_session(self) -> None:
        url = self.url("sessions", str(self.session_id), "stop")
        assert (await self.client.post(url, headers=self.alice_headers)).status_code == 200

    async def detail(self, run_id: str, headers: dict[str, str] | None = None) -> dict[str, Any]:
        read = await self.client.get(
            self.url("runs", run_id), headers=headers or self.alice_headers
        )
        assert read.status_code == 200, read.text
        data: dict[str, Any] = read.json()["data"]
        return data

    async def calls_on(self, run_id: str) -> dict[str, int]:
        async with self.maker() as db:
            row = await db.get(GraphEntity, uuid.UUID(run_id))
            assert row is not None
            return dict(row.attrs.get("model_calls") or {})


@pytest.fixture
async def bsa(
    app: FastAPI,
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> AsyncIterator[_BsaBench]:
    assert app.state.bench_local is not None, "livebench is not installed"
    maker: Maker = async_sessionmaker(engine, expire_on_commit=False)
    team = await _team(client, alice_headers, bob_headers)
    async with maker() as db:  # Expert reads the fixed lines alone
        await db.execute(update(User).values(sol_mode=SolMode.EXPERT))
        await db.commit()
    anchor = utcnow().replace(microsecond=0)
    buffer = InMemoryTelemetryBuffer()
    plumbing = TelemetryPlumbing(buffer, CachingEntityResolver(DbEntityResolver(maker)))
    gate, views = _BsaGate(anchor), list[SessionView]()
    manager = SessionManager(
        plumbing, evaluator_factory=lambda view: _Parked(views), clock=gate.arrivals.clock
    )
    artifacts, ttl = app.state.artifact_store, app.state.settings.artifact_ttl_seconds
    captures = RunCaptureManager(maker, artifacts, manager, spool_dir=tmp_path / "spool")
    plumbing.capture_sink = captures.ingest
    model = _TwuModel()
    secrets = InMemorySecretStore()
    writer = WriteUpWriter(model, maker, artifacts, secrets, None, None, ttl_seconds=ttl)
    captures.on_stopped = writer.schedule
    app.state.telemetry_plumbing, app.state.bench_sessions = plumbing, manager
    app.state.bench_runs, app.state.write_ups = captures, writer
    app.state.settings.bench_replay_root = FIXTURES
    _bsa_gate_transport(monkeypatch, gate)
    bench = _BsaBench(
        client, team, alice_headers, bob_headers, maker, buffer, manager, captures, writer,
        model, gate, anchor, views, ttl,
    )  # fmt: skip
    # a recording's start, checkpoints and stop, and a finding's sightings, read the axis's present
    for module in (snapshot, run_recording_service, capture_module, graph_findings):
        monkeypatch.setattr(module, "utcnow", bench.now)
    yield bench
    if model.gate is not None:
        model.gate.set()
    await captures.aclose()
    await writer.aclose()
    await manager.aclose_all()


async def _bsa_board(bench: _BsaBench, claimed: Sequence[tuple[str, str]]) -> uuid.UUID:
    """A one-board robot of the board capture's identity: one part at address 0 claiming
    `claimed`; a signal it does not claim keeps the board's own key, which no entity holds."""
    project = bench.project
    async with bench.maker() as db:
        robot = _bsa_entity(project, kinds.PHYSICAL_ROBOT, Domain.PROJECT, ROVER_NAME)
        part = _bsa_entity(project, kinds.PART, Domain.ELECTRICAL, BOARD_PART, BOARD_PART_REF)
        db.add_all([robot, part])
        await db.flush()
        binding = PortableTransportBinding(
            kind=TransportKind.USB_SERIAL, binding=BOARD.identity.binding
        )
        identity = BrainIdentity(binding=binding, protocol=ProtocolBinding(driver_id=DRIVER_ID))
        bus = BusMapEntry(protocol=DRIVER_ID, address="0", part_entity_id=part.id)
        held = {"identity": _BSA_SET, "bus_map": _BSA_SET}
        config = EntityHardwareConfig(
            entity_id=robot.id, identity=[identity], bus_map=[bus], provenance=held
        )
        await put_entity_config(db, project, robot, config, expected_version=0, created_by=None)
        channels = [TelemetryChannel(name=name, unit=unit) for name, unit in claimed]
        config = EntityHardwareConfig(
            entity_id=part.id,
            component=PartConfig(telemetry=channels),
            provenance={"component": _BSA_SET},
        )
        await put_entity_config(db, project, part, config, expected_version=0, created_by=None)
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
        await db.commit()
        return robot.id


def _bsa_entity(
    project: uuid.UUID, kind: str, domain: Domain, name: str, ref: str | None = None
) -> GraphEntity:
    return GraphEntity(
        id=uuid.uuid4(),
        project_id=project,
        kind=kind,
        domain=domain,
        origin="manual",
        name=name,
        external_ref=ref,
        attrs={"fake": True},
    )


async def _bsa_arm(bench: _BsaBench) -> FakeArm:
    async with bench.maker() as db:
        arm = await seed_fake_arm(db, bench.project, user_id=None)
        await db.commit()
    return arm


async def _bsa_board_run(
    bench: _BsaBench, robot: uuid.UUID, name: str, *, per_line: int = 1, settle: bool = True
) -> str:
    """The board capture replayed, recorded from `BOARD_RECORD_AT` to its end, stopped (its
    write-up settled unless `settle` is False) and its session ended: the run."""
    await bench.replay(robot, LINES, per_line=per_line)
    await bench.release(BOARD_RECORD_AT)
    run_id = await bench.record(name)
    await bench.release(1.0)
    await bench.stop(run_id, settle=settle)
    await bench.end_session()
    return run_id


def _bsa_lines(write_up: dict[str, Any], block: str) -> list[str]:
    return [line["text"] for line in write_up["blocks"][block] or []]


def _bsa_devices(manifest: dict[str, Any]) -> set[str]:
    return {row["device_id"] for row in manifest["overview"]}


# ---------------------------------------------------------------------------- 1 to 3: what is kept


async def test_1_one_sensor_is_one_row_with_no_comparison_and_one_summary_call(
    bsa: _BsaBench, caplog: pytest.LogCaptureFixture
) -> None:
    bench = bsa
    bench.model.replies = [WORDED]
    robot = await _bsa_board(bench, BOARD_SIGNALS)

    run_id = await _bsa_board_run(bench, robot, "Desk 1")
    run = await bench.detail(run_id)

    manifest, summary, recording = run["manifest"], run["summary"], run["recording"]
    assert manifest["schema_version"] == 3 and summary["status"] == "completed"
    assert _bsa_devices(manifest) == {BOARD_PART_REF}  # one device: one timeline row
    assert sorted(row["signal"] for row in manifest["overview"]) == [n for n, _ in BOARD_SIGNALS]
    assert [part["name"] for part in manifest["parts"]] == [BOARD_PART]
    assert manifest["sensors"] == []  # no video row
    assert recording["mode"] == "full" and recording["segments"]
    assert recording["written"] == summary["recorded_count"] == BOARD_RECORDED
    assert summary["drop_count"] == 0
    write_up = run["write_up"]
    assert (write_up["state"], write_up["model_made"]) == ("written", True)
    assert _bsa_lines(write_up, "what_happened") == ["drive board recorded 3 signals."]
    assert (write_up["compared_with"], write_up["blocks"]["comparison"]) == (None, None)
    assert len(bench.model.calls) == 1 and await bench.calls_on(run_id) == {"summary": 1}
    _bsa_told(caplog, "1 one sensor", 1, "the stop's write-up (model-made)")


async def test_2_a_second_session_of_the_part_is_compared_and_another_parts_is_not(
    bsa: _BsaBench, caplog: pytest.LogCaptureFixture
) -> None:
    bench = bsa
    robot = await _bsa_board(bench, BOARD_SIGNALS)
    arm = await _bsa_arm(bench)
    first = await _bsa_board_run(bench, robot, "Desk 1")

    second = await _bsa_board_run(bench, robot, "Desk 2")
    await bench.replay(arm.robot, RECORDING, per_line=PARTS)
    await bench.release(1)
    other = await bench.record("Arm 1")
    await bench.release(2)
    await bench.stop(other)

    again = (await bench.detail(second))["write_up"]
    elsewhere = (await bench.detail(other))["write_up"]
    assert again["compared_with"] == first
    assert _bsa_lines(again, "comparison")[0].startswith("Compared with Desk 1:")
    assert (elsewhere["compared_with"], elsewhere["blocks"]["comparison"]) == (None, None)
    assert [await bench.calls_on(run) for run in (first, second, other)] == [{"summary": 1}] * 3
    assert len(bench.model.calls) == 3
    _bsa_told(caplog, "2 a second session compares", 3, "three stops, one write-up each")


async def _bsa_tap(bench: _BsaBench, conn: FakeConn, frames: range) -> None:
    """The enclosure board at 20 Hz on the arrival clock: `cam_temp` only."""
    base = bench.at
    for k in frames:
        bench.at = base + (k - frames.start) * 0.05
        bench.gate.arrivals.move_to(bench.at)
        values = {"cam_temp": 40.0 + k / 100}
        packet = TelemetryPacket(device_id=CAM_REF, timestamp=bench.now(), seq=k, values=values)
        await conn.tap(packet)


async def _bsa_tap_session(bench: _BsaBench, part: uuid.UUID) -> FakeConn:
    """A real session of the lone enclosure board, Alice's, on a tap the test drives."""
    conn = FakeConn()

    async def opener() -> FakeConn:
        return conn

    record = await bench.manager.start(
        bench.project,
        mode="real",
        provider="robot",
        label="enclosure",
        open_conn=opener,
        robot_entity_id=part,
        owner_user_id=bench.alice,
        evaluate=False,
        subject=BenchSubject(kind="part", root_id=part, name=CAM_PART),
        started_via="bench",
        device_refs=[CAM_REF],
    )
    bench.session_id, bench.at = record.id, 1.0
    return conn


async def test_3_a_channel_named_cam_temp_is_not_a_camera(
    bsa: _BsaBench, caplog: pytest.LogCaptureFixture
) -> None:
    bench = bsa
    async with bench.maker() as db:
        part = await _lone_part(db, bench.project, CAM_PART, CAM_REF)
    conn = await _bsa_tap_session(bench, part.id)
    await _bsa_tap(bench, conn, range(0, 5))
    run_id = await bench.record("Enclosure")
    await _bsa_tap(bench, conn, range(5, 45))
    await bench.stop(run_id)
    run = await bench.detail(run_id)

    manifest, write_up = run["manifest"], run["write_up"]
    assert [row["signal"] for row in manifest["overview"]] == ["cam_temp"]
    assert manifest["sensors"] == []
    said = " ".join(line for block in write_up["blocks"] for line in _bsa_lines(write_up, block))
    asked = bench.model.message()
    for word in ("video", "camera"):
        assert word not in said.lower() and word not in asked.lower()
    assert "cam_temp" in said  # a temperature like any other: its range is a fact
    _bsa_told(caplog, "3 no camera", len(bench.model.calls), "the stop's write-up")


# ---------------------------------------------------------------------------- 4 and 5: the times


async def _bsa_stall_run(bench: _BsaBench, arm: FakeArm) -> str:
    """The stall capture recorded from 1 s to 9 s, the evaluator ticked each second."""
    await bench.replay(arm.robot, RECORDING, per_line=PARTS)
    evaluator = WindowEvaluator(
        bench.buffer,
        bench.maker,
        EnvelopeCache(InMemoryCacheStore()),
        SIGNAL_RULES,
        BenchEventRing(),
        now=bench.now,
        cpu_budget_ms=60_000,
    )
    await bench.release(STALL_RECORD_AT)
    run_id = await bench.record("Stall")
    for second in range(2, 10):
        await bench.release(second)
        await evaluator.tick(bench.views[-1])
    await bench.stop(run_id)
    return run_id


async def test_4_the_stall_is_at_its_replayed_time_in_the_finding_the_write_up_and_the_mcap(
    bsa: _BsaBench, caplog: pytest.LogCaptureFixture
) -> None:
    bench = bsa
    arm = await _bsa_arm(bench)
    run_id = await _bsa_stall_run(bench, arm)
    run = await bench.detail(run_id)

    started = datetime.fromisoformat(run["summary"]["started_at"])
    servo3 = str(arm.parts[2])
    found = run["manifest"]["findings"]
    stalls = [f for f in found if f["rule_id"] == "tracking_error_stall"]
    assert [servo3 in f["subjects"] for f in stalls] == [True], found
    (stall,) = stalls
    first = datetime.fromisoformat(stall["occurrences"][0]["from_at"]) - started
    occurrence_ms = round(first.total_seconds() * 1000)
    assert abs(occurrence_ms - (STALL_ONSET_MS - STALL_RECORD_AT * 1000)) <= WITHIN
    findings = run["write_up"]["blocks"]["findings"]
    (line,) = [ln for ln in findings if ln["finding_id"] == stall["finding_id"]]
    assert abs(line["from_ms"] - occurrence_ms) <= WITHIN
    assert line["text"] == stall["headline"]
    ask: dict[str, str | int] = {
        "part_ids": servo3,
        "signals": "servo3.current",
        "from_ms": max(0, occurrence_ms - 500),
        "to_ms": occurrence_ms + 2000,
        "points": 100,
    }
    window = await bench.client.get(
        bench.url("runs", run_id, "window"), headers=bench.alice_headers, params=ask
    )
    assert window.status_code == 200, window.text
    read = window.json()["data"]
    assert read["source"] == "recording" and read["truncated"] is False
    (series,) = read["series"]
    assert (series["device_id"], series["signal"]) == (SERVOS[2], "servo3.current")
    assert max(series["hi"]) > 2.0  # over the stall rating, read from the full-rate segment
    _bsa_told(caplog, "4 the stall's time", len(bench.model.calls), "the stop's write-up")


async def _bsa_segments(
    bench: _BsaBench, run_id: str, segments: list[dict[str, Any]]
) -> list[bytes]:
    """The run's segment bytes, read as its readers read them (`segment_fetcher`)."""
    async with bench.maker() as db:
        with system_view():
            entity = await run_store.record(db, bench.project, uuid.UUID(run_id))
        fetch = segment_fetcher(
            db, bench.captures.artifacts, entity, user_id=bench.alice, ttl_seconds=bench.ttl
        )
        return [await fetch(bench.project, uuid.UUID(s["artifact_id"])) for s in segments]


async def test_5_a_since_boot_capture_reads_back_placed_today_and_produced_since_boot(
    bsa: _BsaBench, caplog: pytest.LogCaptureFixture
) -> None:
    """Recorded from 10 s to 75 s of the capture: across `micros()`'s wrap (30 s) and the
    board's restart (60 s)."""
    bench = bsa
    arm = await _bsa_arm(bench)
    await bench.replay(arm.robot, SINCE_BOOT, per_line=PARTS)
    await bench.release(10)
    run_id = await bench.record("Since boot")
    await bench.release(45)
    await bench.release(75)
    await bench.stop(run_id)
    run = await bench.detail(run_id)

    summary, recording = run["summary"], run["recording"]
    begun = datetime.fromisoformat(summary["started_at"])
    ended = datetime.fromisoformat(summary["ended_at"])
    tally, servos = ReadTally(), frozenset(SERVOS)
    packets = [
        packet
        for data in await _bsa_segments(bench, run_id, recording["segments"])
        for packet in iter_segment(data, devices=servos, placed=servos, tally=tally)
    ]
    assert len(packets) == recording["written"] == summary["recorded_count"] == 65 * 20 * PARTS
    assert (tally.mismatched, tally.undecodable) == (0, 0)
    assert begun.date() == bench.anchor.date() and abs(utcnow() - begun) < timedelta(hours=1)
    assert all(begun <= p.timestamp <= ended for p in packets)  # placed on today's axis
    produced = [p.producer_at.isoformat() for p in packets if p.producer_at is not None]
    assert len(produced) == len(packets) and all(at.startswith("1970-01-01T") for at in produced)
    assert any(at.startswith("1970-01-01T01:11:") for at in produced)  # before the wrap
    assert any(at.startswith("1970-01-01T00:00:0") for at in produced)  # after it, and after
    _bsa_told(caplog, "5 since boot", len(bench.model.calls), "the stop's write-up")


# ---------------------------------------------------------------------------- 6 and 7: the reads


async def test_6_downloads_for_the_recorder_and_a_teammate(
    bsa: _BsaBench, caplog: pytest.LogCaptureFixture
) -> None:
    """The board's part claims two of its three signals: `right.velocity` keeps the board's own
    key, which resolves to nothing, so the run holds a device only its recorder may read."""
    bench = bsa
    robot = await _bsa_board(bench, BOARD_SIGNALS[:2])
    run_id = await _bsa_board_run(bench, robot, "Desk loose", per_line=2)
    run = await bench.detail(run_id)
    both = (BOARD_PART_REF, BOARD_REF)

    files = {
        (who, file): await bench.client.get(bench.url("runs", run_id, file), headers=headers)
        for who, headers in (("alice", bench.alice_headers), ("bob", bench.bob_headers))
        for file in ("recording", "manifest")
    }

    assert all(r.status_code == 200 for r in files.values()), [r.text for r in files.values()]
    assert _bsa_devices(run["manifest"]) == set(both)
    hers, his = files["alice", "recording"].content, files["bob", "recording"].content
    assert _trf_topics(hers) == set(both) and _trf_topics(his) == {BOARD_PART_REF}
    held, seen = _trf_read(hers, both), _trf_read(his, both)
    assert sum(held.values()) == run["recording"]["written"] == 2 * BOARD_RECORDED
    assert seen == {BOARD_PART_REF: held[BOARD_PART_REF]}  # every message of what he may read
    his_manifest = json.loads(files["bob", "manifest"].content)
    hers_manifest = json.loads(files["alice", "manifest"].content)
    assert his_manifest["devices"] == [BOARD_PART_REF]
    assert _bsa_devices(his_manifest) == {BOARD_PART_REF}
    assert set(hers_manifest["devices"]) == set(both)
    disposition = files["bob", "recording"].headers["content-disposition"]
    assert disposition.startswith("attachment") and "Desk loose.mcap" in disposition
    _bsa_told(caplog, "6 downloads", len(bench.model.calls), "the stop's write-up; none to read")


async def _bsa_notices(
    bench: _BsaBench, app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> tuple[_TnwModel, Callable[[str], Any]]:
    """The REAL runner on a counted model, the turn gate open, the notice tables empty: the
    model, and a function that sends Alice's `stopped` notice of a run."""
    runner = _TnwModel()
    adapters = {"anthropic": runner, "openai": runner, "google": runner}
    monkeypatch.setattr(app.state, "agent_runner", LlmRunner(adapters=adapters), raising=False)
    monkeypatch.setattr(app.state, "sol_systems", FakeSolSystems(), raising=False)
    monkeypatch.setattr(sol, "check_frequency_cap", _tnw_open_gate)
    for table in ("_bn_windows", "_bn_once", "_bn_caps", "_bn_ceilings"):
        monkeypatch.setattr(sol_bench_notice, table, sol_bench_notice._BnTable())
    chat = (await _create_conversation(bench.client, bench.alice_headers, bench.team.project))["id"]
    url = f"{bench.team.url('sol', 'conversations', chat)}/messages"

    async def stopped(run_id: str) -> str:
        body = {"notice": {"kind": "bench", "event": "stopped", "ref": run_id}}
        return _tnw_said(await bench.client.post(url, headers=bench.alice_headers, json=body))

    return runner, stopped


def _bsa_preset(write_up: dict[str, Any], *, compared: bool) -> str:
    """The stopped notice's words from a written write-up, as an Expert reads them (1.18)."""
    words = [
        SAVED.format(parts="1 part"),
        *_bsa_lines(write_up, "what_happened")[:3],
        _bsa_lines(write_up, "findings")[0],
    ]
    return "\n\n".join([*words, COMPARED] if compared else words)


async def test_7_the_stopped_notice_answers_from_the_write_up_with_no_model_call(
    bsa: _BsaBench, caplog: pytest.LogCaptureFixture, app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once after the write-up is written; once sent 3 s after the stop while the write-up is
    still `writing` (the scripted provider holds its reply): the notice waits for it."""
    bench = bsa
    runner, stopped = await _bsa_notices(bench, app, monkeypatch)
    robot = await _bsa_board(bench, BOARD_SIGNALS)
    first = await _bsa_board_run(bench, robot, "Desk 1")

    said = await stopped(first)
    bench.model.gate = asyncio.Event()
    second = await _bsa_board_run(bench, robot, "Desk 2", settle=False)
    await asyncio.sleep(3)
    writing = (await bench.detail(second))["write_up"]["state"]
    asyncio.get_running_loop().call_later(0.5, bench.model.gate.set)
    waited = await stopped(second)

    assert said == _bsa_preset((await bench.detail(first))["write_up"], compared=False)
    assert writing == "writing"
    written = (await bench.detail(second))["write_up"]
    assert written["state"] == "written"
    assert waited == _bsa_preset(written, compared=True)
    assert runner.calls == 0  # neither notice called a model
    assert [await bench.calls_on(run) for run in (first, second)] == [{"summary": 1}] * 2
    assert len(bench.model.calls) == 2
    _bsa_told(caplog, "7 the stopped notice", 2, "two stops' write-ups; the notices none")
