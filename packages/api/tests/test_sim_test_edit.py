"""SOLUSDEV-330 P9-04: the `.solus` edit hooks of a test (`livebench/sim_tests/sim_test_edit.py`,
docs/api/solus.md §3.2 and §4). A test's name is one printable line; an edit of its spec is
checked in five steps (stored payload, rule ids, new parts in the editor's scope, one robot, the
size), each refusal one fixed sentence that names nothing, and nothing written."""

from __future__ import annotations

import json
import uuid
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest
from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.edges import write_edge
from solus_api.graph.read_scope import GraphReadScope, bind_scope, visibility_attrs
from solus_api.livebench.sim_tests import sim_test_edit
from solus_api.livebench.sim_tests.sim_test_edit import check_test_name, edited_test_payload
from solus_api.livebench.sim_tests.sim_test_types import (
    BenchTestSpec,
    JudgedResult,
    StoredBenchTest,
    fresh_test,
    merged_test,
    payload_bytes,
)
from solus_api.models import Domain, GraphEdge, GraphEntity, SolusEntry, SolusSection
from solus_api.services.solus_config import add_text_entry
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_solus_layer import _project

RULE = "current_over_rating"
NAME_REFUSAL = "A test's name is one line of at most 120 characters."
UNREADABLE = "This test cannot be read; ask SOL to save it again."
UNKNOWN_RULE = "A pass rule names a rule the bench does not have."
UNKNOWN_PART = "Unknown part in this project."
TWO_ROBOTS = "A test's parts belong to one robot."
TOO_LARGE = "This test is too large."
HIDDEN_NAMES = ("B's secret gripper", "B's secret wrist")
_T0 = datetime(2026, 11, 22, 12, 0, tzinfo=UTC)


@dataclass(frozen=True)
class _TsteWorld:
    project: uuid.UUID
    member_a: uuid.UUID
    member_b: uuid.UUID
    arm: tuple[uuid.UUID, uuid.UUID]  # two parts of one robot, in the graph
    rover: uuid.UUID  # a part of a second robot
    hidden: tuple[uuid.UUID, uuid.UUID]  # two parts of B's robot, kept out of the graph
    foreign: uuid.UUID  # a part of another project


def _tste_node(project: uuid.UUID, kind: str, name: str, attrs: dict[str, Any]) -> GraphEntity:
    return GraphEntity(
        project_id=project,
        kind=kind,
        domain=Domain.PROJECT,
        origin="manual",
        name=name,
        attrs=attrs,
    )


async def _tste_robot(
    db: AsyncSession, project: uuid.UUID, names: tuple[str, ...], attrs: dict[str, Any]
) -> list[uuid.UUID]:
    robot = _tste_node(project, kinds.PHYSICAL_ROBOT, f"{names[0]} robot", attrs)
    parts = [_tste_node(project, kinds.PART, name, attrs) for name in names]
    db.add_all([robot, *parts])
    await db.flush()
    for part in parts:
        await write_edge(
            db,
            project_id=project,
            src_id=robot.id,
            dst_id=part.id,
            relation_type="contains",
            origin="manual",
            confidence=1.0,
            evidence=[],
            created_by=None,
        )
    return [part.id for part in parts]


async def _tste_world(maker: async_sessionmaker[AsyncSession]) -> _TsteWorld:
    project, other = await _project(maker), await _project(maker)
    member_a, member_b = uuid.uuid4(), uuid.uuid4()
    hidden_attrs = visibility_attrs(in_graph=False, onboarded_by=member_b)
    async with maker() as db:
        arm = await _tste_robot(db, project, ("shoulder", "elbow"), {})
        (rover,) = await _tste_robot(db, project, ("wheel",), {})
        hidden = await _tste_robot(db, project, HIDDEN_NAMES, hidden_attrs)
        (foreign,) = await _tste_robot(db, other, ("their joint",), {})
        await db.commit()
    return _TsteWorld(
        project, member_a, member_b, (arm[0], arm[1]), rover, (hidden[0], hidden[1]), foreign
    )


def _tste_spec(
    parts: list[uuid.UUID],
    *,
    rule: str = RULE,
    target: float = 0.5,
    severity: str = "warning",
    notes: str | None = None,
) -> BenchTestSpec:
    """A joint trajectory driving `parts[0]`; one clause over every part of the test."""
    return BenchTestSpec.model_validate(
        {
            "part_ids": [str(part) for part in parts],
            "routine": {
                "kind": "joint_trajectory",
                "duration_s": 2.0,
                "waypoints": [{"t_s": 1.0, "targets": [{"part_id": str(parts[0]), "rad": target}]}],
                "sweep": None,
            },
            "pass_rule": [{"rule_ids": [rule], "part_ids": [], "severity_at_least": severity}],
            "notes": notes,
        }
    )


def _tste_passed(stored: StoredBenchTest) -> StoredBenchTest:
    result = JudgedResult(
        verdict="passed",
        where="sim",
        at=_T0,
        fingerprint=stored.fingerprint,
        session_id=None,
        run_id=None,
        sim_run_id=None,
        failing=[],
        failing_count=0,
        reason=None,
    )
    return stored.model_copy(update={"last_result": result})


async def _tste_entry(
    maker: async_sessionmaker[AsyncSession], project: uuid.UUID, stored: dict[str, Any]
) -> uuid.UUID:
    async with maker() as db:
        entry = await add_text_entry(
            db,
            project,
            SolusSection.TESTS,
            "Sweep the shoulder",
            author="sol",
            created_by=None,
            payload=stored,
        )
        await db.commit()
        return entry.id


@pytest.fixture
def maker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


def _tste_as(world: _TsteWorld, viewer: uuid.UUID) -> AbstractContextManager[None]:
    return bind_scope(GraphReadScope(world.project, viewer_id=viewer))


async def _tste_edit(
    maker: async_sessionmaker[AsyncSession],
    world: _TsteWorld,
    entry_id: uuid.UUID,
    edited: BenchTestSpec,
    *,
    viewer: uuid.UUID | None = None,
) -> dict[str, Any]:
    async with maker() as db:
        entry = await db.get(SolusEntry, entry_id)
        assert entry is not None
        with _tste_as(world, viewer or world.member_a):
            return await edited_test_payload(db, entry, edited)


async def _tste_refused(
    maker: async_sessionmaker[AsyncSession],
    world: _TsteWorld,
    entry_id: uuid.UUID,
    edited: BenchTestSpec,
    sentence: str,
) -> None:
    async with maker() as db:
        before = await db.get(SolusEntry, entry_id)
        assert before is not None
        stored = dict(before.payload or {})
    with pytest.raises(APIError) as caught:
        await _tste_edit(maker, world, entry_id, edited)
    assert (caught.value.status_code, caught.value.code) == (422, "validation_error")
    assert caught.value.message == sentence
    async with maker() as db:
        after = await db.get(SolusEntry, entry_id)
        assert after is not None and after.payload == stored  # nothing written


# ------------------------------------------------------------------------- the name rule


def test_a_name_is_one_printable_line_of_at_most_120_characters() -> None:
    check_test_name("x" * 120)
    check_test_name("Sweep the shoulder · 0.5 rad")
    for bad in ("x" * 121, "two\nlines", "nul\x00here", "", "tab\there"):
        with pytest.raises(APIError) as caught:
            check_test_name(bad)
        assert (caught.value.status_code, caught.value.code) == (422, "validation_error")
        assert caught.value.message == NAME_REFUSAL


# ----------------------------------------------------------------------------- refusals


async def test_an_unparsable_stored_payload_is_refused(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    world = await _tste_world(maker)
    entry_id = await _tste_entry(maker, world.project, {"spec": "not a test"})
    await _tste_refused(maker, world, entry_id, _tste_spec([world.arm[0]]), UNREADABLE)


async def test_an_unknown_rule_id_is_refused(maker: async_sessionmaker[AsyncSession]) -> None:
    world = await _tste_world(maker)
    stored = fresh_test(_tste_spec([world.arm[0]])).model_dump(mode="json")
    entry_id = await _tste_entry(maker, world.project, stored)
    edited = _tste_spec([world.arm[0]], rule="made_up_rule")
    await _tste_refused(maker, world, entry_id, edited, UNKNOWN_RULE)


async def test_a_new_part_of_another_project_is_refused(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    world = await _tste_world(maker)
    stored = fresh_test(_tste_spec([world.arm[0]])).model_dump(mode="json")
    entry_id = await _tste_entry(maker, world.project, stored)
    edited = _tste_spec([world.arm[0], world.foreign])
    await _tste_refused(maker, world, entry_id, edited, UNKNOWN_PART)


async def test_a_new_part_hidden_from_the_editor_is_refused(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """Member B keeps a robot out of the graph; member A cannot add its part to a test."""
    world = await _tste_world(maker)
    stored = fresh_test(_tste_spec([world.arm[0]])).model_dump(mode="json")
    entry_id = await _tste_entry(maker, world.project, stored)
    edited = _tste_spec([world.arm[0], world.hidden[0]])
    await _tste_refused(maker, world, entry_id, edited, UNKNOWN_PART)


async def test_a_new_entity_that_is_not_a_part_is_refused(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    world = await _tste_world(maker)
    async with maker() as db:
        note = _tste_node(world.project, "code_file", "main.cpp", {})
        db.add(note)
        await db.commit()
    stored = fresh_test(_tste_spec([world.arm[0]])).model_dump(mode="json")
    entry_id = await _tste_entry(maker, world.project, stored)
    await _tste_refused(maker, world, entry_id, _tste_spec([world.arm[0], note.id]), UNKNOWN_PART)


async def test_a_part_of_a_second_robot_is_refused(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    world = await _tste_world(maker)
    stored = fresh_test(_tste_spec([world.arm[0]])).model_dump(mode="json")
    entry_id = await _tste_entry(maker, world.project, stored)
    edited = _tste_spec([world.arm[0], world.rover])
    await _tste_refused(maker, world, entry_id, edited, TWO_ROBOTS)


async def test_a_test_one_past_the_size_bound_is_refused(
    maker: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """No valid spec reaches 48 KiB (P9-03 measured the largest at 33,663 bytes), so the bound is
    lowered to one byte under this merged test: the edit is then one past it."""
    world = await _tste_world(maker)
    previous = fresh_test(_tste_spec([world.arm[0]]))
    entry_id = await _tste_entry(maker, world.project, previous.model_dump(mode="json"))
    edited = _tste_spec([world.arm[0]], notes="n" * 1000)
    monkeypatch.setattr(
        sim_test_edit, "TEST_PAYLOAD_MAX_BYTES", payload_bytes(merged_test(previous, edited)) - 1
    )
    await _tste_refused(maker, world, entry_id, edited, TOO_LARGE)


# ------------------------------------------------------------------------------ accepted


async def test_a_hidden_part_the_test_already_names_is_kept(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """Member A edits a clause of B's test about B's hidden robot: accepted, both part ids kept,
    and A's answer names no part."""
    world = await _tste_world(maker)
    hidden = list(world.hidden)
    stored = fresh_test(_tste_spec(hidden)).model_dump(mode="json")
    entry_id = await _tste_entry(maker, world.project, stored)
    answer = await _tste_edit(maker, world, entry_id, _tste_spec(hidden, severity="critical"))
    parsed = StoredBenchTest.model_validate(answer)
    assert parsed.spec.part_ids == hidden
    assert parsed.spec.pass_rule[0].severity_at_least == "critical"
    text = json.dumps(answer)
    assert not any(name in text for name in HIDDEN_NAMES)


async def test_a_deleted_part_the_test_names_blocks_no_edit(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """P9 review finding 12: a stored part id with no live entity is not a robot of its own, so
    a notes-only edit (and a clause edit) of the test is not refused as `two robots`."""
    world = await _tste_world(maker)
    parts = list(world.arm)
    stored = fresh_test(_tste_spec(parts)).model_dump(mode="json")
    entry_id = await _tste_entry(maker, world.project, stored)
    async with maker() as db:  # deleted with its edges, as a graph delete leaves it
        gone = datetime.now(UTC)
        elbow = await db.get(GraphEntity, world.arm[1])
        assert elbow is not None
        elbow.deleted_at = gone
        touching = (GraphEdge.src_id == elbow.id) | (GraphEdge.dst_id == elbow.id)
        await db.execute(update(GraphEdge).where(touching).values(deleted_at=gone))
        await db.commit()

    notes = await _tste_edit(maker, world, entry_id, _tste_spec(parts, notes="elbow removed"))
    assert StoredBenchTest.model_validate(notes).spec.notes == "elbow removed"
    clause = await _tste_edit(maker, world, entry_id, _tste_spec(parts, severity="critical"))
    assert StoredBenchTest.model_validate(clause).spec.part_ids == parts


async def test_a_new_part_of_the_same_robot_the_editor_sees_is_accepted(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    world = await _tste_world(maker)
    stored = fresh_test(_tste_spec([world.arm[0]])).model_dump(mode="json")
    entry_id = await _tste_entry(maker, world.project, stored)
    answer = await _tste_edit(maker, world, entry_id, _tste_spec(list(world.arm)))
    assert StoredBenchTest.model_validate(answer).spec.part_ids == list(world.arm)


async def test_a_notes_edit_keeps_the_last_result_and_a_routine_edit_clears_it(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    world = await _tste_world(maker)
    stored = _tste_passed(fresh_test(_tste_spec([world.arm[0]])))
    entry_id = await _tste_entry(maker, world.project, stored.model_dump(mode="json"))

    notes = await _tste_edit(maker, world, entry_id, _tste_spec([world.arm[0]], notes="slow run"))
    kept = StoredBenchTest.model_validate(notes)
    assert kept.last_result == stored.last_result
    assert kept.fingerprint == stored.fingerprint
    assert kept.spec.notes == "slow run"

    routine = await _tste_edit(maker, world, entry_id, _tste_spec([world.arm[0]], target=0.75))
    cleared = StoredBenchTest.model_validate(routine)
    assert cleared.last_result is None
    assert cleared.fingerprint != stored.fingerprint
    assert routine == merged_test(stored, _tste_spec([world.arm[0]], target=0.75)).model_dump(
        mode="json"
    )
