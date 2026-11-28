"""SOLUSDEV-330 P3-11: a run's clock table (P3 spec section 1.7; docs/api/bench-runs.md).

Every save of a recording asks each session it remembered at its start for its clock rows
(`SessionManager.clocks_of`) and keeps, in the manifest's `clocks`, one row a device whose
packets the manifest holds: the first session's, by device id, `MAX_RUN_CLOCKS` at most. A
session the manager no longer knows adds nothing; an ended one still answers. The rows fit in
what the packets leave of `MAX_BYTES`, and the findings in what the rows leave. A reader who may
not see a part reads no row of its device.

The bench is the recording service's own rig: a real session manager and capture manager over
the test database, no device opened. Alice records her own session unless a test says so.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fixtures.fake_arm import DEVICE_REF
from fixtures.session_clocks import FrameArrivalClock
from solus_api.graph.packet import MAX_SAFE_INT, MAX_SEQ, MAX_SIGNALS_PER_PACKET, TelemetryPacket
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.graph.telemetry import IngestedPacket
from solus_api.hardware.config import part_ref
from solus_api.livebench.runs import capture as capture_module
from solus_api.livebench.runs import run_visibility, store
from solus_api.livebench.runs.capture import CLOCKS_RESERVE, SEGMENTS_RESERVE, Capture, _room
from solus_api.livebench.runs.models import (
    MAX_BYTES,
    MAX_RUN_FINDINGS,
    RunFinding,
    RunManifest,
    encode_manifest,
)
from solus_api.livebench.runs.run_clock_types import (
    MAX_CLOCK_SEGMENTS,
    MAX_RUN_CLOCKS,
    RunClock,
    RunClockSegment,
)
from solus_api.livebench.session_clock_types import ARRIVAL_METHOD
from solus_api.models import utcnow
from sqlalchemy.ext.asyncio import AsyncSession
from test_run_capture_seam import _rcs_bare, _rcs_item
from test_run_recording_service import _loaded, _part_session, _robot_session, _RrsRig, _stream
from test_run_recording_service import rig as rig
from test_run_subject import _arm, _hide, _lone_part

_RCT_PART_REF = "usb:CLOCK-PART-0013"
_RCT_BOARD_A = "usb:CLOCK-A-0013"
_RCT_BOARD_B = "usb:CLOCK-B-0013"
_RCT_EARLY = "usb:CLOCK-EARLY-0013"
_RCT_BOOT = datetime(1970, 1, 1, 0, 0, 5, tzinfo=UTC)
_RCT_STEP = 0.05  # 20 Hz: a hold of a since-boot board settles at its eleventh packet
_RCT_PACKETS = 12
#: Where the since-boot boards start, in seconds of the frame clock: long after the run began.
_RCT_LATER = 60.0


# ── the bench ────────────────────────────────────────────────────────────────────────────────


class _RctFrame(FrameArrivalClock):
    """The frame clock, remembering the wall instant it is pinned at."""

    def __init__(self, wall_at: datetime) -> None:
        super().__init__(wall_at)
        self.wall_at = wall_at


def _rct_frame(rig: _RrsRig) -> _RctFrame:
    """The rig's sessions arrive on a frame clock pinned at now (read when a session starts)."""
    frame = _RctFrame(utcnow())
    rig.manager.clock = frame.clock
    return frame


async def _rct_tap(
    rig: _RrsRig,
    session_id: uuid.UUID,
    frame: _RctFrame,
    at: float,
    packet: TelemetryPacket,
) -> None:
    frame.move_to(at)
    await rig.conns[session_id].tap(packet)


async def _rct_wall(
    rig: _RrsRig, session_id: uuid.UUID, frame: _RctFrame, device: str, at: float
) -> None:
    """One packet stamped on the host at its arrival, `at` seconds into the frame clock."""
    stamped = frame.wall_at + timedelta(seconds=at)
    packet = TelemetryPacket(device_id=device, timestamp=stamped, values={"board.position": 1.0})
    await _rct_tap(rig, session_id, frame, at, packet)


async def _rct_boot(
    rig: _RrsRig, session_id: uuid.UUID, frame: _RctFrame, boards: tuple[str, ...]
) -> None:
    """`_RCT_PACKETS` packets of each board on its own clock since boot, at 20 Hz from
    `_RCT_LATER`: each board's hold settles and every packet is placed."""
    for k in range(_RCT_PACKETS):
        for index, board in enumerate(boards):
            packet = TelemetryPacket(
                device_id=board,
                timestamp=_RCT_BOOT + timedelta(seconds=k * _RCT_STEP),
                seq=k,
                values={"board.position": float(k)},
            )
            at = _RCT_LATER + k * _RCT_STEP + 0.001 * (index + 1)
            await _rct_tap(rig, session_id, frame, at, packet)


async def _rct_recording(rig: _RrsRig, db: AsyncSession) -> tuple[_RctFrame, uuid.UUID, uuid.UUID]:
    """Alice records her lone part's session on a frame clock: its board stamped at its arrival
    first, an early device streamed before the run only, then two since-boot boards and the
    part again. The frame clock, the session's id and the run's id."""
    frame = _rct_frame(rig)
    part = await _lone_part(db, rig.project, "clock board", _RCT_PART_REF)
    session = await _part_session(rig, part)
    await _rct_wall(rig, session.id, frame, _RCT_EARLY, 0.1)
    run = await rig.start([session.id], "Clocks")
    await _rct_boot(rig, session.id, frame, (_RCT_BOARD_B, _RCT_BOARD_A))
    await _rct_wall(rig, session.id, frame, _RCT_PART_REF, _RCT_LATER + 1)
    return frame, session.id, run.id


def _rct_rows(devices: list[str], *, source_chars: int = 0) -> list[RunClock]:
    """A full clock row a device: every count at its bound and `MAX_CLOCK_SEGMENTS` segments."""
    segments = [
        RunClockSegment(from_seq=MAX_SEQ, offset_us=-MAX_SAFE_INT)
        for _ in range(MAX_CLOCK_SEGMENTS)
    ]
    return [
        RunClock(
            source=(device + "s" * source_chars)[:256],
            device_id=device,
            basis="since_boot",
            stamped_by="unknown",
            method=ARRIVAL_METHOD,
            offset_us=-MAX_SAFE_INT,
            jitter_us=MAX_SAFE_INT,
            modulus_us=2**40,
            wraps=MAX_SAFE_INT,
            resets=MAX_SAFE_INT,
            segments=segments,
        )
        for device in devices
    ]


def _rct_findings() -> list[RunFinding]:
    """`MAX_RUN_FINDINGS` findings as large as a finding may be, the newest last."""
    at = utcnow()
    return [
        RunFinding(
            finding_id=uuid.uuid4(),
            rule_id="r" * 128,
            subjects=[uuid.uuid4() for _ in range(64)],
            severity="critical",
            count=10**9,
            first_seen=at,
            last_seen=at + timedelta(seconds=n),
        )
        for n in range(MAX_RUN_FINDINGS)
    ]


def _rct_bytes(items: list[RunClock] | list[RunFinding]) -> int:
    """The bytes the items take in an encoded manifest's list, a comma each."""
    return sum(len(item.model_dump_json().encode()) + 1 for item in items)


async def _rct_full_run(
    rig: _RrsRig,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    devices: list[str],
    *,
    source_chars: int = 0,
    squeeze: int = 0,
) -> tuple[Capture, RunManifest]:
    """A run whose capture holds a packet of each device and then the largest packets, an hour
    apart (no cell thins them), until its sample keeps no more (P4: the run goes on); its
    session answers a full row a device and its findings are as large as they may be. With
    `squeeze`, the segment reserve grows by that much, so less room is left. The capture as it
    stood at its final save, and the stored manifest."""
    part = await _lone_part(db, rig.project, "full board", _RCT_PART_REF)
    session = await _part_session(rig, part)
    run = await rig.start([session.id], "Full")
    capture = rig.captures.active[run.id]
    rows = _rct_rows(devices, source_chars=source_chars)
    monkeypatch.setattr(rig.manager, "clocks_of", lambda project_id, session_id: rows)
    monkeypatch.setattr(capture_module, "findings_during", _rct_found(_rct_findings()))
    monkeypatch.setattr(capture_module, "SEGMENTS_RESERVE", SEGMENTS_RESERVE + squeeze)
    later = utcnow() + timedelta(seconds=1)
    for device in devices:
        rig.captures.ingest(_rct_item(rig, session.id, device, later))
    for signals in (MAX_SIGNALS_PER_PACKET, 1):  # then small ones: full to a packet
        kept = -1
        while kept < len(capture.sample.packets()):
            kept, later = len(capture.sample.packets()), later + timedelta(hours=1)
            rig.captures.ingest(_rct_item(rig, session.id, devices[0], later, signals=signals))
    await rig.captures.stop(run.id)
    return capture, await _loaded(db, rig, run.id)


def _rct_item(
    rig: _RrsRig, session_id: uuid.UUID, device: str, at: datetime, *, signals: int = 1
) -> IngestedPacket:
    names = [f"{index:03d}".ljust(128, "s") for index in range(signals)]
    packet = TelemetryPacket(
        device_id=device,
        timestamp=at,
        seq=MAX_SEQ,
        values=dict.fromkeys(names, -1.2345678901234567e-300),
        units=dict.fromkeys(names, "u" * 32),
    )
    return IngestedPacket(rig.project, session_id, packet, None, uuid.uuid4(), None)


def _rct_found(found: list[RunFinding]) -> object:
    async def findings_during(*args: object) -> list[RunFinding]:
        return found

    return findings_during


async def _rct_read(rig: _RrsRig, viewer: uuid.UUID, run_id: uuid.UUID) -> RunManifest:
    """The run's manifest as `viewer` reads it through the one loader."""
    async with rig.maker() as fresh:
        with bind_scope(GraphReadScope(rig.project, viewer_id=viewer)):
            record = await store.record(fresh, rig.project, run_id)
            return await run_visibility.load_visible(
                fresh, rig.captures.artifacts, record, viewer, 3600
            )


# ── what a save writes ───────────────────────────────────────────────────────────────────────


async def test_a_save_writes_one_clock_row_a_recorded_device_by_device_id(
    rig: _RrsRig, db: AsyncSession
) -> None:
    """The run holds the part's board and two since-boot boards: a row each, by device id. The
    early device the session tracks, which the run never recorded, has none."""
    frame, session_id, run_id = await _rct_recording(rig, db)

    await rig.stop(run_id=run_id)
    manifest = await _loaded(db, rig, run_id)

    tracked = {row.device_id for row in rig.manager.clocks_of(rig.project, session_id)}
    assert _RCT_EARLY in tracked
    assert [row.device_id for row in manifest.clocks] == [
        _RCT_BOARD_A,
        _RCT_BOARD_B,
        _RCT_PART_REF,
    ]
    boards, part = manifest.clocks[:2], manifest.clocks[2]
    for board in boards:
        assert (board.basis, board.stamped_by, board.method) == (
            "since_boot",
            "device",
            "arrival_min",
        )
        assert board.offset_us is not None and len(board.segments) == 1
        assert board.segments[0].from_seq == 0
    assert (part.basis, part.offset_us, part.segments) == ("wall", 0, [])
    held = {packet.device_id for packet in manifest.packets}
    assert held == {_RCT_BOARD_A, _RCT_BOARD_B, _RCT_PART_REF}
    placed = [p for p in manifest.packets if p.device_id == _RCT_BOARD_A]
    assert len(placed) == _RCT_PACKETS
    assert all(p.producer_at is not None and p.timestamp > frame.wall_at for p in placed)
    assert encode_manifest(manifest).count(b'"clocks":[{') == 1


async def test_an_ended_sessions_rows_still_come(rig: _RrsRig, db: AsyncSession) -> None:
    """The clock outlives its session: a run saved after its session ended keeps its rows."""
    _, session_id, run_id = await _rct_recording(rig, db)

    await rig.manager.stop(rig.project, session_id)
    assert rig.manager.get(rig.project, session_id).status == "ended"
    await rig.captures.stop(run_id)
    manifest = await _loaded(db, rig, run_id)

    assert [row.device_id for row in manifest.clocks] == [
        _RCT_BOARD_A,
        _RCT_BOARD_B,
        _RCT_PART_REF,
    ]


async def test_a_session_the_manager_does_not_know_adds_no_row(rig: _RrsRig) -> None:
    gone = uuid.uuid4()
    bare, capture = _rcs_bare(rig, gone)
    capture.calls_at_start = {gone: {}}
    bare.ingest(_rcs_item(rig, gone, utcnow()))

    assert capture.sample.packets()
    assert bare._run_clocks(capture, _room(capture)) == []


async def test_the_first_sessions_row_wins_and_at_most_64_are_kept(
    rig: _RrsRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two sessions answer rows of the same devices: one row a device, the first session's;
    of 70 recorded devices the 64 first by device id."""
    first, second = uuid.uuid4(), uuid.uuid4()
    bare, capture = _rcs_bare(rig, first, second)
    capture.calls_at_start = {first: {}, second: {}}
    devices = [f"usb:MANY-{n:04d}" for n in range(70)]
    for device in reversed(devices):
        bare.ingest(_rcs_item(rig, first, utcnow(), device=device))
    answers = {first: _rct_rows(devices[:3]), second: _rct_rows(devices, source_chars=8)}
    monkeypatch.setattr(
        rig.manager, "clocks_of", lambda project_id, session_id: answers[session_id]
    )

    rows = bare._run_clocks(capture, _room(capture))

    assert len(rows) == MAX_RUN_CLOCKS
    assert [row.device_id for row in rows] == devices[:MAX_RUN_CLOCKS]
    assert rows[:3] == answers[first]
    assert rows[3:] == answers[second][3:MAX_RUN_CLOCKS]


# ── the bytes ────────────────────────────────────────────────────────────────────────────────


async def test_64_full_rows_beside_a_full_packet_budget_stay_under_max_bytes(
    rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """64 rows of 8 segments each fit `CLOCKS_RESERVE`; beside a full sample the manifest keeps
    them all and stays under `MAX_BYTES`. From P4 (`FINDINGS_RESERVE` 128 KiB) the 64 largest
    findings fit in what the rows leave; squeezed, the newest that fit, the next one would not."""
    devices = [f"usb:FULL-{n:04d}" for n in range(MAX_RUN_CLOCKS)]

    capture, manifest = await _rct_full_run(rig, db, monkeypatch, devices)

    assert (capture.info.status, capture.info.drop_count) == ("completed", 0)
    assert [row.device_id for row in manifest.clocks] == devices
    assert all(len(row.segments) == MAX_CLOCK_SEGMENTS for row in manifest.clocks)
    clocks = _rct_bytes(manifest.clocks)
    assert clocks <= CLOCKS_RESERVE
    assert len(encode_manifest(manifest)) <= MAX_BYTES
    assert len(manifest.findings) == MAX_RUN_FINDINGS
    assert _rct_bytes(manifest.findings) <= _room(capture) - clocks


async def test_findings_past_what_the_rows_leave_keep_the_newest_that_fit(
    rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    devices = [f"usb:FULL-{n:04d}" for n in range(MAX_RUN_CLOCKS)]

    capture, manifest = await _rct_full_run(rig, db, monkeypatch, devices, squeeze=100 * 1024)

    room = _room(capture) - _rct_bytes(manifest.clocks)
    kept = manifest.findings
    assert 0 < len(kept) < MAX_RUN_FINDINGS
    assert _rct_bytes(kept) <= room
    assert [f.last_seen for f in kept] == sorted((f.last_seen for f in kept), reverse=True)
    assert _rct_bytes(kept) + _rct_bytes(kept[:1]) > room  # the next one would not fit


async def test_rows_past_what_the_packets_leave_are_not_kept(
    rig: _RrsRig,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Device ids as long as the device list lets 64 be (P4: `DEVICES_RESERVE`), with less room
    left: the rows that would push the manifest past `MAX_BYTES` are left out (logged, with no
    device id), and it still saves."""
    devices = [f"usb:{n:04d}".ljust(160, "\x01") for n in range(MAX_RUN_CLOCKS)]

    capture, manifest = await _rct_full_run(
        rig, db, monkeypatch, devices, source_chars=256, squeeze=80 * 1024
    )

    said = {record.getMessage() for record in caplog.records}
    (trimmed,) = {message for message in said if message.startswith("run clocks trimmed")}
    assert str(capture.info.id) in trimmed and "usb:" not in trimmed
    assert (capture.info.status, len(capture.devices)) == ("completed", MAX_RUN_CLOCKS)
    assert 0 < len(manifest.clocks) < MAX_RUN_CLOCKS
    assert [row.device_id for row in manifest.clocks] == devices[: len(manifest.clocks)]
    room = _room(capture)
    assert _rct_bytes(manifest.clocks) <= room
    assert _rct_bytes(manifest.clocks) + _rct_bytes(manifest.findings) <= room
    assert len(encode_manifest(manifest)) <= MAX_BYTES


# ── who reads the rows ───────────────────────────────────────────────────────────────────────


async def test_a_teammate_reads_no_clock_row_of_a_hidden_parts_device(
    rig: _RrsRig, db: AsyncSession
) -> None:
    """Alice records her arm's servos 1 and 2, then keeps servo 2 out of the graph: Bob reads
    the run without servo 2's row, Alice with it."""
    arm = await _arm(db, rig.project)
    session = await _robot_session(rig, arm)
    run = await rig.start([session.id], "Arm")
    servos = {part_ref(DEVICE_REF, str(n)): arm.parts[n - 1] for n in (1, 2)}
    for _ in range(2):
        for device, part in servos.items():
            await _stream(rig, session.id, device, part, **{"servo1.position": 1.0})
    await rig.stop(run_id=run.id)

    await _hide(db, rig.alice.id, arm.parts[1])
    bobs = await _rct_read(rig, rig.bob.id, run.id)
    alices = await _rct_read(rig, rig.alice.id, run.id)

    shown, hidden = servos
    assert [row.device_id for row in alices.clocks] == sorted(servos)
    assert [row.device_id for row in bobs.clocks] == [shown]
    assert hidden not in {packet.device_id for packet in bobs.packets}
