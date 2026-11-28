"""SOLUSDEV-330 P6 review round 4, findings 3, 4, 7, 9, 10 (the judge's side).

The failed mark decides "this judging's `done` save committed" from what that save WROTE: the
artifact id its COMMIT was about to make the run's checkpoint. Only a row with that id in the
run's project proves the commit applied; another writer moving the checkpoint (a recorded look's
filing) proves nothing. A `done` commit that applied but raised leaves the judging `done`. The
mark stays bounded when the store's delete hangs. Every wait in this file is bounded."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.livebench.recordings import recording_judge as rj
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs import store_saving
from solus_api.models import Artifact
from solus_api.services.solus_graph import lock_project
from sqlalchemy import event as sa_event
from sqlalchemy.ext.asyncio import AsyncEngine
from test_in_graph import _Team, _team
from test_recording_judge import _trj_judge, _trj_manifest, _trj_source, _trj_world, _TrjWorld

_TX3_WAIT_S = 30.0


@pytest.fixture
async def team(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> _Team:
    return await _team(client, alice_headers, bob_headers)


@pytest.fixture
async def world(app: FastAPI, engine: AsyncEngine, team: _Team, tmp_path: Path) -> _TrjWorld:
    return await _trj_world(app, engine, team, tmp_path)


async def _tx3_judge(world: _TrjWorld, progress: rj.JudgeProgress) -> rj.JudgeOutcome:
    state = world.app.state
    return await rj.judge_recording(
        world.maker, state.artifact_store, state.envelope_cache, state.settings,
        project_id=world.pid, user_id=world.team.alice_id, run_id=world.run_id, progress=progress,
    )  # fmt: skip


async def _tx3_look_filed(world: _TrjWorld, save: Any) -> str:
    """Another writer (as `look_recorded._lrc_file`): a final save with no `recording`, which
    keeps the run's `judged` and moves its checkpoint. Its new checkpoint id."""
    artifacts = world.app.state.artifact_store
    async with world.maker() as session:
        await lock_project(session, world.pid)
        entity = await run_store.record(session, world.pid, world.run_id, lock=True)
        info = run_store.summary(entity)
        manifest = await run_store.load(session, artifacts, entity, world.team.alice_id, 3600)
        await save(session, artifacts, entity, info, manifest, world.team.alice_id, final=True)
        return str(entity.attrs["checkpoint_id"])


def _tx3_look_before_the_mark(world: _TrjWorld, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A look filing commits after the `done` save ended and before the failed mark runs."""
    filed: list[str] = []
    mark, save = rj._rj_save, run_store.save

    async def look_first(job: Any, done: Any) -> int:
        if done is None and not filed:
            filed.append(await _tx3_look_filed(world, save))
        return await mark(job, done)

    monkeypatch.setattr(rj, "_rj_save", look_first)
    return filed


def _tx3_done_save(monkeypatch: pytest.MonkeyPatch, ends: str) -> asyncio.Event:
    """The `done` save stops before its commit: it fails, or it is held for a cancel."""
    reached, save = asyncio.Event(), run_store.save

    async def stopped(*args: Any, **kwargs: Any) -> Any:
        recording = kwargs.get("recording")
        if recording is not None and recording.source.judged == "done":
            reached.set()
            if ends == "fails":
                raise ConnectionResetError("before the commit")
            await asyncio.Event().wait()  # released only by the test's cancellation
        return await save(*args, **kwargs)

    monkeypatch.setattr(run_store, "save", stopped)
    return reached


@pytest.mark.parametrize("ends", ["fails", "cancelled"])
async def test_a_rejudge_that_did_not_commit_ends_failed_though_a_look_moved_the_checkpoint(
    world: _TrjWorld, monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    assert not (await _trj_judge(world)).failed  # the run is `done` from an earlier judging
    filed = _tx3_look_before_the_mark(world, monkeypatch)
    reached, progress = _tx3_done_save(monkeypatch, ends), rj.JudgeProgress()
    task = asyncio.create_task(_tx3_judge(world, progress))
    if ends == "fails":
        outcome = await asyncio.wait_for(task, _TX3_WAIT_S)
        assert outcome.failed
    else:
        await asyncio.wait_for(reached.wait(), _TX3_WAIT_S)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, _TX3_WAIT_S)

    assert filed and (await _trj_source(world)).judged == "failed"
    assert (progress.saved, progress.findings, progress.parts) == (False, 0, 0)


async def test_a_done_commit_whose_reply_a_cancel_took_stays_done_after_a_look_moved_it(
    world: _TrjWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row of what the `done` save wrote exists (retired by the look's save): committed."""
    monkeypatch.setattr(rj._RjState, "committed", lambda _self, _session: None)
    filed, save = _tx3_look_before_the_mark(world, monkeypatch), run_store.save

    async def reply_lost(*args: Any, **kwargs: Any) -> Any:
        if kwargs["recording"].source.judged == "done":
            session, commit = args[0], args[0].commit

            async def applied() -> None:
                await commit()
                raise asyncio.CancelledError

            session.commit = applied
        return await save(*args, **kwargs)

    monkeypatch.setattr(run_store, "save", reply_lost)
    progress = rj.JudgeProgress()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(_tx3_judge(world, progress), _TX3_WAIT_S)

    source = await _trj_source(world)
    assert filed and source.judged == "done" and source.judged_parts
    assert progress.saved and progress.parts == len(source.judged_parts)


async def test_a_done_commit_that_applied_then_raised_answers_done_on_a_manifest_that_loads(
    world: _TrjWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 10: the connection dropped after the COMMIT applied (an Exception, no cancel)."""
    monkeypatch.setattr(rj._RjState, "committed", lambda _self, _session: None)
    save = run_store.save

    async def lost(*args: Any, **kwargs: Any) -> Any:
        if kwargs["recording"].source.judged == "done":
            session, commit = args[0], args[0].commit

            async def applied() -> None:
                await commit()
                raise ConnectionResetError("reply lost")

            session.commit = applied
        return await save(*args, **kwargs)

    monkeypatch.setattr(run_store, "save", lost)
    progress = rj.JudgeProgress()
    outcome = await asyncio.wait_for(_tx3_judge(world, progress), _TX3_WAIT_S)

    source = await _trj_source(world)
    assert not outcome.failed and source.judged == "done"
    assert (outcome.findings, outcome.parts) == (progress.findings, progress.parts)
    assert len((await _trj_manifest(world)).findings) == outcome.findings


async def test_wrote_is_the_new_artifact_so_a_rejudge_whose_commit_did_not_apply_ends_failed(
    world: _TrjWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 5, finding 3: the judge's `before_commit` listener notes what the `done` save
    WROTE; a second listener, registered after it, aborts that COMMIT. The run was `done`, so
    its old checkpoint's row exists: had `writes` noted the old id (or any existing artifact),
    the mark would leave the run `done` with counts never saved."""
    assert not (await _trj_judge(world)).failed  # `done`: an old checkpoint row exists
    old = str((await _tx4_record(world)).attrs["checkpoint_id"])
    states: list[rj._RjState] = []
    writes, save = rj._RjState.writes, run_store.save

    def noted(self: rj._RjState, entity: Any, session: Any) -> None:
        states.append(self)
        writes(self, entity, session)

    def boom(_session: Any) -> None:
        raise ConnectionResetError("the COMMIT never applied")

    async def aborted(*args: Any, **kwargs: Any) -> Any:
        if kwargs["recording"].source.judged == "done":  # after the judge's own listeners
            sa_event.listen(args[0].sync_session, "before_commit", boom, once=True)
        return await save(*args, **kwargs)

    monkeypatch.setattr(rj._RjState, "writes", noted)
    monkeypatch.setattr(run_store, "save", aborted)
    progress = rj.JudgeProgress()
    outcome = await asyncio.wait_for(_tx3_judge(world, progress), _TX3_WAIT_S)

    assert outcome.failed and (await _trj_source(world)).judged == "failed"
    assert (progress.saved, progress.findings, progress.parts) == (False, 0, 0)
    (state,) = states
    assert state.wrote is not None and state.wrote != old
    async with world.maker() as session:
        assert await session.get(Artifact, uuid.UUID(state.wrote)) is None


async def _tx4_record(world: _TrjWorld) -> Any:
    async with world.maker() as session:
        return await run_store.record(session, world.pid, world.run_id)


async def test_a_cancelled_judging_whose_drops_hang_ends_bounded_with_its_cancel(
    world: _TrjWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 4: the `done` save and the failed mark's save both stop after their bytes are
    stored; every delete hangs. The drops and the mark are bounded; the cancel is raised."""
    monkeypatch.setattr(store_saving, "_SAVE_DROP_SECONDS", 0.05)
    monkeypatch.setattr(rj, "_RJ_MARK_SECONDS", 0.5)
    reached, flags = asyncio.Event(), run_store._subject_flags

    async def hung_delete(_key: str) -> None:
        await asyncio.Event().wait()

    async def held(*args: Any, **kwargs: Any) -> Any:
        reached.set()
        await asyncio.Event().wait()  # released by the test's cancel, then by the mark's bound
        return await flags(*args, **kwargs)

    monkeypatch.setattr(world.app.state.artifact_store, "delete", hung_delete)
    monkeypatch.setattr(run_store, "_subject_flags", held)
    task = asyncio.create_task(_trj_judge(world))
    await asyncio.wait_for(reached.wait(), _TX3_WAIT_S)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, _TX3_WAIT_S)
