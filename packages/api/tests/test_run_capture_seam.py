"""SOLUSDEV-330 P3: what a recording keeps of each packet, decided at ingest (P3 spec section 1.7;
docs/api/bench-runs.md "Per viewer", docs/api/bench-sessions.md §6 and §12).

The plumbing hands the capture each packet after its device resolved (`IngestedPacket`). The
capture skips a packet when (a) the session manager lists its device as another member's
unresolved device (the one rule every read asks, kept), (b) it resolved to nothing in a real
session another member owns (a session the manager does not know counts as such: fail closed),
or (c) the session placed it before the run began. The save sweep of P1 is gone: nothing is
looked up at a save. A placed packet keeps its producer's own time (`producer_at`).

The bench is the recording service's own rig: a real session manager and capture manager over
the test database, no device opened. Bob records Alice's real session unless a test says so.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI, Request
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.packet import MAX_SIGNALS_PER_PACKET, TelemetryPacket
from solus_api.graph.resolver import DictEntityResolver
from solus_api.graph.telemetry import IngestedPacket, TelemetryPlumbing
from solus_api.livebench.bench_subjects import raw_devices_of_others
from solus_api.livebench.runs.capture import (
    CLOCKS_RESERVE,
    FINDINGS_RESERVE,
    PRODUCER_AT_COST,
    Capture,
    RunCaptureManager,
    _checkpoint_manifest,
    _room,
)
from solus_api.livebench.runs.models import (
    MAX_BYTES,
    RecordedPacket,
    RunManifest,
    RunSummary,
    encode_manifest,
)
from solus_api.livebench.runs.router import manager as capture_manager_of
from solus_api.models import User
from sqlalchemy.ext.asyncio import AsyncSession
from test_run_recorder_packets import _rrp_sim_session
from test_run_recording_service import _part_session, _RrsRig, _session, _stream
from test_run_recording_service import rig as rig
from test_run_subject import _lone_part

_RCS_SHARED_REF = "usb:SEAM-SHARED-0012"
_RCS_LATER_REF = "usb:SEAM-LATER-0012"
_RCS_RAW_REF = "usb:SEAM-RAW-0012"
_RCS_JOINT = "sim/seam-joint"
_RCS_START = datetime(2026, 11, 19, 9, 0, tzinfo=UTC)
#: The 32-bit since-boot instant a board's `micros()` read when the packet left it.
_RCS_BOOT_TIME = datetime(1970, 1, 1, 1, 11, 34, tzinfo=UTC)


def _rcs_held(capture: Capture) -> list[str]:
    """The device of every packet the capture holds."""
    return [packet.device_id for packet in capture.sample.packets()]


async def _rcs_tick(
    rig: _RrsRig, session_id: uuid.UUID, device: str, part: uuid.UUID | None
) -> None:
    """One packet of `device` through the session's tap; `part` is what it resolves to from now
    (None: unchanged)."""
    await _stream(rig, session_id, device, part, **{"board.position": 1.0})


async def _rcs_recording(
    rig: _RrsRig, db: AsyncSession, *, owner: User, recorder: User
) -> tuple[Capture, uuid.UUID]:
    """`recorder` records `owner`'s session of the shared board (resolved by its first packet,
    streamed before the run began): the capture, and the session's id."""
    shared = await _lone_part(db, rig.project, "shared board", _RCS_SHARED_REF)
    session = await _part_session(rig, shared, owner=owner)
    run = await rig.start([session.id], "Seam", actor=rig.actor(recorder))
    return rig.captures.active[run.id], session.id


def _rcs_bare(rig: _RrsRig, *sessions: uuid.UUID) -> tuple[RunCaptureManager, Capture]:
    """A capture manager over the rig's session manager that nothing saves or wires, with one
    running capture of Alice's naming `sessions`, started at `_RCS_START`."""
    robot = uuid.uuid4()
    info = RunSummary(
        id=uuid.uuid4(),
        robot_id=robot,
        session_ids=list(sessions),
        name="Seam",
        origin="live",
        status="running",
        started_at=_RCS_START,
    )
    capture = Capture(
        rig.project, rig.alice.id, info, RunManifest(robot_id=robot, started_at=_RCS_START), 0
    )
    bare = RunCaptureManager(rig.maker, rig.captures.artifacts, rig.manager)
    bare.active[info.id] = capture
    return bare, capture


def _rcs_item(
    rig: _RrsRig,
    session_id: uuid.UUID,
    at: datetime,
    *,
    producer_at: datetime | None = None,
    entity_id: uuid.UUID | None = None,
    device: str = _RCS_SHARED_REF,
) -> IngestedPacket:
    packet = TelemetryPacket(
        device_id=device, timestamp=at, seq=7, values={"q": 1.5}, units={"q": "deg"}
    )
    return IngestedPacket(
        rig.project, session_id, packet, producer_at, entity_id or uuid.uuid4(), None
    )


# ── (a) the old rule, kept ──────────────────────────────────────────────────────────────────


async def test_her_listed_unresolved_device_is_not_in_his_recording(
    rig: _RrsRig, db: AsyncSession
) -> None:
    """Her unresolved board is listed as hers: none of its packets reach Bob's recording. A
    board that resolves from its first packet is listed for the length of that ingest, so that
    first packet is not recorded either; the next one is."""
    capture, hers = await _rcs_recording(rig, db, owner=rig.alice, recorder=rig.bob)
    later = await _lone_part(db, rig.project, "later board", _RCS_LATER_REF)

    for _ in range(2):
        await _rcs_tick(rig, hers, _RCS_RAW_REF, None)
    await _rcs_tick(rig, hers, _RCS_LATER_REF, later.id)
    await _rcs_tick(rig, hers, _RCS_LATER_REF, None)

    assert raw_devices_of_others(rig.manager, rig.project, rig.bob.id) == {_RCS_RAW_REF}
    assert _rcs_held(capture) == [_RCS_LATER_REF]


async def test_a_simulated_packet_of_an_id_her_real_session_lists_is_not_recorded(
    rig: _RrsRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bob records his scene, where a joint's id resolves through a simulator alias. Alice's
    real session streams the same id, which resolves to nothing there: while she lists it, the
    scene's packets of that id are not recorded."""
    joint = await _lone_part(db, rig.project, "sim joint", _RCS_SHARED_REF)
    known = rig.resolver.known

    async def aliased(
        project_id: uuid.UUID, device_id: str, *, source: str | None = None
    ) -> uuid.UUID | None:
        return joint.id if source is not None and device_id == _RCS_JOINT else known.get(device_id)

    monkeypatch.setattr(rig.resolver, "resolve", aliased)
    scene = await _rrp_sim_session(rig, rig.bob)
    await _rcs_tick(rig, scene.id, _RCS_JOINT, None)
    run = await rig.start([scene.id], "Bob's scene", actor=rig.actor(rig.bob))
    await _rcs_tick(rig, scene.id, _RCS_JOINT, None)
    raw = await _session(rig, None, provider="serial")

    await _rcs_tick(rig, raw.id, _RCS_JOINT, None)
    await _rcs_tick(rig, scene.id, _RCS_JOINT, None)

    assert raw_devices_of_others(rig.manager, rig.project, rig.bob.id) == {_RCS_JOINT}
    assert _rcs_held(rig.captures.active[run.id]) == [_RCS_JOINT]


# ── (b) per packet: resolved to nothing in another member's real session ───────────────────


async def test_a_board_that_resolves_no_longer_is_dropped_at_ingest_with_no_save(
    rig: _RrsRig, db: AsyncSession
) -> None:
    """Her session knew the board as resolved, so it does not list it while the next packet's
    ingest runs. The board is unbound: from that packet on nothing of it is recorded, decided
    at ingest; no save looks anything up."""
    capture, hers = await _rcs_recording(rig, db, owner=rig.alice, recorder=rig.bob)
    for _ in range(2):
        await _rcs_tick(rig, hers, _RCS_SHARED_REF, None)

    del rig.resolver.known[_RCS_SHARED_REF]
    for _ in range(2):
        await _rcs_tick(rig, hers, _RCS_SHARED_REF, None)

    assert _rcs_held(capture) == [_RCS_SHARED_REF] * 2
    stopped = await rig.stop(run_id=capture.info.id, actor=rig.actor(rig.bob))
    assert (stopped.status, stopped.packet_count, stopped.drop_count) == ("completed", 2, 0)


async def test_his_own_unresolved_device_is_recorded_for_him(
    rig: _RrsRig, db: AsyncSession
) -> None:
    capture, his = await _rcs_recording(rig, db, owner=rig.bob, recorder=rig.bob)

    for _ in range(2):
        await _rcs_tick(rig, his, _RCS_RAW_REF, None)

    assert _rcs_held(capture) == [_RCS_RAW_REF] * 2


async def test_her_own_recording_keeps_the_first_packet_of_a_device_that_resolves(
    rig: _RrsRig, db: AsyncSession
) -> None:
    capture, hers = await _rcs_recording(rig, db, owner=rig.alice, recorder=rig.alice)
    later = await _lone_part(db, rig.project, "later board", _RCS_LATER_REF)

    await _rcs_tick(rig, hers, _RCS_LATER_REF, later.id)
    await _rcs_tick(rig, hers, _RCS_RAW_REF, None)

    assert _rcs_held(capture) == [_RCS_LATER_REF, _RCS_RAW_REF]


async def test_a_session_the_manager_does_not_know_records_no_unresolved_packet(
    rig: _RrsRig,
) -> None:
    """Who owns the session cannot be asked: an unresolved packet is skipped (fails closed), a
    resolved one is recorded."""
    gone = uuid.uuid4()
    bare, capture = _rcs_bare(rig, gone)
    unresolved = replace(_rcs_item(rig, gone, _RCS_START + timedelta(seconds=1)), entity_id=None)

    bare.ingest(unresolved)
    bare.ingest(_rcs_item(rig, gone, _RCS_START + timedelta(seconds=2), device=_RCS_LATER_REF))

    assert _rcs_held(capture) == [_RCS_LATER_REF]
    assert capture.foreign == {gone: True}


# ── (c) placed packets, and what a recorded packet keeps ───────────────────────────────────


async def test_a_placed_packet_from_before_the_run_is_not_recorded_an_unplaced_one_is(
    rig: _RrsRig,
) -> None:
    """A packet the session held and placed before the run began is not the run's. One stored
    as sent keeps its own time even when that is before the start (a simulator's clock lags)."""
    session = uuid.uuid4()
    bare, capture = _rcs_bare(rig, session)
    early = _RCS_START - timedelta(milliseconds=5)

    bare.ingest(_rcs_item(rig, session, early, producer_at=_RCS_BOOT_TIME))
    bare.ingest(_rcs_item(rig, session, early, device=_RCS_LATER_REF))
    bare.ingest(
        _rcs_item(rig, session, _RCS_START, producer_at=_RCS_BOOT_TIME, device=_RCS_RAW_REF)
    )

    assert _rcs_held(capture) == [_RCS_LATER_REF, _RCS_RAW_REF]


async def test_a_placed_packet_keeps_its_producer_time_and_a_host_packet_has_none(
    rig: _RrsRig,
) -> None:
    session = uuid.uuid4()
    bare, capture = _rcs_bare(rig, session)
    placed_at = _RCS_START + timedelta(seconds=3)
    since_boot = _rcs_item(rig, session, placed_at, producer_at=_RCS_BOOT_TIME)
    host = _rcs_item(rig, session, placed_at, device=_RCS_LATER_REF)

    bare.ingest(since_boot)
    bare.ingest(host)

    board, computer = capture.sample.packets()
    assert type(board) is RecordedPacket and type(computer) is RecordedPacket
    assert (board.timestamp, board.producer_at) == (placed_at, _RCS_BOOT_TIME)
    assert (computer.timestamp, computer.producer_at) == (placed_at, None)
    assert (board.seq, board.values, board.units) == (7, {"q": 1.5}, {"q": "deg"})
    assert board.values is not since_boot.packet.values  # copied, not shared
    assert board.units is not since_boot.packet.units
    dumped = json.loads(encode_manifest(_checkpoint_manifest(capture, None)))["packets"]
    assert dumped[0]["producer_at"] == "1970-01-01T01:11:34Z"
    assert "producer_at" not in dumped[1]


async def test_a_producer_time_costs_48_bytes_more(rig: _RrsRig) -> None:
    session = uuid.uuid4()
    bare, capture = _rcs_bare(rig, session)
    at = _RCS_START + timedelta(seconds=1)

    bare.ingest(_rcs_item(rig, session, at))
    as_sent = capture.sample.byte_count
    bare.ingest(_rcs_item(rig, session, at, producer_at=_RCS_BOOT_TIME))

    assert PRODUCER_AT_COST == 48
    assert capture.sample.byte_count - as_sent == as_sent + PRODUCER_AT_COST


async def test_a_full_capture_leaves_room_for_the_clocks_and_the_findings(rig: _RrsRig) -> None:
    """Packets as large as a packet may be, each with a producer time, an hour apart (no cell
    thins them), until the sample keeps no more (P4: the run goes on): what it holds, encoded,
    leaves `CLOCKS_RESERVE` and `FINDINGS_RESERVE` free."""
    session = uuid.uuid4()
    bare, capture = _rcs_bare(rig, session)
    names = [f"{index:03d}".ljust(128, "s") for index in range(MAX_SIGNALS_PER_PACKET)]
    packet = TelemetryPacket(
        device_id="usb:" + "B" * 508,
        timestamp=_RCS_START + timedelta(seconds=1),
        seq=2**53 - 1,
        values=dict.fromkeys(names, -1.2345678901234567e-300),
        units=dict.fromkeys(names, "u" * 32),
    )
    kept = -1
    while kept < len(capture.sample.packets()):
        kept = len(capture.sample.packets())
        later = packet.timestamp + timedelta(hours=capture.recorded)
        moved = packet.model_copy(update={"timestamp": later})
        bare.ingest(IngestedPacket(rig.project, session, moved, _RCS_BOOT_TIME, uuid.uuid4(), None))

    assert capture.info.status == "running" and capture.info.drop_count == 0 and kept
    budget = MAX_BYTES - 1024 - FINDINGS_RESERVE - CLOCKS_RESERVE
    assert _room(capture) >= FINDINGS_RESERVE + CLOCKS_RESERVE
    assert len(encode_manifest(_checkpoint_manifest(capture, None))) <= budget


# ── the two wiring sites ──────────────────────────────────────────────────────────────────


def test_the_apps_capture_manager_is_the_plumbings_capture_sink(app: FastAPI) -> None:
    assert app.state.telemetry_plumbing.capture_sink == app.state.bench_runs.ingest


def test_a_capture_manager_made_by_the_runs_router_is_the_plumbings_capture_sink() -> None:
    """An app without a capture manager gets one on the first run route, wired like the app's
    own: the plumbing's capture sink, and nothing to look up at a save."""
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), DictEntityResolver({}))
    state = SimpleNamespace(
        sessionmaker=MagicMock(),
        artifact_store=MagicMock(),
        bench_sessions=MagicMock(),
        telemetry_plumbing=plumbing,
    )

    made = capture_manager_of(cast(Request, SimpleNamespace(app=SimpleNamespace(state=state))))

    assert state.bench_runs is made and plumbing.capture_sink == made.ingest
    assert not hasattr(made, "resolve")
