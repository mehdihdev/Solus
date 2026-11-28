"""SOLUSDEV-330 review round 1, findings 1 and 3 (P7 B13 (a); decision 17): a look's note and
stills follow every part the look was OFFERED, not only its camera and its run.

The stored note keeps two server-only keys, `offered_ids` and `scan_device`; neither reaches the
wire, the finding's evidence or a log line. A reader gets the None of an unknown finding (for the
note and for every still, no still byte returned) when an offered part is hidden from them or no
longer live, when a recorded look's scan device is recorder-only for them, or when the stored note
holds no valid list (a note written before the rule: refused for everyone).
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any, Final

import pytest
from fastapi import FastAPI
from solus_api.graph.read_scope import IN_GRAPH, visibility_attrs
from solus_api.livebench.looks import look_notes
from solus_api.livebench.looks.look_types import LookNoteOut
from solus_api.models import GraphEntity
from sqlalchemy.ext.asyncio import AsyncSession
from test_look_notes import (
    _TLN_WHAT,
    _tln_kept,
    _tln_note,
    _tln_request,
    _tln_run,
    _tln_still,
    _TlnBench,
    _TlnLook,
    tln,
)
from test_recorded_run_reader import _TRD_LOOSE
from test_run_subject import _hide

__all__ = ["tln"]  # the bench fixture, used here by name

#: Every key the wire's note carries: the stored note's other keys never reach it.
_TLNO_WIRE: Final = set(LookNoteOut.model_fields)


async def _tlno_show(db: AsyncSession, *ids: uuid.UUID) -> None:
    for entity_id in ids:
        row = await db.get(GraphEntity, entity_id, populate_existing=True)
        assert row is not None
        kept = {key: value for key, value in row.attrs.items() if key != IN_GRAPH}
        row.attrs = {**kept, **visibility_attrs(in_graph=True, onboarded_by=None)}
    await db.commit()


async def _tlno_reads(
    db: AsyncSession, tln: _TlnBench, look: _TlnLook, viewer: uuid.UUID
) -> tuple[Any, list[bytes | None]]:
    note = await _tln_note(db, tln, look, viewer)
    return note, [await _tln_still(db, tln, look, viewer, s) for s in look.stills]


async def _tlno_stored(tln: _TlnBench, look: _TlnLook) -> dict[str, Any]:
    stored: dict[str, Any] = json.loads(await tln.store.inner.get(str(look.note)))
    return stored


async def test_the_stored_note_keeps_the_offered_ids_and_the_wire_and_evidence_never_carry_them(
    db: AsyncSession, tln: _TlnBench
) -> None:
    look = await _tln_kept(db, tln, _tln_request(tln, uuid.uuid4()))

    stored = await _tlno_stored(tln, look)
    note = await _tln_note(db, tln, look, tln.alice)
    row = await db.get(GraphEntity, look.finding, populate_existing=True)

    assert stored["offered_ids"] == [str(tln.camera), str(tln.motor)]
    assert stored["scan_device"] is None
    assert note is not None and set(note.model_dump()) == _TLNO_WIRE
    assert row is not None
    assert not {"offered_ids", "scan_device"} & set(row.attrs["evidence"])


async def test_a_teammate_reads_nothing_of_a_look_that_offered_a_part_hidden_from_them(
    db: AsyncSession, tln: _TlnBench, caplog: pytest.LogCaptureFixture
) -> None:
    """Alice keeps the motor out of the graph; her look offers it (P2) and the concern is on it.
    The camera stays visible to Bob. Back in the graph (the control), Bob reads the look."""
    await _hide(db, tln.alice, tln.motor)
    look = await _tln_kept(db, tln, _tln_request(tln, uuid.uuid4()))
    stills = {str(s) for s in look.stills}

    hers = await _tlno_reads(db, tln, look, tln.alice)
    tln.store.read.clear()
    with caplog.at_level(logging.INFO, logger=look_notes.__name__):
        his = await _tlno_reads(db, tln, look, tln.bob)
    read_for_bob = set(tln.store.read)
    await _tlno_show(db, tln.motor)
    shown = await _tlno_reads(db, tln, look, tln.bob)

    assert hers[0] is not None and hers[0].what == _TLN_WHAT and None not in hers[1]
    assert his == (None, [None] * len(look.stills))
    assert not read_for_bob & stills  # no still byte is read, so none is returned
    lines = [r.getMessage() for r in caplog.records if r.name == look_notes.__name__]
    assert len(lines) == 1 + len(look.stills)
    assert all(line.endswith("reason=offered") for line in lines)
    assert _TLN_WHAT not in caplog.text and "elbow motor" not in caplog.text
    assert shown[0] is not None and shown[0] == hers[0] and shown[1] == hers[1]


async def test_an_offered_part_deleted_after_the_look_refuses_every_reader(
    db: AsyncSession, tln: _TlnBench
) -> None:
    look = await _tln_kept(db, tln, _tln_request(tln, uuid.uuid4()))
    row = await db.get(GraphEntity, tln.motor, populate_existing=True)
    assert row is not None
    row.deleted_at = datetime.now(UTC)
    await db.commit()

    for viewer in (tln.alice, tln.bob):
        assert await _tlno_reads(db, tln, look, viewer) == (None, [None] * len(look.stills))


@pytest.mark.parametrize(
    "offered",
    ["missing", None, "not a list", [], ["not-an-id"], [7], "nine"],
)
async def test_a_stored_note_without_a_valid_offered_list_is_refused_for_everyone(
    db: AsyncSession, tln: _TlnBench, offered: Any
) -> None:
    look = await _tln_kept(db, tln, _tln_request(tln, uuid.uuid4()))
    stored = await _tlno_stored(tln, look)
    body = {key: value for key, value in stored.items() if key != "offered_ids"}
    if offered == "nine":  # more ids than a look offers
        body["offered_ids"] = [str(tln.camera)] * 9
    elif offered != "missing":
        body["offered_ids"] = offered
    await tln.store.inner.put(str(look.note), json.dumps(body).encode())

    for viewer in (tln.alice, tln.bob):
        assert await _tlno_reads(db, tln, look, viewer) == (None, [None] * len(look.stills))


async def test_a_recorded_look_whose_scan_is_a_recorder_only_device_is_the_recorders_alone(
    db: AsyncSession, app: FastAPI, tln: _TlnBench
) -> None:
    """The run records a real session; its loose board is none of its parts' (recorder-only).
    Bob may read the run, but not a look that used that board's scan; a look with no scan he
    reads."""
    run = await _tln_run(db, app, tln)
    scanned = await _tln_kept(
        db, tln, _tln_request(tln, run, recorded=True, scan_device=_TRD_LOOSE)
    )
    other = await _tln_run(db, app, tln)
    bare = await _tln_kept(db, tln, _tln_request(tln, other, recorded=True))

    assert (await _tlno_stored(tln, scanned))["scan_device"] == _TRD_LOOSE
    hers = await _tlno_reads(db, tln, scanned, tln.alice)
    his = await _tlno_reads(db, tln, scanned, tln.bob)
    assert hers[0] is not None and None not in hers[1]
    assert his == (None, [None] * len(scanned.stills))
    assert (await _tln_note(db, tln, bare, tln.bob)) is not None
