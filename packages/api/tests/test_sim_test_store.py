"""SOLUSDEV-330 P9-09: the test store (`livebench/sim_tests/sim_test_store.py`, spec 1.7).

A test is a `sol` entry of the `.solus` section `tests`. Saving by name replaces the oldest test of
that name in place; a running mark is written under the project lock after the entry is read
again; every payload write is a new dict, bumps the entry's node version once, and is bounded."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.livebench.sim_tests import sim_test_store
from solus_api.livebench.sim_tests.sim_test_store import (
    LoadedTest,
    find_by_name,
    load_test,
    mark_running,
    save_test,
    write_result,
)
from solus_api.livebench.sim_tests.sim_test_types import (
    RUN_GRACE_SECONDS,
    BenchTestSpec,
    JudgedResult,
    RunningMark,
    StoredBenchTest,
    fresh_test,
    merged_test,
)
from solus_api.models import GraphEntity, SolusEntry, SolusEntryKind, SolusSection, User, utcnow
from solus_api.services.solus_config import MAX_ENTRIES_PER_SECTION, add_text_entry, update_text
from solus_api.services.solus_graph import lock_project
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_solus_layer import _project

NAME = "Sweep the shoulder"
RULE = "current_over_rating"
NOT_FOUND = "Test not found."
UNREADABLE = "This test cannot be read; ask SOL to save it again."
IS_RUNNING = "This test is running; save it again when it ends."
ALREADY_RUNNING = "This test is already running."
CHANGED = "This test changed; run it again."
TOO_LARGE = "This test is too large."
UNKNOWN_RULE = "A pass rule names a rule the bench does not have."
NAME_RULE = "A test's name is one line of at most 120 characters."
_T0 = datetime(2026, 11, 22, 12, 0, tzinfo=UTC)

Maker = async_sessionmaker[AsyncSession]


@dataclass(frozen=True)
class _Tsts2World:
    project: uuid.UUID
    other: uuid.UUID
    member: uuid.UUID
    part: uuid.UUID


@pytest.fixture
def maker(engine: AsyncEngine) -> Maker:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
async def world(maker: Maker) -> _Tsts2World:
    project, other = await _project(maker), await _project(maker)
    async with maker() as db:
        user = User(supabase_user_id=f"sub-{uuid.uuid4().hex[:8]}", email="store@example.com")
        db.add(user)
        await db.commit()
        return _Tsts2World(project, other, user.id, uuid.uuid4())


def _tsts2_spec(part: uuid.UUID, *, target: float = 0.5, rule: str = RULE) -> BenchTestSpec:
    return BenchTestSpec.model_validate(
        {
            "part_ids": [str(part)],
            "routine": {
                "kind": "joint_trajectory",
                "duration_s": 2.0,
                "waypoints": [{"t_s": 1.0, "targets": [{"part_id": str(part), "rad": target}]}],
                "sweep": None,
            },
            "pass_rule": [{"rule_ids": [rule], "part_ids": [], "severity_at_least": "warning"}],
            "notes": None,
        }
    )


def _tsts2_mark(world: _Tsts2World, fingerprint: str, *, started_at: datetime = _T0) -> RunningMark:
    return RunningMark(
        session_id=uuid.uuid4(),
        run_id=None,
        started_by=world.member,
        started_at=started_at,
        expires_at=started_at + timedelta(seconds=2.0 + RUN_GRACE_SECONDS),
        fingerprint=fingerprint,
        routed_digest="0" * 64,
        provider="sim",
        opened_session=True,
        opened_recording=False,
    )


def _tsts2_passed(fingerprint: str) -> JudgedResult:
    return JudgedResult(
        verdict="passed",
        where="sim",
        at=_T0,
        fingerprint=fingerprint,
        session_id=None,
        run_id=None,
        sim_run_id=None,
        failing=[],
        failing_count=0,
        reason=None,
    )


async def _tsts2_save(
    maker: Maker,
    world: _Tsts2World,
    spec: BenchTestSpec,
    *,
    name: str = NAME,
    now: datetime = _T0,
) -> tuple[SolusEntry, bool]:
    async with maker() as db:
        saved = await save_test(
            db, world.project, name=name, spec=spec, created_by=world.member, now=now
        )
        await db.commit()
        return saved


async def _tsts2_mark_running(
    maker: Maker, world: _Tsts2World, entry_id: uuid.UUID, mark: RunningMark, now: datetime = _T0
) -> LoadedTest:
    async with maker() as db:
        loaded = await mark_running(db, world.project, entry_id, mark, now)
        await db.commit()
        return loaded


async def _tsts2_payload(maker: Maker, entry_id: uuid.UUID) -> dict[str, Any] | None:
    async with maker() as db:
        entry = await db.get(SolusEntry, entry_id)
        assert entry is not None
        return entry.payload


async def _tsts2_version(maker: Maker, entry_id: uuid.UUID) -> int:
    async with maker() as db:
        entry = await db.get(SolusEntry, entry_id)
        assert entry is not None and entry.entity_id is not None
        node = await db.get(GraphEntity, entry.entity_id)
        assert node is not None
        return node.version


async def _tsts2_refused(coro: Any, status: int, code: str, sentence: str) -> None:
    with pytest.raises(APIError) as caught:
        await coro
    assert (caught.value.status_code, caught.value.code, caught.value.message) == (
        status,
        code,
        sentence,
    )


async def _tsts2_raw_entry(
    maker: Maker, project: uuid.UUID, section: SolusSection, payload: dict[str, Any] | None
) -> uuid.UUID:
    async with maker() as db:
        entry = await add_text_entry(
            db, project, section, NAME, author="sol", created_by=None, payload=payload
        )
        await db.commit()
        return entry.id


async def test_save_creates_a_sol_entry_with_the_name_and_a_fresh_test(
    maker: Maker, world: _Tsts2World
) -> None:
    spec = _tsts2_spec(world.part)

    entry, replaced = await _tsts2_save(maker, world, spec)

    assert replaced is False
    async with maker() as db:
        stored = await db.get(SolusEntry, entry.id)
        assert stored is not None
        assert (stored.section, stored.kind, stored.author) == (
            SolusSection.TESTS,
            SolusEntryKind.SOL,
            "sol",
        )
        assert (stored.text, stored.created_by) == (NAME, world.member)
        assert stored.payload == fresh_test(spec).model_dump(mode="json")
        assert stored.entity_id is not None


async def test_the_same_name_again_replaces_in_place_and_clears_the_last_result(
    maker: Maker, world: _Tsts2World
) -> None:
    first, _ = await _tsts2_save(maker, world, _tsts2_spec(world.part))
    async with maker() as db:
        loaded = await load_test(db, world.project, first.id)
        await write_result(db, *_tsts3_ids(loaded), _tsts2_passed(loaded.test.fingerprint))
        await db.commit()
    before = await _tsts2_version(maker, first.id)
    edited = _tsts2_spec(world.part, target=0.75)

    again, replaced = await _tsts2_save(maker, world, edited)

    assert (again.id, replaced) == (first.id, True)
    payload = await _tsts2_payload(maker, first.id)
    assert payload == fresh_test(edited).model_dump(mode="json")
    assert payload is not None and payload["last_result"] is None
    assert await _tsts2_version(maker, first.id) == before + 1
    async with maker() as db:
        count = await db.scalar(
            select(func.count()).where(
                SolusEntry.project_id == world.project, SolusEntry.section == SolusSection.TESTS
            )
        )
        assert count == 1


async def test_a_running_test_refuses_a_save_and_an_expired_mark_is_replaced(
    maker: Maker, world: _Tsts2World
) -> None:
    spec = _tsts2_spec(world.part)
    entry, _ = await _tsts2_save(maker, world, spec)
    mark = _tsts2_mark(world, fresh_test(spec).fingerprint)
    await _tsts2_mark_running(maker, world, entry.id, mark)
    running = await _tsts2_payload(maker, entry.id)

    await _tsts2_refused(
        _tsts2_save(maker, world, spec, now=mark.expires_at - timedelta(seconds=1)),
        409,
        "conflict",
        IS_RUNNING,
    )
    assert await _tsts2_payload(maker, entry.id) == running

    again, replaced = await _tsts2_save(maker, world, spec, now=mark.expires_at)
    assert (again.id, replaced) == (entry.id, True)
    payload = await _tsts2_payload(maker, entry.id)
    assert payload is not None and payload["running"] is None


async def test_after_a_rename_find_by_name_answers_the_oldest_and_a_save_replaces_it(
    maker: Maker, world: _Tsts2World
) -> None:
    oldest, _ = await _tsts2_save(maker, world, _tsts2_spec(world.part))
    newer, _ = await _tsts2_save(maker, world, _tsts2_spec(world.part), name="Other test")
    async with maker() as db:
        entry = await db.get(SolusEntry, newer.id)
        assert entry is not None
        await update_text(db, entry, NAME)
        await db.commit()

    async with maker() as db:
        found = await find_by_name(db, world.project, NAME)
    assert found is not None and found.entry.id == oldest.id and found.name == NAME

    again, replaced = await _tsts2_save(maker, world, _tsts2_spec(world.part, target=0.25))
    assert (again.id, replaced) == (oldest.id, True)


async def test_two_tests_of_one_name_and_one_time_answer_the_lower_id(
    maker: Maker, world: _Tsts2World
) -> None:
    first, _ = await _tsts2_save(maker, world, _tsts2_spec(world.part))
    second = await _tsts2_raw_entry(
        maker,
        world.project,
        SolusSection.TESTS,
        fresh_test(_tsts2_spec(world.part)).model_dump(mode="json"),
    )
    async with maker() as db:
        await db.execute(
            update(SolusEntry)
            .where(SolusEntry.id.in_([first.id, second]))
            .values(created_at=utcnow())
        )
        await db.commit()
        found = await find_by_name(db, world.project, NAME)
    assert found is not None and found.entry.id == min(first.id, second)


@pytest.mark.parametrize(
    "asked", ["sweep the shoulder", "Sweep  the shoulder", "Sweep the shoulder ", " Sweep"]
)
async def test_find_by_name_is_exact(maker: Maker, world: _Tsts2World, asked: str) -> None:
    await _tsts2_save(maker, world, _tsts2_spec(world.part))

    async with maker() as db:
        assert await find_by_name(db, world.project, asked) is None
        assert await find_by_name(db, world.project, NAME) is not None


async def test_find_by_name_skips_other_projects_sections_and_deleted_entries(
    maker: Maker, world: _Tsts2World
) -> None:
    payload = fresh_test(_tsts2_spec(world.part)).model_dump(mode="json")
    await _tsts2_raw_entry(maker, world.other, SolusSection.TESTS, payload)
    await _tsts2_raw_entry(maker, world.project, SolusSection.DOCUMENTATION, None)
    deleted = await _tsts2_raw_entry(maker, world.project, SolusSection.TESTS, payload)
    async with maker() as db:
        await db.execute(
            update(SolusEntry).where(SolusEntry.id == deleted).values(deleted_at=utcnow())
        )
        await db.commit()
        assert await find_by_name(db, world.project, NAME) is None


# ------------------------------------------- save_target: the entry a save of that name replaces


async def test_save_target_answers_the_entry_a_save_replaces_with_its_test(
    maker: Maker, world: _Tsts2World
) -> None:
    oldest, _ = await _tsts2_save(maker, world, _tsts2_spec(world.part))
    await _tsts2_raw_entry(
        maker, world.project, SolusSection.TESTS, {"spec": "a later, unreadable twin"}
    )

    async with maker() as db:
        target = await sim_test_store.save_target(db, world.project, NAME)
        missing = await sim_test_store.save_target(db, world.project, "Sweep  the shoulder")

    assert target is not None and target.entry.id == oldest.id
    assert target.test == fresh_test(_tsts2_spec(world.part))
    assert missing is None


async def test_save_target_answers_an_unreadable_entry_find_by_name_refuses(
    maker: Maker, world: _Tsts2World
) -> None:
    unreadable = await _tsts2_raw_entry(maker, world.project, SolusSection.TESTS, {"spec": 1})

    async with maker() as db:
        target = await sim_test_store.save_target(db, world.project, NAME)
        await _tsts2_refused(
            find_by_name(db, world.project, NAME), 422, "validation_error", UNREADABLE
        )

    assert target is not None and (target.entry.id, target.test) == (unreadable, None)
    entry, replaced = await _tsts2_save(maker, world, _tsts2_spec(world.part))
    assert (entry.id, replaced) == (target.entry.id, True)


async def test_save_target_reads_under_the_project_lock_and_in_scope(
    maker: Maker, world: _Tsts2World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _tsts2_raw_entry(maker, world.other, SolusSection.TESTS, {"spec": 1})
    locked: list[uuid.UUID] = []
    real = lock_project

    async def spy(db: AsyncSession, project: uuid.UUID) -> None:
        locked.append(project)
        await real(db, project)

    monkeypatch.setattr(sim_test_store, "lock_project", spy)
    async with maker() as db:
        assert await sim_test_store.save_target(db, world.project, NAME) is None

    assert locked == [world.project]


async def test_mark_running_writes_the_mark_and_refuses_a_second_unexpired_one(
    maker: Maker, world: _Tsts2World
) -> None:
    spec = _tsts2_spec(world.part)
    entry, _ = await _tsts2_save(maker, world, spec)
    mark = _tsts2_mark(world, fresh_test(spec).fingerprint)

    loaded = await _tsts2_mark_running(maker, world, entry.id, mark)

    assert loaded.test.running == mark and loaded.name == NAME
    payload = await _tsts2_payload(maker, entry.id)
    assert StoredBenchTest.model_validate(payload).running == mark
    second = _tsts2_mark(world, mark.fingerprint)
    await _tsts2_refused(
        _tsts2_mark_running(maker, world, entry.id, second), 409, "conflict", ALREADY_RUNNING
    )
    assert await _tsts2_payload(maker, entry.id) == payload


async def test_mark_running_refuses_a_changed_fingerprint(maker: Maker, world: _Tsts2World) -> None:
    entry, _ = await _tsts2_save(maker, world, _tsts2_spec(world.part))
    stale = fresh_test(_tsts2_spec(world.part, target=0.9)).fingerprint
    before = await _tsts2_payload(maker, entry.id)

    await _tsts2_refused(
        _tsts2_mark_running(maker, world, entry.id, _tsts2_mark(world, stale)),
        409,
        "conflict",
        CHANGED,
    )
    assert await _tsts2_payload(maker, entry.id) == before


async def test_mark_running_takes_over_an_expired_mark(maker: Maker, world: _Tsts2World) -> None:
    spec = _tsts2_spec(world.part)
    entry, _ = await _tsts2_save(maker, world, spec)
    first = _tsts2_mark(world, fresh_test(spec).fingerprint)
    await _tsts2_mark_running(maker, world, entry.id, first)
    later = _tsts2_mark(world, first.fingerprint, started_at=first.expires_at)

    loaded = await _tsts2_mark_running(maker, world, entry.id, later, now=first.expires_at)

    assert loaded.test.running == later


async def test_mark_running_reads_the_entry_again_under_the_lock(
    maker: Maker, world: _Tsts2World
) -> None:
    spec = _tsts2_spec(world.part)
    entry, _ = await _tsts2_save(maker, world, spec)
    fingerprint = fresh_test(spec).fingerprint
    async with maker() as stale:
        await load_test(stale, world.project, entry.id)  # the entry sits in this identity map
        await stale.commit()
        await _tsts2_mark_running(maker, world, entry.id, _tsts2_mark(world, fingerprint))

        await _tsts2_refused(
            mark_running(stale, world.project, entry.id, _tsts2_mark(world, fingerprint), _T0),
            409,
            "conflict",
            ALREADY_RUNNING,
        )


async def test_the_501st_test_is_refused_by_the_section_cap(
    maker: Maker, world: _Tsts2World
) -> None:
    async with maker() as db:
        db.add_all(
            SolusEntry(
                project_id=world.project,
                section=SolusSection.TESTS,
                kind=SolusEntryKind.SOL,
                author="sol",
                text=f"test {n}",
            )
            for n in range(MAX_ENTRIES_PER_SECTION)
        )
        await db.commit()

    await _tsts2_refused(
        _tsts2_save(maker, world, _tsts2_spec(world.part)),
        422,
        "validation_error",
        f"Section holds at most {MAX_ENTRIES_PER_SECTION} entries",
    )


@pytest.mark.parametrize("case", ["other_project", "deleted", "other_section", "random_id"])
async def test_load_test_answers_not_found(maker: Maker, world: _Tsts2World, case: str) -> None:
    payload = fresh_test(_tsts2_spec(world.part)).model_dump(mode="json")
    project = world.other if case == "other_project" else world.project
    section = SolusSection.DOCUMENTATION if case == "other_section" else SolusSection.TESTS
    entry_id = await _tsts2_raw_entry(maker, project, section, payload)
    async with maker() as db:
        if case == "deleted":
            await db.execute(
                update(SolusEntry).where(SolusEntry.id == entry_id).values(deleted_at=utcnow())
            )
            await db.commit()
        asked = uuid.uuid4() if case == "random_id" else entry_id

        await _tsts2_refused(load_test(db, world.project, asked), 404, "not_found", NOT_FOUND)


async def test_load_test_answers_422_for_an_unparsable_payload(
    maker: Maker, world: _Tsts2World
) -> None:
    entry_id = await _tsts2_raw_entry(maker, world.project, SolusSection.TESTS, {"spec": 1})

    async with maker() as db:
        await _tsts2_refused(
            load_test(db, world.project, entry_id), 422, "validation_error", UNREADABLE
        )


async def test_load_test_reads_a_test_in_a_bound_member_scope(
    maker: Maker, world: _Tsts2World
) -> None:
    entry, _ = await _tsts2_save(maker, world, _tsts2_spec(world.part))

    async with maker() as db:
        with bind_scope(GraphReadScope(world.project, viewer_id=world.member)):
            loaded = await load_test(db, world.project, entry.id)
    assert loaded.entry.id == entry.id and loaded.name == NAME


async def test_payload_writes_reassign_the_dict_and_bump_the_version_once_each(
    maker: Maker, world: _Tsts2World
) -> None:
    spec = _tsts2_spec(world.part)
    entry, _ = await _tsts2_save(maker, world, spec)
    start = await _tsts2_version(maker, entry.id)
    async with maker() as db:
        loaded = await load_test(db, world.project, entry.id)
        before = loaded.entry.payload
        marked = await mark_running(
            db, world.project, entry.id, _tsts2_mark(world, loaded.test.fingerprint), _T0
        )
        assert marked.entry.payload is not before
        assert marked.entry.payload == marked.test.model_dump(mode="json")
        await db.commit()
    assert await _tsts2_version(maker, entry.id) == start + 1

    async with maker() as db:
        loaded = await load_test(db, world.project, entry.id)
        before = loaded.entry.payload
        result = _tsts2_passed(loaded.test.fingerprint)
        await write_result(db, *_tsts3_ids(loaded), result)
        assert loaded.entry.payload is not before
        await db.commit()
    assert await _tsts2_version(maker, entry.id) == start + 2
    stored = StoredBenchTest.model_validate(await _tsts2_payload(maker, entry.id))
    assert (stored.last_result, stored.running) == (result, None)


async def test_write_result_keeps_an_edit_made_since_the_load(
    maker: Maker, world: _Tsts2World
) -> None:
    spec = _tsts2_spec(world.part)
    entry, _ = await _tsts2_save(maker, world, spec)
    async with maker() as db:
        loaded = await load_test(db, world.project, entry.id)
    annotated = spec.model_copy(update={"notes": "watch the elbow"})
    async with maker() as db:
        row = await db.get(SolusEntry, entry.id)
        assert row is not None
        row.payload = fresh_test(annotated).model_dump(mode="json")
        await db.commit()

    async with maker() as db:
        await write_result(db, *_tsts3_ids(loaded), _tsts2_passed(loaded.test.fingerprint))
        await db.commit()

    stored = StoredBenchTest.model_validate(await _tsts2_payload(maker, entry.id))
    assert stored.spec.notes == "watch the elbow" and stored.last_result is not None


async def test_write_result_leaves_a_newer_mark_and_writes_nothing(
    maker: Maker, world: _Tsts2World
) -> None:
    """P9 review findings 18 and 20: the mark judged was taken over (expired, then a newer
    start marked the test) while the judge settled: the newer mark stands, nothing is stamped."""
    entry, _ = await _tsts2_save(maker, world, _tsts2_spec(world.part))
    fingerprint = fresh_test(_tsts2_spec(world.part)).fingerprint
    await _tsts2_mark_running(maker, world, entry.id, _tsts2_mark(world, fingerprint))
    async with maker() as db:
        loaded = await load_test(db, world.project, entry.id)
    later = _T0 + timedelta(hours=1)
    newer = _tsts2_mark(world, fingerprint, started_at=later)
    await _tsts2_mark_running(maker, world, entry.id, newer, later)
    before = await _tsts2_version(maker, entry.id)

    async with maker() as db:
        written = await write_result(db, *_tsts3_ids(loaded), _tsts2_passed(fingerprint))
        await db.commit()

    assert written == "replaced"
    stored = StoredBenchTest.model_validate(await _tsts2_payload(maker, entry.id))
    assert (stored.running, stored.last_result) == (newer, None)
    assert await _tsts2_version(maker, entry.id) == before


async def test_write_result_stamps_no_verdict_on_a_test_edited_since_it_ran(
    maker: Maker, world: _Tsts2World
) -> None:
    """P9 review finding 19: the spec changed after the run began; its mark is still the one
    judged, so it is cleared, but the verdict of the OLD spec is not stamped on the new one."""
    spec = _tsts2_spec(world.part)
    entry, _ = await _tsts2_save(maker, world, spec)
    mark = _tsts2_mark(world, fresh_test(spec).fingerprint)
    marked = await _tsts2_mark_running(maker, world, entry.id, mark)
    edited = _tsts2_spec(world.part, target=0.75)
    async with maker() as db:
        row = await db.get(SolusEntry, entry.id)
        assert row is not None
        row.payload = merged_test(marked.test, edited).model_dump(mode="json")
        await db.commit()

    async with maker() as db:
        written = await write_result(db, *_tsts3_ids(marked), _tsts2_passed(mark.fingerprint))
        await db.commit()

    assert written == "changed"
    stored = StoredBenchTest.model_validate(await _tsts2_payload(maker, entry.id))
    assert stored.fingerprint == fresh_test(edited).fingerprint
    assert (stored.running, stored.last_result) == (None, None)


async def test_write_result_of_the_judged_mark_stores_the_verdict(
    maker: Maker, world: _Tsts2World
) -> None:
    spec = _tsts2_spec(world.part)
    entry, _ = await _tsts2_save(maker, world, spec)
    mark = _tsts2_mark(world, fresh_test(spec).fingerprint)
    marked = await _tsts2_mark_running(maker, world, entry.id, mark)
    result = _tsts2_passed(mark.fingerprint)

    async with maker() as db:
        written = await write_result(db, *_tsts3_ids(marked), result)
        await db.commit()

    assert written == "stored"
    stored = StoredBenchTest.model_validate(await _tsts2_payload(maker, entry.id))
    assert (stored.running, stored.last_result) == (None, result)


async def test_a_payload_over_the_bound_is_refused_and_nothing_is_written(
    maker: Maker, world: _Tsts2World, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = _tsts2_spec(world.part)
    entry, _ = await _tsts2_save(maker, world, spec)
    before = await _tsts2_payload(maker, entry.id)
    monkeypatch.setattr(sim_test_store, "TEST_PAYLOAD_MAX_BYTES", 64)
    mark = _tsts2_mark(world, fresh_test(spec).fingerprint)

    await _tsts2_refused(
        _tsts2_mark_running(maker, world, entry.id, mark), 422, "validation_error", TOO_LARGE
    )
    async with maker() as db:
        loaded = await load_test(db, world.project, entry.id)
        await _tsts2_refused(
            write_result(db, *_tsts3_ids(loaded), _tsts2_passed(loaded.test.fingerprint)),
            422,
            "validation_error",
            TOO_LARGE,
        )
    await _tsts2_refused(_tsts2_save(maker, world, spec), 422, "validation_error", TOO_LARGE)
    await _tsts2_refused(
        _tsts2_save(maker, world, spec, name="A new test"), 422, "validation_error", TOO_LARGE
    )
    assert await _tsts2_payload(maker, entry.id) == before


async def test_save_refuses_an_unknown_rule_and_a_bad_name(
    maker: Maker, world: _Tsts2World
) -> None:
    await _tsts2_refused(
        _tsts2_save(maker, world, _tsts2_spec(world.part, rule="no_such_rule")),
        422,
        "validation_error",
        UNKNOWN_RULE,
    )
    for name in ("two\nlines", "x" * 121, "   "):
        await _tsts2_refused(
            _tsts2_save(maker, world, _tsts2_spec(world.part), name=name),
            422,
            "validation_error",
            NAME_RULE,
        )


async def test_save_strips_the_name_and_replaces_an_unreadable_test(
    maker: Maker, world: _Tsts2World
) -> None:
    unreadable = await _tsts2_raw_entry(maker, world.project, SolusSection.TESTS, {"spec": 1})
    spec = _tsts2_spec(world.part)

    entry, replaced = await _tsts2_save(maker, world, spec, name=f"  {NAME}  ")

    assert (entry.id, replaced) == (unreadable, True)
    assert await _tsts2_payload(maker, unreadable) == fresh_test(spec).model_dump(mode="json")


def _tsts3_ids(loaded: LoadedTest) -> tuple[uuid.UUID, uuid.UUID, StoredBenchTest]:
    """`write_result`'s plain arguments for a loaded test: its project, its entry, the test."""
    return loaded.entry.project_id, loaded.entry.id, loaded.test


# ----------------------------------------------------------------------------- tests_running_on


async def _tsts2_running_on(maker: Maker, project: uuid.UUID, session_id: uuid.UUID) -> int:
    async with maker() as db:
        # through the module: imported by name, pytest would collect it as a test
        return await sim_test_store.tests_running_on(db, project, session_id, _T0)


async def _tsts2_marked_on(
    maker: Maker, world: _Tsts2World, session_id: uuid.UUID, *, name: str = NAME
) -> uuid.UUID:
    spec = _tsts2_spec(world.part)
    entry, _ = await _tsts2_save(maker, world, spec, name=name)
    mark = _tsts2_mark(world, fresh_test(spec).fingerprint)
    await _tsts2_mark_running(
        maker, world, entry.id, mark.model_copy(update={"session_id": session_id})
    )
    return entry.id


async def test_tests_running_on_with_no_running_test_is_zero(
    maker: Maker, world: _Tsts2World
) -> None:
    await _tsts2_save(maker, world, _tsts2_spec(world.part))
    assert await _tsts2_running_on(maker, world.project, uuid.uuid4()) == 0


async def test_tests_running_on_counts_the_marks_naming_that_session(
    maker: Maker, world: _Tsts2World
) -> None:
    session_id = uuid.uuid4()
    await _tsts2_marked_on(maker, world, session_id)
    assert await _tsts2_running_on(maker, world.project, session_id) == 1
    await _tsts2_marked_on(maker, world, session_id, name="Second")
    assert await _tsts2_running_on(maker, world.project, session_id) == 2


async def test_tests_running_on_skips_the_excluded_test(maker: Maker, world: _Tsts2World) -> None:
    session_id = uuid.uuid4()
    entry_id = await _tsts2_marked_on(maker, world, session_id)
    async with maker() as db:
        counted = await sim_test_store.tests_running_on(
            db, world.project, session_id, _T0, excluding=entry_id
        )
    assert counted == 0


async def test_tests_running_on_skips_a_mark_on_another_session(
    maker: Maker, world: _Tsts2World
) -> None:
    await _tsts2_marked_on(maker, world, uuid.uuid4())
    assert await _tsts2_running_on(maker, world.project, uuid.uuid4()) == 0


async def test_tests_running_on_skips_an_expired_mark(maker: Maker, world: _Tsts2World) -> None:
    session_id = uuid.uuid4()
    await _tsts2_marked_on(maker, world, session_id)
    expiry = _T0 + timedelta(seconds=2.0 + RUN_GRACE_SECONDS)
    async with maker() as db:
        assert await sim_test_store.tests_running_on(db, world.project, session_id, expiry) == 0


async def test_tests_running_on_skips_another_projects_test(
    maker: Maker, world: _Tsts2World
) -> None:
    session_id, spec = uuid.uuid4(), _tsts2_spec(world.part)
    mark = _tsts2_mark(world, fresh_test(spec).fingerprint)
    running = fresh_test(spec).model_copy(
        update={"running": mark.model_copy(update={"session_id": session_id})}
    )
    payload = running.model_dump(mode="json")
    await _tsts2_raw_entry(maker, world.other, SolusSection.TESTS, payload)
    assert await _tsts2_running_on(maker, world.other, session_id) == 1
    assert await _tsts2_running_on(maker, world.project, session_id) == 0


async def test_tests_running_on_counts_an_unparsable_payload_as_not_running(
    maker: Maker, world: _Tsts2World
) -> None:
    session_id = uuid.uuid4()
    payload = {"spec": 1, "running": {"session_id": str(session_id)}}
    await _tsts2_raw_entry(maker, world.project, SolusSection.TESTS, payload)
    assert await _tsts2_running_on(maker, world.project, session_id) == 0
