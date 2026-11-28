"""SOLUSDEV-330 review round 1, finding 14: `keep_look` holds the project's lock only for what
must be under it (P7 spec 1.9; the recorder and checkpoints take KEY SHARE on that row).

The stills' bytes are stored BEFORE the lock; under it come the dismissal check, the bucket's
bound, the stills' rows, the raise and ONE put (the note, `finding_id` filled), then one commit.
A still the bound leaves out has its bytes deleted and no row; a failure or a cancel at any put
deletes every byte stored and leaves no row.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path

import pytest
from solus_api.livebench.looks import look_evidence
from solus_api.livebench.looks.look_evidence import keep_look
from solus_api.livebench.looks.look_types import LOOK_BUCKET_MAX_BYTES, LOOK_NOTE_MAX_BYTES
from solus_api.models import GraphEntity, Project
from solus_api.services import solus_graph
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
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


class _TlelProbe(_TleFailingStore):
    """The bench's store; at each put it asks another connection for the project row's lock
    (NOWAIT) and records whether the row was held."""

    def __init__(self, bench: _TleBench, engine: AsyncEngine, fail_at: int = 0) -> None:
        super().__init__(bench.store, fail_at)
        self.project, self.maker = bench.team.project_id, async_sessionmaker(engine)
        self.locked: list[bool] = []

    async def _held(self) -> bool:
        async with self.maker() as other:
            try:
                query = select(Project.id).where(Project.id == self.project)
                await other.execute(query.with_for_update(nowait=True))
            except DBAPIError:
                return True
            finally:
                await other.rollback()
        return False

    async def put(self, key: str, data: bytes) -> None:
        self.locked.append(await asyncio.wait_for(self._held(), timeout=10))
        await super().put(key, data)


async def test_only_the_note_is_written_under_the_project_lock(
    db: AsyncSession, bench: _TleBench, engine: AsyncEngine
) -> None:
    store = _TlelProbe(bench, engine)

    finding = await keep_look(
        db, store, _tle_request(bench, uuid.uuid4()), _tle_raised(), look_id=uuid.uuid4()
    )

    assert finding is not None
    assert store.locked == [False, False, False, True]  # three stills, then the note once
    [row] = await _tle_findings(db, bench.team.project_id)
    evidence = row.attrs["evidence"]
    assert store.puts[-1] == evidence["note_id"] and store.puts[:3] == evidence["still_ids"]
    note = json.loads(await bench.store.get(evidence["note_id"]))
    assert note["finding_id"] == str(finding)
    rows = {str(a.id): a for a in await _tle_artifacts(db, bench.team.project_id)}
    assert set(rows) == {*evidence["still_ids"], evidence["note_id"]}
    size = len(await bench.store.get(evidence["note_id"]))
    assert rows[evidence["note_id"]].size_bytes == size


async def test_a_bumped_look_stores_no_bytes(
    db: AsyncSession, bench: _TleBench, engine: AsyncEngine
) -> None:
    session = uuid.uuid4()
    await keep_look(db, bench.store, _tle_request(bench, session), _tle_raised(),
                    look_id=uuid.uuid4())  # fmt: skip
    store = _TlelProbe(bench, engine)

    again = await keep_look(
        db, store, _tle_request(bench, session), _tle_raised(), look_id=uuid.uuid4()
    )

    assert again is not None and store.puts == [] and store.deleted == []


async def test_a_dismissal_made_between_the_first_read_and_the_lock_is_seen(
    db: AsyncSession, bench: _TleBench, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row is read again under the lock, fresh: a dismissal committed meanwhile sticks."""
    session = uuid.uuid4()
    first = await keep_look(db, bench.store, _tle_request(bench, session), _tle_raised(),
                            look_id=uuid.uuid4())  # fmt: skip
    assert first is not None
    real = solus_graph.lock_project

    async def dismissing(locked: AsyncSession, project: uuid.UUID) -> None:
        async with async_sessionmaker(engine)() as other:
            row = await other.get(GraphEntity, first)
            assert row is not None
            row.attrs = {**row.attrs, "status": "dismissed"}
            await other.commit()
        await real(locked, project)

    monkeypatch.setattr(look_evidence, "lock_project", dismissing)
    again = await keep_look(
        db, bench.store, _tle_request(bench, session), _tle_raised(), look_id=uuid.uuid4()
    )

    assert again is None
    [row] = await _tle_findings(db, bench.team.project_id)
    assert (row.attrs["status"], row.attrs["count"]) == ("dismissed", 1)


async def test_stills_the_bound_leaves_out_are_deleted_and_have_no_row(
    db: AsyncSession, bench: _TleBench
) -> None:
    session = uuid.uuid4()
    request = _tle_request(bench, session)
    one = len(request.stills[0].jpeg)
    await _tle_fill(
        db, bench, session, LOOK_BUCKET_MAX_BYTES - LOOK_NOTE_MAX_BYTES - one - one // 2
    )
    store = _TleFailingStore(bench.store, 0)

    await keep_look(db, store, request, _tle_raised(), look_id=uuid.uuid4())

    [row] = await _tle_findings(db, bench.team.project_id)
    evidence = row.attrs["evidence"]
    assert len(evidence["still_ids"]) == 1
    kept = {*evidence["still_ids"], evidence["note_id"]}
    assert sorted(store.deleted) == sorted(set(store.puts) - kept) and len(store.deleted) == 2
    assert {p.name for p in Path(bench.store.root).iterdir()} == kept


@pytest.mark.parametrize("fail_at", [1, 3, 4])
async def test_a_cancel_at_any_put_deletes_every_byte_and_leaves_no_row(
    db: AsyncSession, bench: _TleBench, fail_at: int
) -> None:
    class _Cancelling(_TleFailingStore):
        async def put(self, key: str, data: bytes) -> None:
            if len(self.puts) + 1 == self.fail_at:
                raise asyncio.CancelledError
            await super().put(key, data)

    store = _Cancelling(bench.store, fail_at)

    with pytest.raises(asyncio.CancelledError):
        await keep_look(
            db, store, _tle_request(bench, uuid.uuid4()), _tle_raised(), look_id=uuid.uuid4()
        )
    await db.rollback()  # the session's owner ends it

    assert sorted(set(store.deleted)) == sorted(set(store.puts))
    assert list(Path(bench.store.root).iterdir()) == []
    assert await _tle_findings(db, bench.team.project_id) == []
    assert await _tle_artifacts(db, bench.team.project_id) == []
