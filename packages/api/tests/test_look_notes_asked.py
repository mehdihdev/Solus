"""SOLUSDEV-330 review round 2, finding 1 (decision 17): a note built from a look that carried a
question is its asker's alone, failing closed.

A question is free text from the asker's own view; it can name hardware only the asker sees, and
the model's words can repeat it. The stored note keeps two more server-only keys, `asked_by` (the
person the look was asked by and billed to) and `asked` (whether the request carried a question).
The gate refuses, as an unknown finding, unless `asked` is exactly False or `asked_by` is the
reader; a note without `asked_by` is refused for everyone.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

import pytest
from solus_api.livebench.looks import look_notes
from solus_api.livebench.looks.look_types import LookNoteOut
from solus_api.models import GraphEntity
from sqlalchemy.ext.asyncio import AsyncSession
from test_look_notes import (
    _tln_kept,
    _tln_note,
    _tln_part,
    _tln_request,
    _tln_still,
    _TlnBench,
    _TlnLook,
    tln,
)
from test_run_subject import _hide

__all__ = ["tln"]  # the bench fixture, used here by name

_TLNA_HIDDEN = "secret harness G7"


async def _tlna_reads(
    db: AsyncSession, tln: _TlnBench, look: _TlnLook, viewer: uuid.UUID
) -> tuple[Any, list[bytes | None]]:
    note = await _tln_note(db, tln, look, viewer)
    return note, [await _tln_still(db, tln, look, viewer, s) for s in look.stills]


async def _tlna_stored(tln: _TlnBench, look: _TlnLook) -> dict[str, Any]:
    stored: dict[str, Any] = json.loads(await tln.store.inner.get(str(look.note)))
    return stored


async def _tlna_asked(db: AsyncSession, tln: _TlnBench) -> _TlnLook:
    """Alice keeps part G out of the graph and asks about it by name; the look offers only the
    camera and the motor, both visible to Bob."""
    hidden = await _tln_part(db, tln.project, "harness", _TLNA_HIDDEN)
    await _hide(db, tln.alice, hidden)
    question = f"Is the {_TLNA_HIDDEN} rubbing the frame?"
    return await _tln_kept(db, tln, _tln_request(tln, uuid.uuid4(), question=question))


async def test_a_note_keeps_who_asked_and_whether_there_was_a_question_off_the_wire(
    db: AsyncSession, tln: _TlnBench
) -> None:
    asked = await _tlna_asked(db, tln)
    plain = await _tln_kept(db, tln, _tln_request(tln, uuid.uuid4()))

    stored, bare = await _tlna_stored(tln, asked), await _tlna_stored(tln, plain)
    note = await _tln_note(db, tln, asked, tln.alice)
    row = await db.get(GraphEntity, asked.finding, populate_existing=True)

    assert (stored["asked_by"], stored["asked"]) == (str(tln.alice), True)
    assert (bare["asked_by"], bare["asked"]) == (str(tln.alice), False)
    assert note is not None and set(note.model_dump()) == set(LookNoteOut.model_fields)
    assert row is not None and not {"asked", "asked_by"} & set(row.attrs["evidence"])


async def test_a_look_with_a_question_is_its_askers_alone(
    db: AsyncSession, tln: _TlnBench, caplog: pytest.LogCaptureFixture
) -> None:
    look = await _tlna_asked(db, tln)
    stills = {str(s) for s in look.stills}

    hers = await _tlna_reads(db, tln, look, tln.alice)
    tln.store.read.clear()
    with caplog.at_level(logging.INFO, logger=look_notes.__name__):
        his = await _tlna_reads(db, tln, look, tln.bob)

    assert hers[0] is not None and None not in hers[1]
    assert his == (None, [None] * len(look.stills))
    assert not set(tln.store.read) & stills
    lines = [r.getMessage() for r in caplog.records if r.name == look_notes.__name__]
    assert lines and all(line.endswith("reason=asked") for line in lines)
    assert _TLNA_HIDDEN not in caplog.text


async def test_a_look_with_no_question_is_read_by_a_teammate_who_sees_its_parts(
    db: AsyncSession, tln: _TlnBench
) -> None:
    look = await _tln_kept(db, tln, _tln_request(tln, uuid.uuid4()))

    note, stills = await _tlna_reads(db, tln, look, tln.bob)

    assert note is not None and None not in stills


@pytest.mark.parametrize(
    ("dropped", "changed", "alice_reads"),
    [
        (("asked", "asked_by"), {}, False),
        (("asked_by",), {}, False),
        (("asked",), {}, True),
        ((), {"asked": "false"}, True),
        ((), {"asked": False, "asked_by": 7}, False),
        ((), {"asked": False, "asked_by": "not-an-id"}, False),
    ],
)
async def test_a_note_missing_or_mistyping_the_keys_is_refused_but_to_its_asker(
    db: AsyncSession, tln: _TlnBench, dropped: tuple[str, ...], changed: dict[str, Any],
    alice_reads: bool,
) -> None:  # fmt: skip
    look = await _tln_kept(db, tln, _tln_request(tln, uuid.uuid4()))
    stored = await _tlna_stored(tln, look)
    body = {k: v for k, v in stored.items() if k not in dropped} | changed
    await tln.store.inner.put(str(look.note), json.dumps(body).encode())

    his = await _tlna_reads(db, tln, look, tln.bob)
    hers = await _tln_note(db, tln, look, tln.alice)

    assert his == (None, [None] * len(look.stills))
    assert (hers is not None) is alice_reads
