"""SOLUSDEV-330 P10 (record defect 8): a crashed recording stays reachable on R1.

A streamer killed mid-recording leaves only an unfinished `NNNNNN.open` segment (never copied, by
design), its `meta.json` and `.lock`; the run's pull lists nothing and ends `done` with 0 bytes,
and the robot keeps the folder. R1 must still list that folder for the person who recorded it
(Delete always; caps never delete), while a copy the pull took whole stays hidden even when the
hello that listed it is older than the pull."""

from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from solus_api.livebench.robot_link import link_types as lt
from solus_api.livebench.robot_link.pull_routes import _pr_mine, _pr_partition
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs import store as run_store
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_import_filing import _TifStore
from test_pull_filing import T0, tpf_project, tpf_run

_TPL_BRAIN = uuid.UUID(int=3)
_TPL_STARTED_US = 1_763_900_000_000_000


def _tpl_left(run_id: uuid.UUID, *, segments: int, complete: bool) -> lt.HelloLeftover:
    return lt.HelloLeftover(
        run=run_id, bytes=2_851_231, segments=segments, complete=complete,
        started_us=_TPL_STARTED_US,
    )  # fmt: skip


def _tpl_named(left: lt.HelloLeftover, state: str | None) -> list[uuid.UUID]:
    out = _pr_partition([(_TPL_BRAIN, left)], {left.run: state}, None)
    assert out.others == 0
    return [row.run_id for row in out.recordings]


def test_a_crashed_copy_whose_pull_ended_done_is_still_listed() -> None:
    crashed = _tpl_left(uuid.uuid4(), segments=0, complete=False)
    assert _tpl_named(crashed, "done") == [crashed.run]


def test_a_copy_pulled_whole_or_deleted_stays_hidden() -> None:
    stale = _tpl_left(uuid.uuid4(), segments=1, complete=True)  # the hello predates the pull
    assert _tpl_named(stale, "done") == []
    gone = _tpl_left(uuid.uuid4(), segments=0, complete=False)
    assert _tpl_named(gone, "deleted") == []


async def _tpl_done_run(
    world: tuple[Any, Any], project_id: uuid.UUID, recorder_id: uuid.UUID
) -> uuid.UUID:
    """A run `recorder_id` recorded in `project_id` whose robot copy's pull ended `done`."""
    maker, store = world
    run_id = await tpf_run(maker, store, project_id, recorder_id, [], {}, robot_id=uuid.uuid4())
    done = rt.RobotPullOut(
        brain_id=_TPL_BRAIN, state="done", bytes_done=0, bytes_total=0, segments_done=0,
        segments_total=0, stopped_reason=None, filled_ms=0, filled_gaps=0, updated_at=T0,
    )  # fmt: skip
    async with maker() as session:
        entity = await run_store.record(session, project_id, run_id)
        held = dict(entity.attrs[run_store.RECORDING])
        entity.attrs = {
            **entity.attrs,
            run_store.RECORDING: {**held, "robot": done.model_dump(mode="json")},
        }
        await session.commit()
    return run_id


async def test_another_members_done_run_and_another_projects_run_are_counted_never_named(
    db: AsyncSession, engine: AsyncEngine, tmp_path: Path
) -> None:
    project_id, alice = await tpf_project(db)
    other_project, bob = await tpf_project(db)
    world = (async_sessionmaker(engine, expire_on_commit=False), _TifStore(tmp_path / "a"))
    hers = await _tpl_done_run(world, project_id, alice)
    bobs = await _tpl_done_run(world, project_id, bob)
    elsewhere = await _tpl_done_run(world, other_project, alice)
    left = [
        (_TPL_BRAIN, _tpl_left(run, segments=0, complete=False)) for run in (hers, bobs, elsewhere)
    ]
    ctx = SimpleNamespace(project=SimpleNamespace(id=project_id), user=SimpleNamespace(id=alice))

    async with world[0]() as session:
        mine = await _pr_mine(session, ctx, {one.run for _b, one in left})  # type: ignore[arg-type]
    out = _pr_partition(left, mine, None)

    assert [row.run_id for row in out.recordings] == [hers]
    assert out.others == 2 and out.others_bytes == 2 * 2_851_231


def test_a_left_or_failed_copy_is_listed_as_before() -> None:
    for state in ("left", "failed", "cancelled", None):
        left = _tpl_left(uuid.uuid4(), segments=1, complete=True)
        assert _tpl_named(left, state) == [left.run]
