"""The test store (SOLUSDEV-330 P9-09; spec 1.7, docs/api/solus.md §4).

A test is a `sol` entry of the `.solus` section `tests`; its payload is a `StoredBenchTest`. Every
function runs as the member, in the bound scope, under `services/solus_graph.lock_project`, and
flushes; the caller commits. A payload write REASSIGNS `entry.payload` (a new dict), bumps the
entry's graph node `version` once, and is bounded by `TEST_PAYLOAD_MAX_BYTES`. No other column of
an entry is written here after creation. Nothing here writes outside the `tests` section or any
graph entity but a test entry's own node. Every refusal is one fixed sentence and one log line of
ids and a fixed reason.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal

from pydantic import ValidationError
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.core.errors import APIError
from solus_api.graph.read_scope import current_scope
from solus_api.livebench.sim_tests.sim_test_edit import (
    TOO_LARGE,
    UNKNOWN_RULE,
    UNREADABLE,
    check_test_name,
)
from solus_api.livebench.sim_tests.sim_test_types import (
    TEST_PAYLOAD_MAX_BYTES,
    BenchTestSpec,
    JudgedResult,
    RunningMark,
    StoredBenchTest,
    fresh_test,
    is_running,
    payload_bytes,
    unknown_rules,
)
from solus_api.models import SolusEntry, SolusSection
from solus_api.services.solus_config import add_text_entry
from solus_api.services.solus_graph import SolusGraph, lock_project

logger = logging.getLogger("solus.livebench.sim_tests.store")

TEST_NOT_FOUND: Final = "Test not found."
TEST_RUNNING_SAVE: Final = "This test is running; save it again when it ends."
ALREADY_RUNNING: Final = "This test is already running."
TEST_CHANGED: Final = "This test changed; run it again."
#: What `write_result` did: the verdict stored, the mark cleared with no verdict, or nothing.
ResultWrite = Literal["stored", "changed", "replaced"]


@dataclass(frozen=True)
class LoadedTest:
    entry: SolusEntry
    name: str
    test: StoredBenchTest


async def load_test(
    session: AsyncSession, project_id: uuid.UUID, entry_id: uuid.UUID
) -> LoadedTest:
    """A live test of this project in the bound scope, read again from the database; else 404
    `Test not found.`; a payload that does not parse is 422."""
    await lock_project(session, project_id)
    entry = await session.scalar(_sts_query(project_id).where(SolusEntry.id == entry_id))
    if entry is None:
        logger.info(
            "test load refused project_id=%s entry_id=%s reason=not_found", project_id, entry_id
        )
        raise APIError(404, "not_found", TEST_NOT_FOUND)
    return _sts_loaded(entry)


async def find_by_name(
    session: AsyncSession, project_id: uuid.UUID, name: str
) -> LoadedTest | None:
    """The live test in scope whose name is exactly `name`; when a rename left several, the
    OLDEST (created_at, then id), the one a save by that name replaces."""
    entry = await _sts_named(session, project_id, name)
    return None if entry is None else _sts_loaded(entry)


@dataclass(frozen=True)
class SaveTarget:
    """The entry a save of a name replaces; `test` is None when its payload does not parse."""

    entry: SolusEntry
    test: StoredBenchTest | None


async def save_target(session: AsyncSession, project_id: uuid.UUID, name: str) -> SaveTarget | None:
    """Under the lock and in the bound scope, the entry `save_test` of exactly `name` replaces
    (as `find_by_name` picks it), ALSO when its payload does not parse; None when it adds one."""
    entry = await _sts_named(session, project_id, name)
    return None if entry is None else SaveTarget(entry, _sts_parsed(entry))


async def save_test(
    session: AsyncSession,
    project_id: uuid.UUID,
    *,
    name: str,
    spec: BenchTestSpec,
    created_by: uuid.UUID | None,
    now: datetime,
) -> tuple[SolusEntry, bool]:
    """Replace the test `find_by_name` finds in place (its text kept, payload `fresh_test(spec)`),
    refused 409 while it `is_running`; else a new `sol` entry. Answers (entry, replaced). A test
    of that name whose payload does not parse is replaced too: saving again is its remedy."""
    cleaned = name.strip()
    check_test_name(cleaned)
    if unknown_rules(spec):
        raise _sts_refused(project_id, None, 422, "validation_error", UNKNOWN_RULE, "unknown_rule")
    fresh = fresh_test(spec)
    target = await save_target(session, project_id, cleaned)
    if target is None:
        _sts_bounded(project_id, None, fresh)
        entry = await add_text_entry(
            session,
            project_id,
            SolusSection.TESTS,
            cleaned,
            author="sol",
            created_by=created_by,
            payload=fresh.model_dump(mode="json"),
        )
        return entry, False
    existing = target.entry
    if target.test is not None and is_running(target.test, now):
        raise _sts_refused(project_id, existing.id, 409, "conflict", TEST_RUNNING_SAVE, "running")
    await _sts_write(session, existing, fresh)
    return existing, True


async def mark_running(
    session: AsyncSession,
    project_id: uuid.UUID,
    entry_id: uuid.UUID,
    mark: RunningMark,
    now: datetime,
) -> LoadedTest:
    """Under the lock, the entry read AGAIN: 409 while it `is_running`, 409 when its fingerprint
    is not the mark's; else the mark is written (an expired one is taken over)."""
    loaded = await load_test(session, project_id, entry_id)
    if is_running(loaded.test, now):
        raise _sts_refused(project_id, entry_id, 409, "conflict", ALREADY_RUNNING, "running")
    if loaded.test.fingerprint != mark.fingerprint:
        raise _sts_refused(project_id, entry_id, 409, "conflict", TEST_CHANGED, "changed")
    marked = loaded.test.model_copy(update={"running": mark})
    await _sts_write(session, loaded.entry, marked)
    return LoadedTest(loaded.entry, loaded.name, marked)


async def write_result(
    session: AsyncSession,
    project_id: uuid.UUID,
    entry_id: uuid.UUID,
    judged: StoredBenchTest,
    result: JudgedResult,
) -> ResultWrite:
    """On the test as it is stored NOW (read again under the lock, so an edit made since `judged`
    was read is kept), for the running mark `judged` holds (the one judged): `replaced` writes
    nothing when the stored mark is another one (a newer start's, or none); `changed` clears the
    mark but stamps no verdict when the fingerprint is not the one judged; else `stored`. The
    ids are plain values: no ORM instance a rollback may have expired is read."""
    current = await load_test(session, project_id, entry_id)
    if current.test.running != judged.running:
        logger.info(
            "test result not written project_id=%s entry_id=%s reason=mark_replaced",
            project_id,
            entry_id,
        )
        return "replaced"
    changed = current.test.fingerprint != result.fingerprint
    kept = current.test.last_result if changed else result
    judged = current.test.model_copy(update={"last_result": kept, "running": None})
    await _sts_write(session, current.entry, judged)
    return "changed" if changed else "stored"


async def tests_running_on(
    session: AsyncSession,
    project_id: uuid.UUID,
    session_id: uuid.UUID,
    now: datetime,
    *,
    excluding: uuid.UUID | None = None,
) -> int:
    """Under the project's lock (a row lock: taking it again in the same transaction is a no-op),
    how many of the project's tests but `excluding` have a running mark unexpired at `now` naming
    `session_id`. A payload that does not parse is not running."""
    await lock_project(session, project_id)
    query = _sts_query(project_id)
    if excluding is not None:
        query = query.where(SolusEntry.id != excluding)
    entries = (await session.scalars(query)).all()
    tests = (test for entry in entries if (test := _sts_parsed(entry)) is not None)
    return sum(
        1
        for test in tests
        if is_running(test, now) and test.running is not None
        if test.running.session_id == session_id
    )


def _sts_query(project_id: uuid.UUID) -> Select[tuple[SolusEntry]]:
    return (
        select(SolusEntry)
        .where(
            SolusEntry.project_id == project_id,
            SolusEntry.section == SolusSection.TESTS,
            SolusEntry.deleted_at.is_(None),
            current_scope(project_id).entry_predicate(),
        )
        .execution_options(populate_existing=True)
    )


async def _sts_named(session: AsyncSession, project_id: uuid.UUID, name: str) -> SolusEntry | None:
    await lock_project(session, project_id)
    query = _sts_query(project_id).where(SolusEntry.text == name)
    oldest: SolusEntry | None = await session.scalar(
        query.order_by(SolusEntry.created_at, SolusEntry.id).limit(1)
    )
    return oldest


def _sts_parsed(entry: SolusEntry) -> StoredBenchTest | None:
    try:
        return StoredBenchTest.model_validate(entry.payload or {})
    except ValidationError:
        return None


def _sts_loaded(entry: SolusEntry) -> LoadedTest:
    test = _sts_parsed(entry)
    if test is None:
        raise _sts_refused(
            entry.project_id, entry.id, 422, "validation_error", UNREADABLE, "unreadable"
        )
    return LoadedTest(entry, entry.text or "", test)


def _sts_bounded(project_id: uuid.UUID, entry_id: uuid.UUID | None, test: StoredBenchTest) -> None:
    if payload_bytes(test) > TEST_PAYLOAD_MAX_BYTES:
        raise _sts_refused(project_id, entry_id, 422, "validation_error", TOO_LARGE, "too_large")


async def _sts_write(session: AsyncSession, entry: SolusEntry, test: StoredBenchTest) -> None:
    """The one payload write: bounded, a new dict, the entry's node version bumped once."""
    _sts_bounded(entry.project_id, entry.id, test)
    graph = await SolusGraph.ensure(session, entry.project_id)
    entry.payload = test.model_dump(mode="json")
    graph.attach_entry(entry).version += 1
    await graph.flush()


def _sts_refused(
    project_id: uuid.UUID,
    entry_id: uuid.UUID | None,
    status: int,
    code: str,
    sentence: str,
    reason: str,
) -> APIError:
    logger.info(
        "test store refused project_id=%s entry_id=%s reason=%s", project_id, entry_id, reason
    )
    return APIError(status, code, sentence)
