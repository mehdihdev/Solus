"""SOLUSDEV-330 P1 fixes: an unresolved device of a real session is its session owner's alone in
a recording too (livebench/runs/capture.py, store.py, run_visibility.py; docs/api/bench-runs.md
"Per viewer", docs/api/bench-sessions.md §6).

- A capture takes no packet of a device the session manager lists as another member's
  unresolved device, also not the packet that arrived before the manager listed it.
- A recording of a real session keeps the packets of a device that is none of its parts' for
  its recorder alone: the record states who recorded it (`recorded_by`) and, at every save,
  whether its manifest holds such packets (`recorder_only`).
- A recording of simulated sessions only is not filtered this way.

The bench is the recording service's own rig: a real session manager and capture manager over
the test database, no device opened.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from httpx import AsyncClient
from solus_api.agent.tools.bench_run_tools import register_bench_run_tools
from solus_api.agent.tools.bench_tool_types import OPEN_RUN
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolCall
from solus_api.graph.packet import TelemetryPacket
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.livebench.runs import run_visibility, store
from solus_api.livebench.sessions import DEFAULT_DEVICE_IDS_KEPT, BenchSessionOut
from solus_api.models import GraphEntity, User, utcnow
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_router import TapConn
from test_bench_run_tools import _brt_ok
from test_run_recording_service import _loaded, _part_session, _RrsRig, _session
from test_run_recording_service import rig as rig
from test_run_subject import _attrs, _lone_part

_RRP_SHARED_REF = "usb:SHARED-BOARD-0009"
_RRP_SECOND_REF = "usb:SECOND-BOARD-0009"
_RRP_UNKNOWN = "usb:UNKNOWN-DEVICE-0009"
_RRP_LATE = "usb:LATE-UNKNOWN-0009"
_RRP_HIS_UNKNOWN = "usb:HIS-UNKNOWN-0009"
_RRP_SIM_DEVICE = "sim/unmapped-joint"
#: How long after the run began an unresolved device's packets are stamped: later than every
#: packet of a part, so a window that reads them ends later. SOLUSDEV-330 P3: within 5 s of
#: its arrival, so the session stores it as sent (a first packet further off is held).
_RRP_LATER = 3


async def _rrp_tap(
    rig: _RrsRig, session_id: uuid.UUID, device_id: str, part: uuid.UUID | None, after: int = 0
) -> None:
    """One packet through the session's tap, stamped `after` seconds from now; `part` is what
    its device resolves to from now on (None: nothing)."""
    if part is not None:
        rig.resolver.known[device_id] = part
    packet = TelemetryPacket(
        device_id=device_id,
        timestamp=utcnow() + timedelta(seconds=after),
        values={"board.position": 1.0},
        units={"board.position": "deg"},
    )
    await rig.conns[session_id].tap(packet)


async def _rrp_sim_session(rig: _RrsRig, owner: User) -> BenchSessionOut:
    """An active simulated session on the rig's manager; it states no subject."""
    conn = TapConn()

    async def opener() -> TapConn:
        return conn

    record = await rig.manager.start(
        rig.project,
        mode="sim",
        provider="mujoco",
        label="a scene",
        open_conn=opener,
        owner_user_id=owner.id,
        evaluate=False,
        started_via="bench",
    )
    rig.conns[record.id] = conn
    return record


async def _rrp_devices(db: AsyncSession, rig: _RrsRig, run_id: uuid.UUID) -> set[str]:
    """The devices whose packets the stored manifest holds."""
    return {packet.device_id for packet in (await _loaded(db, rig, run_id)).packets}


async def _rrp_read(rig: _RrsRig, viewer: uuid.UUID | None, run_id: uuid.UUID) -> set[str]:
    """The devices whose packets `viewer` reads through the one loader (None: the system)."""
    async with rig.maker() as fresh:
        with bind_scope(GraphReadScope(rig.project, viewer_id=viewer)):
            record = await store.record(fresh, rig.project, run_id)
            manifest = await run_visibility.load_visible(
                fresh, rig.captures.artifacts, record, viewer or rig.alice.id, 3600
            )
    return {packet.device_id for packet in manifest.packets}


async def _rrp_downloads(
    client: AsyncClient, rig: _RrsRig, headers: dict[str, str], artifact: object
) -> list[int]:
    """The statuses of the generic artifact routes for a run's saved manifest."""
    paths = ((str(artifact),), (str(artifact), "content"))
    return [
        (await client.get(rig.team.url("artifacts", *path), headers=headers)).status_code
        for path in paths
    ]


async def _rrp_window_end(rig: _RrsRig, user: User, run_id: uuid.UUID, part: uuid.UUID) -> int:
    """Where `bench.open_run`'s window of `part` ends for `user`, in ms from the run's start."""
    registry = ToolRegistry()
    register_bench_run_tools(registry, rig.maker, rig.project, user_id=user.id, deps=rig.deps)
    args = {"run_id": str(run_id), "part_ids": [str(part)]}
    head = _brt_ok(await registry.invoke(ToolCall(tool=OPEN_RUN, args=args)))[0]
    return int(head["to_ms"])


async def test_a_capture_takes_no_packet_of_another_members_unresolved_device(
    rig: _RrsRig, db: AsyncSession
) -> None:
    """Bob records Alice's session and his own. Her session streams two devices that resolve to
    nothing: one the manager already lists, one first seen after the recording began (the
    capture sees its first packet before the manager lists it). Neither is in the run at any
    save. His own unresolved device is recorded."""
    shared = await _lone_part(db, rig.project, "shared board", _RRP_SHARED_REF)
    second = await _lone_part(db, rig.project, "second board", _RRP_SECOND_REF)
    hers = await _part_session(rig, shared)
    his = await _part_session(rig, second, owner=rig.bob)
    await _rrp_tap(rig, hers.id, _RRP_UNKNOWN, None)

    run = await rig.start([hers.id, his.id], "Bob records", actor=rig.actor(rig.bob))
    for device, session_id in (
        (_RRP_SHARED_REF, hers.id),
        (_RRP_UNKNOWN, hers.id),
        (_RRP_LATE, hers.id),
        (_RRP_LATE, hers.id),
        (_RRP_HIS_UNKNOWN, his.id),
    ):
        await _rrp_tap(rig, session_id, device, None)
    await rig.captures.persist(rig.captures.active[run.id], final=False)
    checkpointed = await _rrp_devices(db, rig, run.id)
    await _rrp_tap(rig, hers.id, _RRP_LATE, None)
    await rig.stop(run_id=run.id, actor=rig.actor(rig.bob))

    kept = {_RRP_SHARED_REF, _RRP_HIS_UNKNOWN}
    assert checkpointed == kept
    assert await _rrp_devices(db, rig, run.id) == kept
    attrs = await _attrs(db, run.id)
    assert attrs["recorded_by"] == str(rig.bob.id)
    assert attrs["recorder_only"] is True  # his own unresolved device


async def _rrp_picking_session(rig: _RrsRig) -> BenchSessionOut:
    """An active real session of Alice's that picked one part (not one of the test's): it
    takes what resolves to nothing and drops every other part's packets."""
    conn = TapConn()

    async def opener() -> TapConn:
        return conn

    record = await rig.manager.start(
        rig.project,
        mode="real",
        provider="robot",
        label="picked parts",
        open_conn=opener,
        owner_user_id=rig.alice.id,
        evaluate=False,
        started_via="bench",
        only_parts=[uuid.uuid4()],
    )
    rig.conns[record.id] = conn
    return record


async def _rrp_bob_records(rig: _RrsRig, db: AsyncSession, session_id: uuid.UUID) -> list[str]:
    """Bob records one session through three packets of the shared board, a checkpoint and the
    stop: the device of every packet the saved manifest holds. The run is filed whole."""
    run = await rig.start([session_id], "Bob records", actor=rig.actor(rig.bob))
    for _ in range(3):
        await _rrp_tap(rig, session_id, _RRP_SHARED_REF, None)
    await rig.captures.persist(rig.captures.active[run.id], final=False)
    stopped = await rig.stop(run_id=run.id, actor=rig.actor(rig.bob))
    assert (stopped.status, stopped.drop_count) == ("completed", 0)
    return [packet.device_id for packet in (await _loaded(db, rig, run.id)).packets]


async def test_a_teammate_records_a_device_that_resolved_since_an_ended_session_saw_it(
    rig: _RrsRig, db: AsyncSession
) -> None:
    """Alice streamed the board while it mapped to nothing, stopped, and onboarded it as a
    part. Her ended session's memory of the board is gone once it resolves, so Bob's recording
    of her new session keeps every packet of the part it is a run of."""
    raw = await _session(rig, None, provider="serial")
    await _rrp_tap(rig, raw.id, _RRP_SHARED_REF, None)
    await rig.manager.stop(rig.project, raw.id)
    listed = rig.manager.raw_device_owners(rig.project)
    shared = await _lone_part(db, rig.project, "shared board", _RRP_SHARED_REF)
    hers = await _part_session(rig, shared)

    recorded = await _rrp_bob_records(rig, db, hers.id)

    assert listed == {_RRP_SHARED_REF: rig.alice.id}
    assert recorded == [_RRP_SHARED_REF] * 3
    assert rig.manager.raw_device_owners(rig.project) == {}


async def test_a_teammate_records_a_device_an_active_session_once_saw_unresolved(
    rig: _RrsRig, db: AsyncSession
) -> None:
    """The session that saw the board unresolved is still active, and its picked parts leave
    the board's part out, so it never ingests the board again. The board resolving in another
    session is enough: Bob's recording of that session keeps its packets."""
    picking = await _rrp_picking_session(rig)
    await _rrp_tap(rig, picking.id, _RRP_SHARED_REF, None)
    listed = rig.manager.raw_device_owners(rig.project)
    shared = await _lone_part(db, rig.project, "shared board", _RRP_SHARED_REF)
    hers = await _part_session(rig, shared)

    recorded = await _rrp_bob_records(rig, db, hers.id)

    assert listed == {_RRP_SHARED_REF: rig.alice.id}
    assert recorded == [_RRP_SHARED_REF] * 3
    assert rig.manager.raw_device_owners(rig.project) == {}
    assert rig.manager.get(rig.project, picking.id).device_ids == []


async def test_a_teammate_records_a_part_the_session_has_no_room_to_list(
    rig: _RrsRig, db: AsyncSession
) -> None:
    """Alice's session lists as many devices as it keeps (64), most of them boards that map to
    nothing. A part that streams after that is not listed, and the session still knows it as
    resolved: Bob's recording keeps its packets, and none of her unmapped boards'."""
    second = await _lone_part(db, rig.project, "second board", _RRP_SECOND_REF)
    hers = await _part_session(rig, second)
    fillers = [f"usb:FILLER-{index:02d}" for index in range(DEFAULT_DEVICE_IDS_KEPT - 1)]
    for filler in fillers:
        await _rrp_tap(rig, hers.id, filler, None)
    shared = await _lone_part(db, rig.project, "shared board", _RRP_SHARED_REF)
    await _rrp_tap(rig, hers.id, _RRP_SHARED_REF, shared.id)
    listed = rig.manager.get(rig.project, hers.id).device_ids

    run = await rig.start([hers.id], "Bob records", actor=rig.actor(rig.bob))
    for device in (_RRP_SHARED_REF, fillers[0], _RRP_SHARED_REF, _RRP_SHARED_REF):
        await _rrp_tap(rig, hers.id, device, None)
    await rig.captures.persist(rig.captures.active[run.id], final=False)
    stopped = await rig.stop(run_id=run.id, actor=rig.actor(rig.bob))

    assert listed == sorted([_RRP_SECOND_REF, *fillers])  # full, and the part is not on it
    assert (stopped.status, stopped.drop_count) == ("completed", 0)
    recorded = [packet.device_id for packet in (await _loaded(db, rig, run.id)).packets]
    assert recorded == [_RRP_SHARED_REF] * 3
    assert rig.manager.raw_device_owners(rig.project) == dict.fromkeys(fillers, rig.alice.id)


async def test_the_recorder_reads_her_unresolved_device_and_a_teammate_does_not(
    rig: _RrsRig,
    db: AsyncSession,
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """Alice records her own session, which streams a device that resolves to nothing. She
    reads its packets; Bob reads the run without them through the loader, the detail route and
    `bench.open_run`, and the raw saved manifest is not his to download."""
    shared = await _lone_part(db, rig.project, "shared board", _RRP_SHARED_REF)
    hers = await _part_session(rig, shared)

    run = await rig.start([hers.id], "Alice records")
    started = await _attrs(db, run.id)
    await _rrp_tap(rig, hers.id, _RRP_SHARED_REF, None)
    await _rrp_tap(rig, hers.id, _RRP_UNKNOWN, None, after=_RRP_LATER)
    stopped = await rig.stop(run_id=run.id)

    both = {_RRP_SHARED_REF, _RRP_UNKNOWN}
    assert (started["recorded_by"], started["recorder_only"]) == (str(rig.alice.id), False)
    attrs = await _attrs(db, run.id)
    assert attrs["recorded_by"] == str(rig.alice.id)
    assert (attrs["real_sessions"], attrs["recorder_only"]) == (True, True)
    assert await _rrp_devices(db, rig, run.id) == both
    assert await _rrp_read(rig, rig.alice.id, run.id) == both
    assert await _rrp_read(rig, None, run.id) == both  # the system view reads everything
    assert await _rrp_read(rig, rig.bob.id, run.id) == {_RRP_SHARED_REF}

    async def detail(headers: dict[str, str]) -> set[str]:
        url = rig.team.url("bench", "runs", str(run.id))
        response = await client.get(url, headers=headers)
        assert response.status_code == 200, response.text
        return {packet["device_id"] for packet in response.json()["data"]["manifest"]["packets"]}

    assert await detail(alice_headers) == both
    assert await detail(bob_headers) == {_RRP_SHARED_REF}
    # SOLUSDEV-330 P4: a whole-run window ends at the run's end for every viewer (P4 spec 1.12),
    # so her device's packet stamped after the stop no longer stretches her window; her read of
    # it is asserted through the detail above. His window never reaches its time.
    later = _RRP_LATER * 1000
    assert await _rrp_window_end(rig, rig.bob, run.id, shared.id) < later
    assert await _rrp_downloads(client, rig, alice_headers, stopped.artifact_id) == [200, 200]
    assert await _rrp_downloads(client, rig, bob_headers, stopped.artifact_id) == [404, 404]


async def test_a_simulated_runs_unmapped_device_is_read_by_every_member(
    rig: _RrsRig,
    db: AsyncSession,
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """A recording of simulated sessions only is not filtered: a simulated device that is
    mapped to no part is read by everyone who may read the run, and so is its saved manifest."""
    shared = await _lone_part(db, rig.project, "shared board", _RRP_SHARED_REF)
    scene = await _rrp_sim_session(rig, rig.alice)
    await _rrp_tap(rig, scene.id, _RRP_SHARED_REF, shared.id)

    run = await rig.start([scene.id], "A scene")
    await _rrp_tap(rig, scene.id, _RRP_SIM_DEVICE, None)
    stopped = await rig.stop(run_id=run.id)

    attrs = await _attrs(db, run.id)
    assert attrs["summary"]["subject"]["source"] == "sim_session"
    assert "real_sessions" not in attrs and attrs["recorder_only"] is False
    for viewer in (rig.alice.id, rig.bob.id):
        assert _RRP_SIM_DEVICE in await _rrp_read(rig, viewer, run.id)
    for headers in (alice_headers, bob_headers):
        assert await _rrp_downloads(client, rig, headers, stopped.artifact_id) == [200, 200]


async def test_a_real_session_recorded_beside_a_simulated_one_keeps_its_unresolved_device(
    rig: _RrsRig, db: AsyncSession
) -> None:
    """The run's subject says `sim_session` once one session is simulated. The record still
    says a real session was recorded, so the devices that are no part's stay the recorder's."""
    shared = await _lone_part(db, rig.project, "shared board", _RRP_SHARED_REF)
    second = await _lone_part(db, rig.project, "second board", _RRP_SECOND_REF)
    hers = await _part_session(rig, shared)
    scene = await _rrp_sim_session(rig, rig.alice)
    await _rrp_tap(rig, scene.id, _RRP_SECOND_REF, second.id)

    run = await rig.start([hers.id, scene.id], "Board and scene")
    await _rrp_tap(rig, hers.id, _RRP_UNKNOWN, None)
    await rig.stop(run_id=run.id)

    attrs = await _attrs(db, run.id)
    assert attrs["summary"]["subject"]["source"] == "sim_session"
    assert (attrs["real_sessions"], attrs["recorder_only"]) == (True, True)
    assert _RRP_UNKNOWN in await _rrp_read(rig, rig.alice.id, run.id)
    assert _RRP_UNKNOWN not in await _rrp_read(rig, rig.bob.id, run.id)


async def test_a_record_that_names_no_recorder_gives_those_packets_to_the_system_alone(
    rig: _RrsRig, db: AsyncSession
) -> None:
    """A run saved before records stated their recorder: nobody but the system reads the
    packets of a device that is none of its parts'. A lost capture a teammate closes keeps
    the recorder the record states."""
    shared = await _lone_part(db, rig.project, "shared board", _RRP_SHARED_REF)
    hers = await _part_session(rig, shared)
    run = await rig.start([hers.id], "Alice records")
    await _rrp_tap(rig, hers.id, _RRP_SHARED_REF, None)
    await _rrp_tap(rig, hers.id, _RRP_UNKNOWN, None)
    capture = rig.captures.active[run.id]
    await rig.captures.persist(capture, final=False)
    # the API restarted: no capture holds the run, and Bob's stop closes it from its checkpoint
    rig.captures.active.pop(run.id)
    assert capture.task is not None
    capture.task.cancel()

    closed = await rig.stop(run_id=run.id, actor=rig.actor(rig.bob))

    attrs: dict[str, Any] = await _attrs(db, run.id)
    assert closed.status == "interrupted"
    assert (attrs["recorded_by"], attrs["recorder_only"]) == (str(rig.alice.id), True)
    assert _RRP_UNKNOWN in await _rrp_read(rig, rig.alice.id, run.id)
    assert _RRP_UNKNOWN not in await _rrp_read(rig, rig.bob.id, run.id)

    record = await db.get(GraphEntity, run.id, populate_existing=True)
    assert record is not None
    record.attrs = {key: held for key, held in record.attrs.items() if key != "recorded_by"}
    await db.commit()

    for viewer in (rig.alice.id, rig.bob.id):
        assert await _rrp_read(rig, viewer, run.id) == {_RRP_SHARED_REF}
    assert _RRP_UNKNOWN in await _rrp_read(rig, None, run.id)


async def test_a_recording_saved_before_the_rule_keeps_the_rule_it_was_recorded_under(
    rig: _RrsRig,
    db: AsyncSession,
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """A recording made before records said they recorded a real session (no `real_sessions`,
    no `recorder_only`, no `recorded_by`): its unmapped device is read by everyone who may read
    the run, as when it was recorded, and so is its saved manifest. The new rule would leave
    it to nobody, its recorder included."""
    shared = await _lone_part(db, rig.project, "shared board", _RRP_SHARED_REF)
    hers = await _part_session(rig, shared)
    run = await rig.start([hers.id], "Alice records")
    await _rrp_tap(rig, hers.id, _RRP_SHARED_REF, None)
    await _rrp_tap(rig, hers.id, _RRP_UNKNOWN, None, after=_RRP_LATER)
    stopped = await rig.stop(run_id=run.id)
    both = {_RRP_SHARED_REF, _RRP_UNKNOWN}
    assert await _rrp_read(rig, rig.bob.id, run.id) == {_RRP_SHARED_REF}

    record = await db.get(GraphEntity, run.id, populate_existing=True)
    assert record is not None
    older = ("real_sessions", "recorder_only", "recorded_by")
    record.attrs = {key: held for key, held in record.attrs.items() if key not in older}
    await db.commit()

    for viewer in (rig.alice.id, rig.bob.id):
        assert await _rrp_read(rig, viewer, run.id) == both
    for headers in (alice_headers, bob_headers):
        assert await _rrp_downloads(client, rig, headers, stopped.artifact_id) == [200, 200]
