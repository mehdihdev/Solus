"""SOLUSDEV-330 P1: a whole-attrs write on a run record reads that record under its row lock
(docs/api/bench-runs.md, "Model calls on a run": the count is kept by every later save). A
count made by narrate, or a pin, on a run that a baseline unmarks or a pin marks is never lost.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Coroutine
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.graph import kinds
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.baseline_setting import apply_baseline
from solus_api.models import GraphEntity
from solus_api.services.solus_graph import lock_project
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_baseline_setting import (
    _bls_entity,
    _bls_fresh,
    _bls_part_subject,
    _bls_plan,
    _bls_recorded,
    _bls_team,
    _bls_values,
)
from test_hardware_router import _hw_project
from test_sim_runs import _pin_url, _run_row

#: How long the second writer is left blocked before the row lock it waits on is released.
_RL_WAIT_S = 0.3


async def _rl_waits_then_finishes[T](other: AsyncSession, write: Coroutine[Any, Any, T]) -> T:
    """Start `write` while `other` holds a row lock, let it reach that lock, then commit `other`
    and answer what `write` answered."""
    task = asyncio.ensure_future(write)
    done, _ = await asyncio.wait({task}, timeout=_RL_WAIT_S)
    assert not done, "the write did not wait for the row lock"
    await other.commit()
    return await task


async def _rl_two_runs(
    client: AsyncClient, app: FastAPI, db: AsyncSession, headers: dict[str, str]
) -> tuple[Any, uuid.UUID, uuid.UUID]:
    """A lone part with a marked baseline run and a newer stopped run that has a band."""
    team = await _bls_team(client, db, headers)
    part = await _bls_entity(db, team.project, "lone board", kinds.PART)
    older = await _bls_recorded(db, app, team, _bls_part_subject(part.id), {}, marked=True)
    channels = {"a0": (["V"], _bls_values(25))}
    newer = await _bls_recorded(
        db, app, team, _bls_part_subject(part.id), {part.id: ("usb:L", channels)}
    )
    return team, older.id, newer.id


@pytest.mark.asyncio
async def test_a_call_counted_on_the_previous_baseline_while_a_new_one_is_applied_is_kept(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    engine: AsyncEngine,
    alice_headers: dict[str, str],
) -> None:
    team, older, newer = await _rl_two_runs(client, app, db, alice_headers)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as first, maker() as other:
        plan = await _bls_plan(first, app, team.project, team.user.id, newer)
        assert plan.replaces == (older,)
        await run_store.count_run_call(other, team.project, older, "summary")  # row lock held

        write = apply_baseline(first, team.project, team.user, team.team, plan)
        await _rl_waits_then_finishes(other, write)
        await first.commit()

    previous = await _bls_fresh(db, older)
    assert previous.attrs["model_calls"] == {"summary": 1}
    assert "baseline" not in previous.attrs
    assert (await _bls_fresh(db, newer)).attrs["baseline"] is True


@pytest.mark.asyncio
async def test_a_pin_of_the_previous_baseline_between_plan_and_apply_is_kept(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    engine: AsyncEngine,
    alice_headers: dict[str, str],
) -> None:
    team, older, newer = await _rl_two_runs(client, app, db, alice_headers)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as first, maker() as other:
        plan = await _bls_plan(first, app, team.project, team.user.id, newer)
        held = await first.get(GraphEntity, older)  # the session still holds the old row
        assert held is not None and "pinned" not in held.attrs
        await lock_project(other, team.project)
        pinned = await run_store.record(other, team.project, older, lock=True)
        pinned.attrs = {**pinned.attrs, "pinned": True}
        await other.commit()

        await apply_baseline(first, team.project, team.user, team.team, plan)
        await first.commit()

    previous = await _bls_fresh(db, older)
    assert previous.attrs.get("pinned") is True
    assert "baseline" not in previous.attrs


@pytest.mark.asyncio
async def test_pin_keeps_a_model_call_counted_while_it_waits(
    client: AsyncClient, db: AsyncSession, engine: AsyncEngine, alice_headers: dict[str, str]
) -> None:
    project, _ = await _hw_project(client, alice_headers)
    run = _run_row(project)
    db.add(run)
    await db.commit()
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as other:
        await run_store.count_run_call(other, uuid.UUID(project), run.id, "summary")

        pinned = await _rl_waits_then_finishes(
            other, client.post(_pin_url(project, run), headers=alice_headers)
        )

    assert pinned.status_code == 200, pinned.text
    stored = await _bls_fresh(db, run.id)
    assert stored.attrs["pinned"] is True
    assert stored.attrs["model_calls"] == {"summary": 1}
