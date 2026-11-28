"""SOLUSDEV-330 P1-06 and P2-05: how one session record is presented to a viewer
(docs/api/bench-sessions.md §6 and §7): `mine`, the recording that names it, the owner's
unresolved devices and link rows left out of a teammate's copy, and the recording named only to
a viewer who may read its run.

Split from test_bench_subjects.py (the 800-line file rule); the record, capture and run helpers
are that file's.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any, cast

from solus_api.graph.read_scope import visibility_attrs
from solus_api.livebench.bench_subject_types import SessionRecording
from solus_api.livebench.bench_subjects import (
    present_session,
    raw_devices_of_others,
    recording_of,
    recording_shown_to,
)
from solus_api.livebench.runs.models import RunSummary
from solus_api.livebench.session_link_types import SessionLinkOut
from solus_api.livebench.sessions import BenchSessionOut, SessionManager
from solus_api.models import GraphEntity
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_subjects import (
    ALICE_ID,
    BOB_ID,
    _sub_captures,
    _sub_manager,
    _sub_project,
    _sub_record,
    _sub_run,
    _sub_subject,
)


def test_recording_of_is_the_running_capture_that_names_the_session() -> None:
    session, other = uuid.uuid4(), uuid.uuid4()
    run = _sub_run(session)
    captures = _sub_captures(_sub_run(other), _sub_run(session, "completed"), run)

    assert recording_of(captures, session) == SessionRecording(
        run_id=run.id, started_at=run.started_at
    )
    assert recording_of(captures, uuid.uuid4()) is None
    assert recording_of(_sub_captures(_sub_run(session, "interrupted")), session) is None
    assert recording_of(None, session) is None


def test_present_session_sets_mine_and_recording_and_nothing_else() -> None:
    record = _sub_record(
        robot_entity_id=uuid.uuid4(),
        part_ids=[uuid.uuid4()],
        subject=_sub_subject(uuid.uuid4()),
        started_via="sol",
        device={"device_ref": "usb:AAA"},
    )
    run = _sub_run(record.id)
    recording = recording_of(_sub_captures(run), record.id)

    mine = present_session(record, viewer_id=ALICE_ID, owner_id=ALICE_ID, recording=recording)
    theirs = present_session(record, viewer_id=BOB_ID, owner_id=ALICE_ID, recording=None)
    nobodys = present_session(record, viewer_id=BOB_ID, owner_id=None, recording=None)

    assert (mine.mine, theirs.mine, nobodys.mine) == (True, False, False)
    assert mine.recording == SessionRecording(run_id=run.id, started_at=run.started_at)
    assert theirs.recording is None
    kept = set(BenchSessionOut.model_fields) - {"mine", "recording"}
    assert mine.model_dump(include=kept) == record.model_dump(include=kept)
    assert (record.mine, record.recording) == (False, None)  # the record given is not changed


def test_raw_devices_of_others_are_what_another_members_real_session_keeps_unresolved() -> None:
    """The one rule for "hidden for being unresolved" (§6): the manager's `raw_device_owners`
    names the member; a device nobody owns, the viewer's own and one it does not list are not
    hidden."""
    owners = {"hers": ALICE_ID, "his": BOB_ID, "nobodys": None}
    manager = cast(SessionManager, SimpleNamespace(raw_device_owners=lambda project: owners))

    assert raw_devices_of_others(manager, uuid.uuid4(), BOB_ID) == frozenset({"hers"})
    assert raw_devices_of_others(manager, uuid.uuid4(), ALICE_ID) == frozenset({"his"})
    assert raw_devices_of_others(_sub_manager(), uuid.uuid4(), BOB_ID) == frozenset()


def test_present_session_leaves_the_owners_unresolved_devices_out_of_a_teammates_record() -> None:
    """Decision 17 on the session record (§7): a teammate reads neither the id of the owner's
    unresolved device, nor how many packets were unresolved, nor the window its channels are
    in. The owner's view is the record; so is a teammate's copy of one that counted no
    unresolved packet, but for the window, which only the owner reads."""
    window = {"signals": {"raw.current": {"mean": 1.5}, "servo1.position": {"mean": 0.2}}}
    record = _sub_record(
        device_ids=["raw-x", "usb:AAA/1"],
        counts={"ingested": 4, "unresolved": 3},
        last_summary=window,
    )
    hers = frozenset({"raw-x", "another-session's"})
    resolved = record.model_copy(update={"counts": {"ingested": 4, "unresolved": 0}})

    theirs = present_session(
        record, viewer_id=BOB_ID, owner_id=ALICE_ID, recording=None, others_raw=hers
    )
    mine = present_session(
        record, viewer_id=ALICE_ID, owner_id=ALICE_ID, recording=None, others_raw=hers
    )
    none_of_them = present_session(
        resolved, viewer_id=BOB_ID, owner_id=ALICE_ID, recording=None, others_raw=frozenset("z")
    )

    assert theirs.device_ids == ["usb:AAA/1"]
    assert theirs.counts == {"ingested": 4, "unresolved": 0}
    assert theirs.last_summary is None
    assert "raw" not in theirs.model_dump_json()
    kept = set(BenchSessionOut.model_fields) - {"mine", "recording"}
    assert mine.model_dump(include=kept) == record.model_dump(include=kept)
    kept -= {"last_summary"}
    assert none_of_them.model_dump(include=kept) == resolved.model_dump(include=kept)
    assert none_of_them.last_summary is None
    assert record.device_ids == ["raw-x", "usb:AAA/1"]  # the record given is not changed
    assert (record.counts, record.last_summary) == ({"ingested": 4, "unresolved": 3}, window)


def _sub_links() -> list[dict[str, Any]]:
    """Two link rows as a session dumps them: a board that resolved to a part, one that did not."""
    rows = (
        SessionLinkOut(source="usb:AAA", status="connected", packets=9, resolved=True),
        SessionLinkOut(source="raw-x", status="connected", packets=3),
    )
    return [row.model_dump(mode="json") for row in rows]


def test_present_session_shows_another_members_real_links_only_where_they_resolved() -> None:
    """Link rows (P2-05) follow the unresolved-device rule (§6): the owner reads every row; a
    teammate of a real session reads only rows that resolved to a part. A sim session, and one
    nobody owns, keep no unresolved device of their own, so every row reaches every viewer."""
    real = _sub_record(links=_sub_links())
    sim = _sub_record(mode="sim", links=_sub_links())

    def sources(record: BenchSessionOut, viewer: uuid.UUID, owner: uuid.UUID | None) -> list[str]:
        shown = present_session(record, viewer_id=viewer, owner_id=owner, recording=None)
        return [row["source"] for row in shown.links]

    assert sources(real, ALICE_ID, ALICE_ID) == ["usb:AAA", "raw-x"]
    assert sources(real, BOB_ID, ALICE_ID) == ["usb:AAA"]
    assert sources(real, BOB_ID, None) == ["usb:AAA", "raw-x"]
    assert sources(sim, BOB_ID, ALICE_ID) == ["usb:AAA", "raw-x"]
    assert len(real.links) == 2  # the record given is not changed


async def _sub_run_record(db: AsyncSession, project: uuid.UUID, run: RunSummary) -> GraphEntity:
    """The stored record of a run, as a start files it."""
    from solus_api.livebench.runs import store

    row = store.new_record(project, run, ALICE_ID)
    db.add(row)
    await db.flush()
    return row


async def test_a_recording_is_named_only_to_a_viewer_who_may_read_its_run(
    db: AsyncSession,
) -> None:
    """`recording` is set per viewer (§7): a run of hardware its onboarder keeps out of the
    graph is never named to a teammate, and a running capture with no record is named to
    nobody. A session no running capture names reads no record at all."""
    project, session = await _sub_project(db), uuid.uuid4()
    run = _sub_run(session)
    captures = _sub_captures(run)
    named = SessionRecording(run_id=run.id, started_at=run.started_at)

    unfiled = await recording_shown_to(db, captures, project, ALICE_ID, session)
    row = await _sub_run_record(db, project, run)
    in_graph = [
        await recording_shown_to(db, captures, project, viewer, session)
        for viewer in (ALICE_ID, BOB_ID)
    ]
    row.attrs = {**row.attrs, **visibility_attrs(in_graph=False, onboarded_by=ALICE_ID)}
    await db.flush()
    hidden = [
        await recording_shown_to(db, captures, project, viewer, session)
        for viewer in (ALICE_ID, BOB_ID)
    ]
    elsewhere = await recording_shown_to(db, captures, uuid.uuid4(), ALICE_ID, session)
    no_database = cast(AsyncSession, None)

    assert unfiled is None
    assert in_graph == [named, named]
    assert hidden == [named, None]
    assert elsewhere is None  # another project's record is no record
    assert await recording_shown_to(no_database, captures, project, BOB_ID, uuid.uuid4()) is None
    assert await recording_shown_to(no_database, None, project, BOB_ID, session) is None
