"""SOLUSDEV-330 P6 review fixes to the offline judging (P6 spec 1.14; review findings 1, 2, 4, 5,
16 and 20).

The same committed sqlite fixture as `test_recording_judge.py`, edited before conversion: a
simulated-time bag (rebased onto the conversion's wall clock), a bag whose clock runs two hours
ahead of the server, and an arm that passes its limit in two long stretches. And the judging's
seams: a cancellation saves `judged: "failed"`, the evaluator reads as the system whatever scope
the task inherited, the read-back takes no project lock, and the wall bound ends at the drive."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.graph import read_scope
from solus_api.graph.findings import list_findings
from solus_api.graph.read_scope import bind_scope, resolve_scope
from solus_api.livebench.findings.window_evaluator import WindowEvaluator
from solus_api.livebench.recordings import import_types as it
from solus_api.livebench.recordings import recording_judge as rj
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.recording_types import MAX_OCCURRENCES
from solus_api.models import utcnow
from solus_api.services.solus_graph import lock_project
from sqlalchemy.ext.asyncio import AsyncEngine
from test_in_graph import _Team, _team
from test_recording_judge import (
    _TRJ_SECOND_NS,
    _trj_by_id,
    _trj_entity,
    _trj_judge,
    _trj_manifest,
    _trj_rows,
    _trj_rule,
    _trj_source,
    _trj_world,
    _TrjEdit,
    _TrjWorld,
)

_TRJF_JOINT_TOPIC = "/joint_states"
_TRJF_WAIT_S = 30.0  # every wait in this file is bounded


@pytest.fixture
async def team(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> _Team:
    return await _team(client, alice_headers, bob_headers)


@pytest.fixture
async def world(app: FastAPI, engine: AsyncEngine, team: _Team, tmp_path: Path) -> _TrjWorld:
    return await _trj_world(app, engine, team, tmp_path)


def _trjf_rebased(after_s: int, by_s: int) -> _TrjEdit:
    """Log times from 1 s after the epoch (simulated time: the child rebases them onto its wall
    clock), every message after `after_s` recorded seconds moved `by_s` seconds later."""

    def edit(con: sqlite3.Connection, first: int) -> None:
        con.execute("UPDATE messages SET timestamp = timestamp - ? + ?", (first, _TRJ_SECOND_NS))
        con.execute(
            "UPDATE messages SET timestamp = timestamp + ? WHERE timestamp > ?",
            (by_s * _TRJ_SECOND_NS, (1 + after_s) * _TRJ_SECOND_NS),
        )

    return edit


def _trjf_ahead(hours: int) -> _TrjEdit:
    """Log times starting `hours` after the server's clock now (a robot whose clock is ahead)."""

    def edit(con: sqlite3.Connection, first: int) -> None:
        start = time.time_ns() + hours * 3600 * _TRJ_SECOND_NS
        con.execute("UPDATE messages SET timestamp = timestamp - ? + ?", (first, start))

    return edit


def _trjf_two_stretches(con: sqlite3.Connection, first: int) -> None:
    """The arm's joint messages laid out again: over its 1 rad limit at 8-40 s (its own 8-12 s
    block, then seven copies 4 s apart), within it at 40-112 s (the 0-8 s block nine times), and
    over it again at 112-144 s (the over block eight times)."""
    con.execute(
        "CREATE TEMP TABLE joint AS SELECT topic_id, timestamp - ? AS at, data FROM messages "
        "WHERE topic_id = (SELECT id FROM topics WHERE name = ?)",
        (first, _TRJF_JOINT_TOPIC),
    )
    over, under = "at >= 8000000000", "at < 8000000000"
    shifts = [(over, 4 * k) for k in range(1, 8)]
    shifts += [(under, 40 + 8 * j) for j in range(9)]
    shifts += [(over, 104 + 4 * k) for k in range(8)]
    for where, by_s in shifts:
        con.execute(
            "INSERT INTO messages (topic_id, timestamp, data) "  # noqa: S608 (fixed clauses)
            f"SELECT topic_id, at + ? + ?, data FROM joint WHERE {where}",
            (first, by_s * _TRJ_SECOND_NS),
        )


# ── finding 1: the cut covers the recorded span and the judging's clock ─────────────────────


async def test_a_rebased_recording_keeps_the_occurrences_past_the_judging_s_wall_clock(
    app: FastAPI, engine: AsyncEngine, team: _Team, tmp_path: Path
) -> None:
    world = await _trj_world(app, engine, team, tmp_path, edit=_trjf_rebased(1, 480))
    assert (await _trj_source(world)).rebased
    started = run_store.summary(await _trj_entity(world)).started_at
    await _trj_judge(world)
    assert utcnow() < started + timedelta(seconds=480)  # the stretch is still ahead of now
    (frozen,) = _trj_rule(await _trj_rows(world), "sensor_frozen", world.camera)
    occurrences = _trj_by_id(await _trj_manifest(world))[frozen.id].occurrences
    assert occurrences
    for occurrence in occurrences:  # frames 20-39 at 484-488 s, a window's slack
        assert started + timedelta(seconds=482) <= occurrence.from_at
        assert occurrence.to_at <= started + timedelta(seconds=490)


async def test_a_recording_two_hours_ahead_of_the_server_keeps_its_findings(
    app: FastAPI, engine: AsyncEngine, team: _Team, tmp_path: Path
) -> None:
    world = await _trj_world(app, engine, team, tmp_path, edit=_trjf_ahead(2))
    started = run_store.summary(await _trj_entity(world)).started_at
    assert started > utcnow() + timedelta(hours=1)
    outcome = await _trj_judge(world)
    rows, manifest = await _trj_rows(world), await _trj_manifest(world)
    assert rows and outcome.findings == len(rows) >= 1
    held = _trj_by_id(manifest)
    assert set(held) == {row.id for row in rows}
    (frozen,) = _trj_rule(rows, "sensor_frozen", world.camera)
    assert held[frozen.id].occurrences
    for occurrence in held[frozen.id].occurrences:
        assert started + timedelta(seconds=3) <= occurrence.from_at
        assert occurrence.to_at <= started + timedelta(seconds=9)


# ── finding 4: occurrences are folded in during the drive ───────────────────────────────────


async def test_an_arm_over_its_limit_twice_keeps_a_mark_of_each_stretch(
    app: FastAPI, engine: AsyncEngine, team: _Team, tmp_path: Path
) -> None:
    world = await _trj_world(app, engine, team, tmp_path, edit=_trjf_two_stretches)
    started = run_store.summary(await _trj_entity(world)).started_at
    await _trj_judge(world)
    (arm,) = _trj_rule(await _trj_rows(world), "sensor_out_of_range", world.arm)
    assert len(arm.attrs["evidence"]["items"]) == 20  # the row alone holds the second only
    occurrences = _trj_by_id(await _trj_manifest(world))[arm.id].occurrences
    assert 0 < len(occurrences) <= MAX_OCCURRENCES
    first, second = (7, 41), (111, 146)  # the stretches, a window's slack
    for occurrence in occurrences:
        lo, hi = first if occurrence.to_at <= started + timedelta(seconds=first[1]) else second
        assert started + timedelta(seconds=lo) <= occurrence.from_at
        assert occurrence.to_at <= started + timedelta(seconds=hi)
    assert occurrences[0].to_at <= started + timedelta(seconds=first[1])  # the first episode
    assert occurrences[-1].from_at >= started + timedelta(seconds=135)  # the latest windows


# ── finding 2: a cancellation saves the failed mark ─────────────────────────────────────────


async def _trjf_cancelled(world: _TrjWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    """Judge with a drive that waits for ever; cancel it once the drive started."""
    started = asyncio.Event()

    async def stalled(_job: Any, _plan: Any) -> Any:
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(rj, "_rj_drive", stalled)
    task = asyncio.create_task(_trj_judge(world))
    await asyncio.wait_for(started.wait(), _TRJF_WAIT_S)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, _TRJF_WAIT_S)


async def test_a_cancelled_judging_marks_the_run_failed_and_still_cancels(
    world: _TrjWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = await _trj_manifest(world)
    assert (await _trj_source(world)).judged == "pending"
    await _trjf_cancelled(world, monkeypatch)
    assert (await _trj_source(world)).judged == "failed"
    after = await _trj_manifest(world)
    assert (after.segments, after.parts, after.findings) == (before.segments, before.parts, [])


async def test_a_failed_mark_that_does_not_save_on_a_cancel_is_logged_and_still_cancels(
    world: _TrjWorld, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def broken(*_args: Any) -> int:
        raise RuntimeError("the database is gone")

    monkeypatch.setattr(rj, "_rj_save", broken)
    with caplog.at_level(logging.WARNING, logger=rj.__name__):
        await _trjf_cancelled(world, monkeypatch)
    said = [r.getMessage() for r in caplog.records if "failed mark was not saved" in r.getMessage()]
    assert said == [
        "recording judging: the failed mark was not saved:"
        f" project={world.pid} run={world.run_id} error=RuntimeError"
    ]
    assert (await _trj_source(world)).judged == "pending"


# ── finding 5: the evaluator reads as the system ────────────────────────────────────────────


async def test_a_judging_from_a_task_bound_to_a_member_s_scope_still_reads_as_the_system(
    world: _TrjWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    viewers: list[uuid.UUID | None] = []
    original = WindowEvaluator.tick

    async def seen(self: WindowEvaluator, view: Any) -> list[uuid.UUID]:
        viewers.append(read_scope.current_scope(world.pid).viewer_id)
        return await original(self, view)

    monkeypatch.setattr(WindowEvaluator, "tick", seen)
    bob = uuid.UUID(world.team.bob["id"])
    async with world.maker() as session:
        bobs = await resolve_scope(session, world.pid, bob)
    assert bobs.viewer_id == bob
    with bind_scope(bobs):
        outcome = await _trj_judge(world)
        assert read_scope.current_scope(world.pid).viewer_id == bob
    assert viewers and set(viewers) == {None}
    rows = await _trj_rows(world)
    assert not outcome.failed and outcome.findings == len(rows) >= 3


# ── finding 16: the read-back takes no project lock ─────────────────────────────────────────


async def test_the_findings_are_read_back_before_the_project_lock_is_taken(
    world: _TrjWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    lock, listed = lock_project, list_findings

    async def locking(*args: Any, **kwargs: Any) -> Any:
        calls.append("lock")
        return await lock(*args, **kwargs)

    async def listing(*args: Any, **kwargs: Any) -> Any:
        calls.append("list")
        return await listed(*args, **kwargs)

    monkeypatch.setattr(rj, "lock_project", locking)
    monkeypatch.setattr(rj, "list_findings", listing)
    outcome = await _trj_judge(world)
    assert calls.count("lock") == 1 and "list" in calls
    assert calls[-1] == "lock"  # every read of the run's findings came before it
    rows = await _trj_rows(world)
    assert outcome.findings == len(rows) >= 3
    assert set(_trj_by_id(await _trj_manifest(world))) == {row.id for row in rows}
    assert (await _trj_source(world)).judged == "done"


# ── finding 20: the wall bound ends with the drive ──────────────────────────────────────────


async def test_a_final_save_that_ends_past_the_wall_bound_still_saves_done(
    app: FastAPI, engine: AsyncEngine, team: _Team, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    world = await _trj_world(app, engine, team, tmp_path, mapped=False)
    monkeypatch.setattr(it, "JUDGE_WALL_SECONDS", 1)
    saves: list[str] = []
    save = run_store.save

    async def slow(*args: Any, **kwargs: Any) -> Any:
        saves.append(kwargs["recording"].source.judged)
        await asyncio.sleep(1.5)  # past the bound, inside the save
        return await save(*args, **kwargs)

    monkeypatch.setattr(run_store, "save", slow)
    outcome = await _trj_judge(world)
    assert not outcome.failed and saves == ["done"]
    assert (await _trj_source(world)).judged == "done"
