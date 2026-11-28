"""SOLUSDEV-330 P6 review round 3, findings 1, 2 and 4 (the judge's side).

The failed mark decides under the lock: when the run's checkpoint is no longer the one this
judging's `done` save read, that save committed (its commit reply may have been lost to the
cancellation, so the commit listener never ran) and the run stays `done`. A re-judge that starts
from an earlier `done` and is cancelled before its own commit still ends `failed`. The judging
fills its caller's `JudgeProgress` (saved, findings, parts), so the runner can answer what really
happened; and a failed mark whose save is cut by its bound leaves no manifest bytes behind."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.livebench.recordings import recording_judge as rj
from solus_api.livebench.runs import store as run_store
from sqlalchemy.ext.asyncio import AsyncEngine
from test_in_graph import _Team, _team
from test_recording_judge import (
    _trj_by_id,
    _trj_entity,
    _trj_judge,
    _trj_manifest,
    _trj_rows,
    _trj_source,
    _trj_world,
    _TrjWorld,
)
from test_run_save_steps import _tss_objects

_TX2_WAIT_S = 30.0  # every wait in this file is bounded


@pytest.fixture
async def team(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> _Team:
    return await _team(client, alice_headers, bob_headers)


@pytest.fixture
async def world(app: FastAPI, engine: AsyncEngine, team: _Team, tmp_path: Path) -> _TrjWorld:
    return await _trj_world(app, engine, team, tmp_path)


def _tx2_reply_lost(monkeypatch: pytest.MonkeyPatch) -> None:
    """The `done` save's COMMIT is applied, then the cancellation lands before its reply is
    read: SQLAlchemy never runs the commit listener (it is a no-op here) and the save raises."""
    monkeypatch.setattr(rj._RjState, "committed", lambda _self, _session: None)
    save = run_store.save

    async def lost(*args: Any, **kwargs: Any) -> Any:
        if kwargs["recording"].source.judged == "done":
            session = args[0]
            commit = session.commit

            async def applied() -> None:
                await commit()
                raise asyncio.CancelledError

            session.commit = applied
        return await save(*args, **kwargs)

    monkeypatch.setattr(run_store, "save", lost)


async def _tx2_judge(world: _TrjWorld, progress: rj.JudgeProgress) -> rj.JudgeOutcome:
    state = world.app.state
    return await rj.judge_recording(
        world.maker, state.artifact_store, state.envelope_cache, state.settings,
        project_id=world.pid, user_id=world.team.alice_id, run_id=world.run_id, progress=progress,
    )  # fmt: skip


async def test_a_done_commit_whose_reply_is_lost_to_a_cancel_leaves_the_run_done(
    world: _TrjWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tx2_reply_lost(monkeypatch)

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(_trj_judge(world), _TX2_WAIT_S)

    source = await _trj_source(world)
    assert source.judged == "done" and source.judged_parts
    rows = await _trj_rows(world)
    assert rows and set(_trj_by_id(await _trj_manifest(world))) == {row.id for row in rows}


async def test_a_rejudge_of_a_done_run_cancelled_before_its_commit_ends_failed(
    world: _TrjWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bare `judged == "done"` check would keep the earlier `done`: the checkpoint decides."""
    assert not (await _trj_judge(world)).failed
    reached, save = asyncio.Event(), run_store.save

    async def held(*args: Any, **kwargs: Any) -> Any:
        if kwargs["recording"].source.judged == "done":
            reached.set()
            await asyncio.Event().wait()  # released only by the test's cancellation
        return await save(*args, **kwargs)

    monkeypatch.setattr(run_store, "save", held)
    task = asyncio.create_task(_trj_judge(world))
    await asyncio.wait_for(reached.wait(), _TX2_WAIT_S)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, _TX2_WAIT_S)
    assert (await _trj_source(world)).judged == "failed"


@pytest.mark.parametrize("ends", ["reply_lost", "old_bytes_held"])
async def test_a_cancel_after_the_done_commit_leaves_the_progress_saved_with_its_counts(
    world: _TrjWorld, monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    """Either the listener saw the commit (the old manifest's delete is held), or the mark
    learned it under the lock (the reply was lost): the caller reads what was committed."""
    progress = rj.JudgeProgress()
    if ends == "reply_lost":
        _tx2_reply_lost(monkeypatch)
        task = asyncio.create_task(_tx2_judge(world, progress))
    else:
        artifacts, reached = world.app.state.artifact_store, asyncio.Event()
        old, delete = str((await _trj_entity(world)).attrs["checkpoint_id"]), artifacts.delete

        async def held(key: str) -> None:
            if key == old:
                reached.set()
                await asyncio.Event().wait()  # released only by the test's cancellation
            await delete(key)

        monkeypatch.setattr(artifacts, "delete", held)
        task = asyncio.create_task(_tx2_judge(world, progress))
        await asyncio.wait_for(reached.wait(), _TX2_WAIT_S)
        task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, _TX2_WAIT_S)

    rows = await _trj_rows(world)
    parts = len((await _trj_source(world)).judged_parts)
    assert (progress.saved, progress.findings, progress.parts) == (True, len(rows), parts)
    assert rows and parts


async def test_a_judging_that_fails_leaves_the_progress_unsaved(
    world: _TrjWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(_job: Any, _plan: Any) -> Any:
        raise RuntimeError("the evaluator broke")

    monkeypatch.setattr(rj, "_rj_drive", broken)
    progress = rj.JudgeProgress()
    outcome = await asyncio.wait_for(_tx2_judge(world, progress), _TX2_WAIT_S)
    assert outcome.failed and not progress.saved


async def test_a_failed_mark_cut_by_its_bound_inside_the_save_leaves_no_bytes(
    world: _TrjWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 4: the save's project lock hangs after the manifest's bytes are stored; the
    mark's bound cancels it, and the bytes go with it."""
    reached = asyncio.Event()

    async def hung(*_: Any) -> None:
        reached.set()
        await asyncio.Event().wait()  # released only by the mark's own bound

    monkeypatch.setattr(run_store, "lock_project", hung)
    monkeypatch.setattr(rj, "_RJ_MARK_SECONDS", 0.5)
    before, state = _tss_objects(world.app), world.app.state
    await asyncio.wait_for(
        rj.mark_judged_failed(
            world.maker, state.artifact_store, state.envelope_cache, state.settings,
            project_id=world.pid, user_id=world.team.alice_id, run_id=world.run_id,
        ),
        _TX2_WAIT_S,
    )  # fmt: skip
    assert reached.is_set() and _tss_objects(world.app) == before
