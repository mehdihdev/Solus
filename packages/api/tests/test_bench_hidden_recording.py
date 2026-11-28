"""SOLUSDEV-330 P1 (docs/api/bench-sessions.md §7, docs/api/hardware.md §1a): a run hidden from
a viewer is never named to them.

One recording can cover a session a teammate may see and a session of hardware its onboarder
keeps out of the graph. That run takes the hidden hardware's visibility, so every run route is
`404` for the teammate. The session they may see must then not name it either: not in its
`recording`, not in the `already_recording` refusal, and `bench.stop_session` must not try to
stop a run its caller cannot read.

The benches are the recording service's and the session tools' own rigs: a real session manager
and capture manager over the test database, no device opened.
"""

from __future__ import annotations

import uuid

import pytest
from solus_api.agent.tools.bench_tool_types import LIST_SESSIONS, RECORD, STOP_SESSION
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import GraphReadScope, bind_scope, current_scope
from solus_api.livebench.bench_session_service import visible_session, visible_sessions
from solus_api.livebench.runs import store
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_session_tools import (
    _bst_code,
    _bst_ok,
    _bst_part_session,
    _bst_rows,
    _bst_run_status,
    _BstRig,
)
from test_bench_session_tools import bst as bst
from test_run_recording_service import _part_session, _refusal, _RrsRig
from test_run_recording_service import rig as rig
from test_run_subject import _hide, _lone_part

_BHR_SHARED_REF = "usb:SHARED-BOARD-0001"
_BHR_PRIVATE_REF = "usb:PRIVATE-BOARD-0001"


async def test_a_run_hidden_from_a_teammate_is_never_named_to_them(
    rig: _RrsRig, db: AsyncSession
) -> None:
    """Alice records a board in the graph and a board she keeps out of it as one run. Bob may
    see the first session: its `recording` is empty for him, and his own start on it is still
    `already_recording`, with no run named. Alice reads the run on both."""
    shared = await _lone_part(db, rig.project, "shared board", _BHR_SHARED_REF)
    private = await _lone_part(db, rig.project, "private board", _BHR_PRIVATE_REF)
    await _hide(db, rig.alice.id, private.id)
    seen, unseen = await _part_session(rig, shared), await _part_session(rig, private)
    run = await rig.start([seen.id, unseen.id], "Both")

    with bind_scope(GraphReadScope(rig.project, viewer_id=rig.bob.id)):
        read = await _refusal(store.record(db, rig.project, run.id))
    hers = await visible_sessions(rig.deps, db, rig.project, rig.alice.id)
    his = await visible_sessions(rig.deps, db, rig.project, rig.bob.id)
    his_detail = await visible_session(rig.deps, db, rig.project, rig.bob.id, seen.id)
    with pytest.raises(APIError) as his_start:
        await rig.start([seen.id], "Mine", actor=rig.actor(rig.bob))
    with pytest.raises(APIError) as her_start:
        await rig.start([seen.id], "Again")

    assert read == (404, "not_found")  # the run is hidden from Bob
    named = {record.id: record.recording.run_id for record in hers if record.recording}
    assert named == {seen.id: run.id, unseen.id: run.id}
    assert [(record.id, record.recording) for record in his] == [(seen.id, None)]
    assert his_detail.recording is None
    refusal = his_start.value
    assert (refusal.status_code, refusal.code, refusal.details) == (409, "already_recording", [])
    assert her_start.value.details == [{"run_id": str(run.id)}]
    assert list(rig.captures.active) == [run.id]  # and nothing else started


async def test_a_run_with_a_root_hidden_from_its_recorder_is_not_named_to_her_either(
    rig: _RrsRig, db: AsyncSession
) -> None:
    """A run with any root hidden from the viewer is `404` for them, whatever the record's own
    flags say. Alice records a board she keeps out of the graph with a board in it; Bob then
    keeps the second one out. The record's flags are still hers, but she no longer sees every
    root, so no run route answers her: her sessions name no recording, and her next start is
    `already_recording` with no run named. One rule, the store's (`store.readable_by`)."""
    private = await _lone_part(db, rig.project, "private board", _BHR_PRIVATE_REF)
    shared = await _lone_part(db, rig.project, "shared board", _BHR_SHARED_REF)
    await _hide(db, rig.alice.id, private.id)
    first, second = await _part_session(rig, private), await _part_session(rig, shared)
    run = await rig.start([first.id, second.id], "Both")
    before = await visible_sessions(rig.deps, db, rig.project, rig.alice.id)
    with bind_scope(GraphReadScope(rig.project, viewer_id=rig.bob.id)):
        # asked for Alice while Bob's scope is bound: the answer is hers, the scope stays his
        hers_before = await store.readable_by(db, rig.project, run.id, rig.alice.id)
        still_bound = current_scope(rig.project).viewer_id
    his_before = await store.readable_by(db, rig.project, run.id, rig.bob.id)

    await _hide(db, rig.bob.id, shared.id)
    with bind_scope(GraphReadScope(rig.project, viewer_id=rig.alice.id)):
        read = await _refusal(store.record(db, rig.project, run.id))
    after = await visible_sessions(rig.deps, db, rig.project, rig.alice.id)
    with pytest.raises(APIError) as again:
        await rig.start([first.id], "Again")

    named = {record.id: record.recording.run_id for record in before if record.recording}
    assert named == {first.id: run.id, second.id: run.id}
    assert (hers_before, his_before, still_bound) == (True, False, rig.bob.id)
    assert read == (404, "not_found")  # a root is hidden from her: no run route answers
    assert [(record.id, record.recording) for record in after] == [
        (first.id, None),
        (second.id, None),
    ]
    refusal = again.value
    assert (refusal.status_code, refusal.code, refusal.details) == (409, "already_recording", [])
    for viewer in (rig.alice.id, rig.bob.id):
        assert await store.readable_by(db, rig.project, run.id, viewer) is False
    assert await store.readable_by(db, rig.project, uuid.uuid4(), rig.alice.id) is False
    assert await store.readable_by(db, uuid.uuid4(), run.id, rig.alice.id) is False


async def test_stop_session_does_not_act_on_a_run_its_caller_cannot_read(
    bst: _BstRig, db: AsyncSession
) -> None:
    """The session Bob may see is the last active one of a run hidden from him. His
    `bench.list_sessions` names no recording on it, and his `bench.stop_session` stops the
    session without saving, or naming, that run: the same as a stop through the route."""
    _, seen = await _bst_part_session(bst, db, bst.alice, "shared board")
    _, unseen = await _bst_part_session(bst, db, bst.alice, "private board", hidden=True)
    run = _bst_ok(await bst.call(bst.alice, RECORD, {"action": "start"}))  # both of her sessions
    await bst.manager.stop(bst.project, unseen)

    hers = _bst_rows(_bst_ok(await bst.call(bst.alice, LIST_SESSIONS, {"status": "active"})))
    listed = await bst.call(bst.bob, LIST_SESSIONS, {})
    refused = await bst.call(bst.bob, RECORD, {"action": "start", "session_ids": [str(seen)]})
    stopped = await bst.call(bst.bob, STOP_SESSION, {"session_id": str(seen)})

    assert run["session_ids"] == [str(seen), str(unseen)]
    assert hers[str(seen)]["recording"]["run_id"] == run["run_id"]
    his = _bst_rows(_bst_ok(listed))
    assert set(his) == {str(seen)} and his[str(seen)]["recording"] is None
    assert _bst_code(refused) is ToolErrorCode.UNAVAILABLE  # already recording, no run named
    value = _bst_ok(stopped)
    assert (value["session_id"], value["status"]) == (str(seen), "ended")
    assert "run_saved" not in value
    said = " ".join(result.model_dump_json() for result in (listed, refused, stopped))
    assert run["run_id"] not in said and "private board" not in said
    assert bst.manager.get(bst.project, seen).status == "ended"
    # Bob saved nothing: the run is its capture's to close, as after a stop through the route
    assert await _bst_run_status(db, run["run_id"]) in {"running", "interrupted"}
    assert uuid.UUID(run["run_id"]) not in {
        record.recording.run_id
        for record in await visible_sessions(bst.deps, db, bst.project, bst.bob)
        if record.recording
    }
