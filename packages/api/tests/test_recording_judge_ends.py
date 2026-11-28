"""SOLUSDEV-330 P6 review round 2: how the offline judging ends (P6 spec 1.14).

A cancellation that lands once the `done` save committed (while the old manifest's bytes are
deleted) leaves the run `done`; the failed mark's save is bounded, so a cancellation and a
failure always end; the judge says when its own bound fired; and the cut keeps every row raised
after the run was filed, whichever judging raised it. Every wait is bounded and every block is an
event the test controls."""

from __future__ import annotations

import asyncio
import logging
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.livebench.recordings import import_types as it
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
from test_recording_judge_fixes import _trjf_ahead

_TRJE_WAIT_S = 30.0  # every wait in this file is bounded


@pytest.fixture
async def team(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> _Team:
    return await _team(client, alice_headers, bob_headers)


@pytest.fixture
async def world(app: FastAPI, engine: AsyncEngine, team: _Team, tmp_path: Path) -> _TrjWorld:
    return await _trj_world(app, engine, team, tmp_path)


# ── findings 17, 18 and 19: a cancellation after the `done` save committed ──────────────────


async def test_a_cancel_while_the_old_manifest_is_deleted_leaves_the_run_done(
    world: _TrjWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The `done` save commits, then deletes the filed manifest's bytes: a cancellation there
    is raised, and the run keeps `done` with its findings; no failed mark is saved."""
    artifacts = world.app.state.artifact_store
    old = str((await _trj_entity(world)).attrs["checkpoint_id"])
    real_delete, reached = artifacts.delete, asyncio.Event()

    async def delete(key: str) -> None:
        if key == old:
            reached.set()
            await asyncio.Event().wait()
        await real_delete(key)

    monkeypatch.setattr(artifacts, "delete", delete)
    saves: list[str] = []
    save = run_store.save

    async def counted(*args: Any, **kwargs: Any) -> Any:
        saves.append(kwargs["recording"].source.judged)
        return await save(*args, **kwargs)

    monkeypatch.setattr(run_store, "save", counted)
    task = asyncio.create_task(_trj_judge(world))
    await asyncio.wait_for(reached.wait(), _TRJE_WAIT_S)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, _TRJE_WAIT_S)
    assert saves == ["done"]
    assert (await _trj_source(world)).judged == "done"
    rows = await _trj_rows(world)
    assert rows and set(_trj_by_id(await _trj_manifest(world))) == {row.id for row in rows}


async def test_a_cancel_before_the_done_save_commits_still_marks_the_run_failed(
    world: _TrjWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The flag is set by the commit itself: a cancellation inside the `done` save before it
    commits leaves no `done`, and the failed mark is saved."""
    reached = asyncio.Event()
    save = run_store.save

    async def held(*args: Any, **kwargs: Any) -> Any:
        if kwargs["recording"].source.judged == "done":
            reached.set()
            await asyncio.Event().wait()
        return await save(*args, **kwargs)

    monkeypatch.setattr(run_store, "save", held)
    task = asyncio.create_task(_trj_judge(world))
    await asyncio.wait_for(reached.wait(), _TRJE_WAIT_S)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, _TRJE_WAIT_S)
    assert (await _trj_source(world)).judged == "failed"
    assert uuid.UUID(str((await _trj_entity(world)).attrs["checkpoint_id"]))


# ── findings 6 and 7: the failed mark's save is bounded ─────────────────────────────────────

_TRJE_MARK_S = 1.0  # the mark's bound, patched small (room for its reads before its save)
_TRJE_ENDS_S = 10.0  # a judging whose mark is bounded ends well inside this


def _trje_hung_saves(monkeypatch: pytest.MonkeyPatch) -> tuple[list[str], asyncio.Event]:
    """Every judging save (`done` or `failed`) hangs for ever; the saves begun, and an event
    set when the first begins."""
    begun, reached = list[str](), asyncio.Event()

    async def hung(*_args: Any, **kwargs: Any) -> None:
        begun.append(kwargs["recording"].source.judged)
        reached.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(rj, "_RJ_MARK_SECONDS", _TRJE_MARK_S)
    monkeypatch.setattr(run_store, "save", hung)
    return begun, reached


def _trje_given_up(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The failed mark's give-up lines, as their messages (ids and the error in the message)."""
    words = "recording judging: the failed mark was not saved: project="
    said = [r.getMessage() for r in caplog.records if r.getMessage().startswith(words)]
    return [line for line in said if line.endswith(" error=TimeoutError")]


async def test_a_cancel_during_a_hung_done_save_gives_the_hung_mark_up_and_still_cancels(
    world: _TrjWorld, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The runner's backstop cancels a judging whose `done` save hangs: the failed mark's save
    hangs the same way, is given up at its bound (logged), and the cancellation is raised."""
    begun, reached = _trje_hung_saves(monkeypatch)
    task = asyncio.create_task(_trj_judge(world))
    await asyncio.wait_for(reached.wait(), _TRJE_WAIT_S)
    with caplog.at_level(logging.WARNING, logger=rj.__name__):
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(asyncio.shield(task), _TRJE_ENDS_S)
    assert task.cancelled() and begun == ["done", "failed"]
    assert len(_trje_given_up(caplog)) == 1


async def test_a_failed_judging_whose_mark_hangs_still_answers_failed(
    world: _TrjWorld, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def broken(_job: Any, _plan: Any) -> Any:
        raise RuntimeError("the evaluator broke")

    monkeypatch.setattr(rj, "_rj_drive", broken)
    begun, _reached = _trje_hung_saves(monkeypatch)
    with caplog.at_level(logging.WARNING, logger=rj.__name__):
        outcome = await asyncio.wait_for(_trj_judge(world), _TRJE_ENDS_S)
    assert outcome.failed and begun == ["failed"]
    assert len(_trje_given_up(caplog)) == 1


async def test_a_cancel_during_a_failed_judging_s_mark_still_saves_the_mark(
    world: _TrjWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A shutdown lands while a judging that failed saves its mark: the cancellation is raised
    and the mark (shielded, bounded) still saves `failed`."""

    async def broken(_job: Any, _plan: Any) -> Any:
        raise RuntimeError("the evaluator broke")

    reached, gate, save = asyncio.Event(), asyncio.Event(), run_store.save

    async def held(*args: Any, **kwargs: Any) -> Any:
        reached.set()
        await gate.wait()
        return await save(*args, **kwargs)

    monkeypatch.setattr(rj, "_rj_drive", broken)
    monkeypatch.setattr(run_store, "save", held)
    task = asyncio.create_task(_trj_judge(world))
    await asyncio.wait_for(reached.wait(), _TRJE_WAIT_S)
    task.cancel()
    gate.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, _TRJE_WAIT_S)
    async with asyncio.timeout(_TRJE_WAIT_S):
        while (await _trj_source(world)).judged != "failed":
            await asyncio.sleep(0.02)


# ── findings 13 and 14: the judge says when its own bound fired ─────────────────────────────


@pytest.mark.parametrize(
    ("ends_by", "timed_out"), [("bound", True), ("timeout_error", False), ("error", False)]
)
async def test_only_the_judge_s_own_bound_answers_timed_out(
    world: _TrjWorld, monkeypatch: pytest.MonkeyPatch, ends_by: str, timed_out: bool
) -> None:
    """The bound (patched small) firing on a drive that waits for ever is `timed_out`; a drive
    that raises, a TimeoutError of its own included, is not."""
    monkeypatch.setattr(it, "JUDGE_WALL_SECONDS", 0.5)

    async def ends(_job: Any, _plan: Any) -> Any:
        if ends_by == "bound":
            await asyncio.Event().wait()
        raise TimeoutError if ends_by == "timeout_error" else RuntimeError("the evaluator broke")

    monkeypatch.setattr(rj, "_rj_drive", ends)
    outcome = await asyncio.wait_for(_trj_judge(world), _TRJE_WAIT_S)
    assert outcome == rj.JudgeOutcome(findings=0, parts=0, failed=True, timed_out=timed_out)
    assert (await _trj_source(world)).judged == "failed"


async def test_a_judging_that_ends_well_is_not_timed_out(world: _TrjWorld) -> None:
    outcome = await asyncio.wait_for(_trj_judge(world), _TRJE_WAIT_S)
    assert not outcome.failed and not outcome.timed_out


# ── finding 16: every pass counts the same rows ─────────────────────────────────────────────


async def test_a_rejudge_of_one_part_of_a_recording_ahead_of_the_server_counts_every_row(
    app: FastAPI, engine: AsyncEngine, team: _Team, tmp_path: Path
) -> None:
    """Two hours ahead of the server: the first judging raises the camera's and the arm's rows;
    a later judging of the arm alone still counts the camera's (raised after the filing), so
    the run's count does not depend on when it was judged again."""
    world = await _trj_world(app, engine, team, tmp_path, edit=_trjf_ahead(2))
    first = await _trj_judge(world)
    rows = await _trj_rows(world)
    assert {row.attrs["subjects"][0] for row in rows} >= {str(world.camera), str(world.arm)}
    again = await _trj_judge(world, [world.arm])
    assert not again.failed and again.findings == first.findings == len(rows)
    assert len((await _trj_manifest(world)).findings) == len(rows)
