"""SOLUSDEV-330 P1 fixes: a run takes the most restrictive visibility of everything it records
(livebench/runs/run_recording_service.py, capture.py, store.py; docs/api/bench-runs.md "Per
viewer", docs/api/hardware.md §1a).

- Every recorded session's stated root is a root of the run from its first save, also a session
  that has resolved nothing yet.
- A raw device session (it names no hardware; its opener's alone) recorded with other sessions
  makes the run its opener's alone, for good.
- A part that resolves after the start is picked up at the next save: the run's roots and flags
  follow it, and Add to graph / Remove from graph matches the run.

The bench is the recording service's own rig: a real session manager and capture manager over
the test database, no device opened.
"""

from __future__ import annotations

import uuid
from typing import Any

from httpx import AsyncClient
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.livebench.bench_subject_types import BenchSubject
from solus_api.livebench.runs import store
from solus_api.models import SolusEntry, User
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_run_recording_service import _loaded, _part_session, _RrsRig, _session, _stream
from test_run_recording_service import rig as rig
from test_run_subject import _attrs, _hide, _lone_part

_RRV_SHARED_REF = "usb:SHARED-BOARD-0007"
_RRV_PRIVATE_REF = "usb:PRIVATE-BOARD-0007"
_RRV_RAW_REF = "usb:UNKNOWN-BOARD-0007"
_RRV_FLAGS = ("in_graph", "onboarded_by")


async def _rrv_reads(db: AsyncSession, rig: _RrsRig, viewer: User, run_id: uuid.UUID) -> bool:
    """Whether `viewer` reads the run: its record and the run list answer the same."""
    found = True
    async with rig.maker() as fresh:  # the service and the capture wrote through their own
        with bind_scope(GraphReadScope(rig.project, viewer_id=viewer.id)):
            try:
                await store.record(fresh, rig.project, run_id)
            except APIError as error:
                assert error.status_code == 404
                found = False
        rows, _ = await store.list_records(fresh, rig.project, viewer.id, limit=20, cursor=None)
        assert (run_id in {row.id for row in rows}) is found
    return found


async def _rrv_flags(db: AsyncSession, run_id: uuid.UUID) -> dict[str, Any]:
    attrs = await _attrs(db, run_id)
    return {key: attrs[key] for key in _RRV_FLAGS if key in attrs}


async def _rrv_filed_flags(
    db: AsyncSession, run_id: uuid.UUID, artifact_id: uuid.UUID | None
) -> dict[str, Any]:
    """The visibility flags of a finished run: its record's alone. SOLUSDEV-330 P4 (decision
    22): the run's manifest is named (`artifact_id`) and filed as no `.solus` document."""
    filed = await db.scalars(select(SolusEntry).where(SolusEntry.artifact_id == artifact_id))
    assert artifact_id is not None and filed.first() is None
    return await _rrv_flags(db, run_id)


async def _rrv_set(
    client: AsyncClient, rig: _RrsRig, headers: dict[str, str], entity: uuid.UUID, in_graph: bool
) -> None:
    url = rig.team.url("hardware", "entities", str(entity), "graph")
    response = await client.put(url, headers=headers, json={"in_graph": in_graph})
    assert response.status_code == 200, response.text


async def test_a_hidden_session_that_has_streamed_nothing_yet_hides_the_run_from_its_first_save(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, alice_headers: dict[str, str]
) -> None:
    """Alice records a board in the graph and the session she just opened on a board she keeps
    out of it, which has not sent a packet yet. Its stated root is a root of the run at once."""
    shared = await _lone_part(db, rig.project, "shared board", _RRV_SHARED_REF)
    private = await _lone_part(db, rig.project, "private board", _RRV_PRIVATE_REF)
    await _hide(db, rig.alice.id, private.id)
    hers = {"in_graph": False, "onboarded_by": str(rig.alice.id)}
    seen = await _part_session(rig, shared)
    silent = await _session(
        rig, BenchSubject(kind="part", root_id=private.id, name=private.name), provider="hardware"
    )
    assert silent.part_ids == []

    run = await rig.start([seen.id, silent.id], "Both")

    roots = (await _attrs(db, run.id))["subject_roots"]
    assert sorted(roots) == sorted([str(shared.id), str(private.id)])
    assert await _rrv_flags(db, run.id) == hers
    assert not await _rrv_reads(db, rig, rig.bob, run.id)
    assert await _rrv_reads(db, rig, rig.alice, run.id)

    # the hidden board starts streaming: its packets are in the run, which stays hers alone
    await _stream(rig, silent.id, _RRV_PRIVATE_REF, private.id, **{"board.position": 3.0})
    await rig.captures.persist(rig.captures.active[run.id], final=False)
    assert not await _rrv_reads(db, rig, rig.bob, run.id)
    stopped = await rig.stop(run_id=run.id)
    devices = {packet.device_id for packet in (await _loaded(db, rig, run.id)).packets}
    assert devices == {_RRV_PRIVATE_REF}
    assert not await _rrv_reads(db, rig, rig.bob, run.id)
    assert await _rrv_filed_flags(db, run.id, stopped.artifact_id) == hers

    # Add to graph matches the run by that root: the teammate reads it once the board is added
    await _rrv_set(client, rig, alice_headers, private.id, True)
    assert await _rrv_reads(db, rig, rig.bob, run.id)
    assert "in_graph" not in await _rrv_filed_flags(db, run.id, stopped.artifact_id)


async def test_a_raw_device_session_recorded_with_others_makes_the_run_its_openers_alone(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, alice_headers: dict[str, str]
) -> None:
    """A real session that names no hardware yet is its opener's alone (bench-sessions.md §6).
    Recorded beside a session the team may see, it is not refused: the run is its opener's
    alone, and stays so whatever its roots do."""
    shared = await _lone_part(db, rig.project, "shared board", _RRV_SHARED_REF)
    await _hide(db, rig.alice.id, shared.id)
    await _rrv_set(client, rig, alice_headers, shared.id, True)  # in the graph, hers to remove
    hers = {"in_graph": False, "onboarded_by": str(rig.alice.id)}
    seen = await _part_session(rig, shared)
    raw = await _session(rig, None, provider="hardware")

    run = await rig.start([seen.id, raw.id], "Board and unknown device")

    attrs = await _attrs(db, run.id)
    assert attrs["only_for"] == str(rig.alice.id)
    assert await _rrv_flags(db, run.id) == hers
    assert not await _rrv_reads(db, rig, rig.bob, run.id)
    assert await _rrv_reads(db, rig, rig.alice, run.id)

    await _stream(rig, raw.id, _RRV_RAW_REF, None, **{"mystery.value": 1.0})
    await rig.captures.persist(rig.captures.active[run.id], final=False)
    assert (await _attrs(db, run.id))["only_for"] == str(rig.alice.id)
    assert not await _rrv_reads(db, rig, rig.bob, run.id)
    stopped = await rig.stop(run_id=run.id)
    assert await _rrv_filed_flags(db, run.id, stopped.artifact_id) == hers

    # Remove and Add of its root never move it: it is not of that root alone
    for in_graph in (False, True):
        await _rrv_set(client, rig, alice_headers, shared.id, in_graph)
        assert await _rrv_flags(db, run.id) == hers
        assert await _rrv_filed_flags(db, run.id, stopped.artifact_id) == hers
        assert not await _rrv_reads(db, rig, rig.bob, run.id)
        assert await _rrv_reads(db, rig, rig.alice, run.id)


async def test_a_raw_device_session_recorded_alone_as_a_robot_keeps_the_robots_visibility(
    rig: _RrsRig, db: AsyncSession
) -> None:
    """One session and a `robot_id`: the snapshot's identity check holds the session to that
    robot, so the run is the robot's, as before."""
    from fixtures.fake_arm import DEVICE_REF
    from test_run_subject import _arm

    arm = await _arm(db, rig.project)
    raw = await _session(rig, None, device={"device_ref": DEVICE_REF})

    run = await rig.start([raw.id], robot_id=arm.robot)

    attrs = await _attrs(db, run.id)
    assert "only_for" not in attrs and attrs["subject_roots"] == [str(arm.robot)]
    assert await _rrv_reads(db, rig, rig.bob, run.id)


async def test_a_part_that_resolves_after_the_start_is_picked_up_at_the_next_save(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, alice_headers: dict[str, str]
) -> None:
    """A session with no stated root resolves a board in the graph, and is recorded. It then
    resolves a board Alice keeps out of the graph: the next checkpoint adds that root, so the
    run is hers alone, and the final save and Add to graph follow it."""
    shared = await _lone_part(db, rig.project, "shared board", _RRV_SHARED_REF)
    private = await _lone_part(db, rig.project, "private board", _RRV_PRIVATE_REF)
    await _hide(db, rig.alice.id, private.id)
    hers = {"in_graph": False, "onboarded_by": str(rig.alice.id)}
    bench = await _session(rig, None, provider="hardware")
    await _stream(rig, bench.id, _RRV_SHARED_REF, shared.id, **{"board.position": 0.0})

    run = await rig.start([bench.id], "One device, then another")

    assert (await _attrs(db, run.id))["subject_roots"] == [str(shared.id)]
    assert await _rrv_flags(db, run.id) == {}
    assert await _rrv_reads(db, rig, rig.bob, run.id)

    await _stream(rig, bench.id, _RRV_PRIVATE_REF, private.id, **{"board.position": 5.0})
    await rig.captures.persist(rig.captures.active[run.id], final=False)

    assert (await _attrs(db, run.id))["subject_roots"] == [str(shared.id), str(private.id)]
    assert await _rrv_flags(db, run.id) == hers
    assert not await _rrv_reads(db, rig, rig.bob, run.id)
    assert await _rrv_reads(db, rig, rig.alice, run.id)
    stopped = await rig.stop(run_id=run.id)
    assert await _rrv_flags(db, run.id) == hers
    assert await _rrv_filed_flags(db, run.id, stopped.artifact_id) == hers
    assert (await _attrs(db, run.id))["subject_roots"] == [str(shared.id), str(private.id)]

    await _rrv_set(client, rig, alice_headers, private.id, True)
    assert await _rrv_reads(db, rig, rig.bob, run.id)
    await _rrv_set(client, rig, alice_headers, private.id, False)
    assert not await _rrv_reads(db, rig, rig.bob, run.id)
