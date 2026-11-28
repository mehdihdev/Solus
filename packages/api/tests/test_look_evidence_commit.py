"""SOLUSDEV-330 review round 2, findings 3/7 and 4: `keep_look` around its commit.

- An ambiguous commit (it raises anything, also a cancel) KEEPS the bytes the transaction's rows
  hold (the stills that got rows and the note); only the staged stills the bound left out are
  deleted. A commit that applied leaves a readable finding; one that never applied leaves at most
  4 inert blobs with no row, logged once with the look id and their count.
- Once the commit succeeded, `keep_look` returns the finding's id: a cancel during the leftover
  cleanup cannot lose it.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Final

import pytest
from solus_api.livebench.looks import look_evidence
from solus_api.livebench.looks.look_evidence import keep_look
from solus_api.livebench.looks.look_notes import read_look_note
from solus_api.livebench.looks.look_types import LOOK_BUCKET_MAX_BYTES, LOOK_NOTE_MAX_BYTES
from sqlalchemy.ext.asyncio import AsyncSession
from test_look_evidence import (
    _tle_artifacts,
    _tle_fill,
    _tle_findings,
    _tle_raised,
    _tle_request,
    _TleBench,
    _TleFailingStore,
    bench,
)

__all__ = ["bench"]  # the fixture, used here by name

_TLEC_TTL: Final = 3600
_TLEC_WAIT_S: Final = 10


def _tlec_commit(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, error: BaseException, *, applied: bool
) -> None:
    """The session's commit raises `error`, after the server applied it or before."""
    real: Callable[[], Awaitable[None]] = db.commit

    async def commit() -> None:
        if applied:
            await real()
        raise error

    monkeypatch.setattr(db, "commit", commit)


async def _tlec_readable(db: AsyncSession, bench: _TleBench) -> None:
    """The project's one look finding: its note and each still read back for Alice."""
    [row] = await _tle_findings(db, bench.team.project_id)
    ask: dict[str, Any] = {"project_id": bench.team.project_id, "viewer_id": bench.team.alice_id,
           "finding_id": row.id, "ttl": _TLEC_TTL}  # fmt: skip
    note = await read_look_note(db, bench.store, **ask)
    assert note is not None and note.finding_id == row.id
    stills = row.attrs["evidence"]["still_ids"]
    assert len(stills) == 3  # this fixture's stills are no JPEG: their stored bytes are read
    assert [await bench.store.get(s) for s in stills] == [s.jpeg for s in _tle_request(
        bench, uuid.uuid4()).stills]  # fmt: skip


@pytest.mark.parametrize("error", [ConnectionError("gone"), asyncio.CancelledError()],
                         ids=["error", "cancel"])  # fmt: skip
async def test_a_commit_that_applied_then_raised_keeps_a_readable_finding(
    db: AsyncSession, bench: _TleBench, monkeypatch: pytest.MonkeyPatch, error: BaseException
) -> None:
    _tlec_commit(db, monkeypatch, error, applied=True)
    store = _TleFailingStore(bench.store, 0)

    try:
        await keep_look(db, store, _tle_request(bench, uuid.uuid4()), _tle_raised(),
                        look_id=uuid.uuid4())  # fmt: skip
    except asyncio.CancelledError:
        assert isinstance(error, asyncio.CancelledError)
    monkeypatch.undo()
    await db.rollback()

    assert store.deleted == []
    await _tlec_readable(db, bench)


async def test_a_commit_that_never_applied_leaves_the_held_blobs_logged_and_no_row(
    db: AsyncSession, bench: _TleBench, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    session, look = uuid.uuid4(), uuid.uuid4()
    request = _tle_request(bench, session)
    one = len(request.stills[0].jpeg)
    await _tle_fill(db, bench, session, LOOK_BUCKET_MAX_BYTES - LOOK_NOTE_MAX_BYTES - 2 * one)
    _tlec_commit(db, monkeypatch, ConnectionError("gone"), applied=False)
    store = _TleFailingStore(bench.store, 0)

    with caplog.at_level(logging.INFO, logger=look_evidence.__name__):
        kept = await keep_look(db, store, request, _tle_raised(), look_id=look)
    monkeypatch.undo()

    assert kept is None
    assert await _tle_findings(db, bench.team.project_id) == []
    assert [a.size_bytes for a in await _tle_artifacts(db, bench.team.project_id)] == [
        LOOK_BUCKET_MAX_BYTES - LOOK_NOTE_MAX_BYTES - 2 * one
    ]  # the fill row only
    left = {p.name for p in Path(bench.store.root).iterdir()}
    assert len(left) == 3 and left == set(store.puts) - set(store.deleted)  # 2 stills, the note
    assert len(store.deleted) == 1  # the still the bound left out
    lines = [r.getMessage() for r in caplog.records if "commit unsettled" in r.getMessage()]
    assert lines == [f"look {look} commit unsettled: kept=3"]


class _TlecSlowDelete(_TleFailingStore):
    """A store whose delete waits for `release`; it says when a delete started and ended."""

    def __init__(self, bench: _TleBench) -> None:
        super().__init__(bench.store, 0)
        self.started, self.release, self.done = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def delete(self, key: str) -> None:
        self.started.set()
        await self.release.wait()
        await super().delete(key)
        self.done.set()


async def test_a_cancel_in_the_cleanup_after_the_commit_still_answers_the_finding(
    db: AsyncSession, bench: _TleBench, caplog: pytest.LogCaptureFixture
) -> None:
    session = uuid.uuid4()
    request = _tle_request(bench, session)
    one = len(request.stills[0].jpeg)
    await _tle_fill(db, bench, session, LOOK_BUCKET_MAX_BYTES - LOOK_NOTE_MAX_BYTES - 2 * one)
    store = _TlecSlowDelete(bench)

    with caplog.at_level(logging.INFO, logger=look_evidence.__name__):
        task = asyncio.create_task(
            keep_look(db, store, request, _tle_raised(), look_id=uuid.uuid4())
        )
        await asyncio.wait_for(store.started.wait(), _TLEC_WAIT_S)
        task.cancel()
        finding = await asyncio.wait_for(task, _TLEC_WAIT_S)
        store.release.set()
        await asyncio.wait_for(store.done.wait(), _TLEC_WAIT_S)

    [row] = await _tle_findings(db, bench.team.project_id)
    assert finding == row.id
    assert len(store.deleted) == 1 and store.deleted[0] not in row.attrs["evidence"]["still_ids"]
    assert not (Path(bench.store.root) / store.deleted[0]).exists()
    assert any("cleanup left to finish" in r.getMessage() for r in caplog.records)
