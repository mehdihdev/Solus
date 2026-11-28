"""The `.solus` edit hooks of a test (SOLUSDEV-330 P9-04; docs/api/solus.md §3.2 and §4).

Any member renames, edits and deletes a test with no card (decision 40, 9.1); these hooks are the
whole of what main's `.solus` service adds for the `tests` section. `check_test_name` is the name
rule of `update_text`; `edited_test_payload` is what `set_payload` stores for a validated
`BenchTestSpec`, in five steps. Every refusal is `422 validation_error` with one fixed sentence that
names nothing (no id, no part name, no byte of the input), and one log line of ids and a fixed
reason. Nothing here writes: the caller assigns the answer.

Who sees what (decision 17): a part the stored spec already names is kept even when the editor
cannot see it (the precedent of `solus_config._sync_goal`'s listed runs); a NEW part must be a
live part of this project in the editor's bound scope. The one-robot check reads the system view:
it answers only "one robot or not" about ids the test already holds or the editor may see, and a
teammate's edit of a test about a hidden robot must not fail because the robot is hidden from them.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Final

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.core.errors import APIError
from solus_api.graph.read_scope import current_scope, system_view
from solus_api.hardware.store import PART_KINDS
from solus_api.livebench.sim_runs import robot_of_part
from solus_api.livebench.sim_tests.sim_test_types import (
    TEST_NAME_MAX_CHARS,
    TEST_PAYLOAD_MAX_BYTES,
    StoredBenchTest,
    merged_test,
    payload_bytes,
    unknown_rules,
)
from solus_api.livebench.sim_tests.sim_test_types import BenchTestSpec as BenchTestSpec
from solus_api.models import GraphEntity, SolusEntry

logger = logging.getLogger("solus.livebench.sim_tests.edit")

#: POST `/solus/tests/entries`, any body kind (solus.md §2): a typed text has no routine and no
#: rule, so it cannot be a test.
TESTS_ARE_CARDED: Final = (
    "Tests are saved by SOL with bench.save_test. Edit or delete one here once it exists."
)
NAME_RULE: Final = "A test's name is one line of at most 120 characters."
UNREADABLE: Final = "This test cannot be read; ask SOL to save it again."
UNKNOWN_RULE: Final = "A pass rule names a rule the bench does not have."
UNKNOWN_PART: Final = "Unknown part in this project."
TWO_ROBOTS: Final = "A test's parts belong to one robot."
TOO_LARGE: Final = "This test is too large."


def check_test_name(text: str) -> None:
    """The name rule of the `tests` section: one printable line of 1 to `TEST_NAME_MAX_CHARS`
    characters (the caller strips it, as `clean_text` does), else 422."""
    if not 1 <= len(text) <= TEST_NAME_MAX_CHARS or not text.isprintable():
        logger.info("test name refused reason=not_one_line")
        raise APIError(422, "validation_error", NAME_RULE)


async def edited_test_payload(
    session: AsyncSession, entry: SolusEntry, edited: BenchTestSpec
) -> dict[str, Any]:
    """The payload a member's edit of `entry` stores, or 422 (solus.md §3.2, in order): the stored
    test is readable, every rule id is a signal rule, every new part is a live part the editor
    may see, the parts share one robot, and the merged test fits `TEST_PAYLOAD_MAX_BYTES`. The
    merged test keeps the last result only when the fingerprint is equal, and the running mark as
    it is (`sim_test_types.merged_test`)."""
    previous = _ste_stored(entry)
    if unknown_rules(edited):
        raise _ste_refusal(entry, "unknown_rule", UNKNOWN_RULE)
    await _ste_check_new_parts(session, entry, previous, edited)
    await _ste_check_one_robot(session, entry, edited)
    merged = merged_test(previous, edited)
    if payload_bytes(merged) > TEST_PAYLOAD_MAX_BYTES:
        raise _ste_refusal(entry, "too_large", TOO_LARGE)
    return merged.model_dump(mode="json")


def _ste_refusal(entry: SolusEntry, reason: str, sentence: str) -> APIError:
    logger.info(
        "test edit refused entry_id=%s project_id=%s reason=%s",
        entry.id,
        entry.project_id,
        reason,
    )
    return APIError(422, "validation_error", sentence)


def _ste_stored(entry: SolusEntry) -> StoredBenchTest:
    try:
        return StoredBenchTest.model_validate(entry.payload or {})
    except ValidationError:
        raise _ste_refusal(entry, "unreadable", UNREADABLE) from None


async def _ste_check_new_parts(
    session: AsyncSession, entry: SolusEntry, previous: StoredBenchTest, edited: BenchTestSpec
) -> None:
    """Every part id the stored spec does not name is a live part of THIS project in the editor's
    bound scope. Waypoint, sweep and clause parts are all in `part_ids` (the model checks it)."""
    new = set(edited.part_ids) - set(previous.spec.part_ids)
    if not new:
        return
    found = await session.scalars(
        select(GraphEntity.id).where(
            current_scope(entry.project_id).entity_predicate(),
            GraphEntity.id.in_(new),
            GraphEntity.kind.in_(PART_KINDS),
            GraphEntity.deleted_at.is_(None),
        )
    )
    if set(found) != new:
        raise _ste_refusal(entry, "unknown_part", UNKNOWN_PART)


async def _ste_check_one_robot(
    session: AsyncSession, entry: SolusEntry, edited: BenchTestSpec
) -> None:
    """The parts share one robot (`sim_runs.robot_of_part`; a part with none is its own), read in
    the system view (module docstring). A part id with no live entity (deleted since it was
    saved) is skipped: it holds no robot, and a new part must be live (`_ste_check_new_parts`)."""
    with system_view():
        live = set(
            await session.scalars(
                select(GraphEntity.id).where(
                    GraphEntity.project_id == entry.project_id,
                    GraphEntity.id.in_(edited.part_ids),
                    GraphEntity.deleted_at.is_(None),
                )
            )
        )
        project_id, parts = entry.project_id, [p for p in edited.part_ids if p in live]
        robots = {await _ste_robot_of(session, project_id, part_id) for part_id in parts}
    if len(robots) > 1:
        raise _ste_refusal(entry, "two_robots", TWO_ROBOTS)


async def _ste_robot_of(
    session: AsyncSession, project_id: uuid.UUID, part_id: uuid.UUID
) -> uuid.UUID:
    return await robot_of_part(session, project_id, part_id) or part_id
