"""SOLUSDEV-330 P7-09 (P7 spec 1.8): the scheduler under a flood, bounded by its guards.

A storm of warnings makes at most one look every 5 s and never two at once; the per-session cap
ends scheduled looks with one note; a 429 and a 402 pause them and are said once; three timeouts
open the breaker and are counted (sent, usage unknown); a look's own finding never triggers a
look; a look inside a turn whose budget counts its calls is not counted again. A fake look
caller: no model is reached.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.agent.modes import ActionMode
from solus_api.agent.turn_budget import TurnBudget
from solus_api.agent.turn_context import PerceptionTurn
from solus_api.agent.turn_limits import turn_limits
from solus_api.graph import kinds
from solus_api.livebench.looks.look_types import LookConcern, LookRequest, LookResult
from solus_api.models import GraphEntity, SolMode
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine
from test_look_scheduler import (
    _tlsc_build,
    _tlsc_eventually,
    _tlsc_finding,
    _tlsc_hook,
    _tlsc_quiet,
    _tlsc_recorded,
    _TlscBuild,
    _TlscRig,
)

_TLSF_LOOKED = LookResult("looked", "The arm rests.", None, 3, True)


@dataclass
class _TlsfCaller:
    """The look function: answers the next scripted result (then `looked`), counting how many
    looks run at once."""

    results: list[LookResult] = field(default_factory=list)
    requests: list[LookRequest] = field(default_factory=list)
    running: int = 0
    most: int = 0

    async def run_look(
        self,
        request: LookRequest,
        *,
        turn: PerceptionTurn | None,
        turn_id: uuid.UUID | None,
        mode: SolMode,
        timeout_s: float,
        look_id: uuid.UUID | None = None,
    ) -> LookResult:
        self.requests.append(request)
        self.running += 1
        self.most = max(self.most, self.running)
        try:
            await asyncio.sleep(0.01)
            return self.results.pop(0) if self.results else _TLSF_LOOKED
        finally:
            self.running -= 1


@dataclass
class _TlsfRig:
    rig: _TlscRig
    caller: _TlsfCaller


@pytest.fixture
async def tlsf(
    client: AsyncClient,
    app: FastAPI,
    engine: AsyncEngine,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[_TlsfRig]:
    caller = _TlsfCaller()
    rig = await _tlsc_build(client, app, engine, alice_headers, bob_headers, monkeypatch, caller)
    try:
        yield _TlsfRig(rig, caller)
    finally:
        await rig.scheduler.aclose()
        await rig.manager.aclose_all()


async def _tlsf_cadence(rig: _TlscRig) -> uuid.UUID:
    session = await rig.started(rig.alice, rig.cam1)
    assert rig.scheduler.set_test_running(rig.project, session, True)
    return session


async def test_a_storm_of_warnings_makes_at_most_two_looks_in_ten_seconds(tlsf: _TlsfRig) -> None:
    rig = tlsf.rig
    session = await rig.started(rig.alice, rig.cam1)
    hook = _tlsc_hook(rig, session)
    ids: list[uuid.UUID] = []
    async with rig.maker() as db:
        for _ in range(500):
            row = GraphEntity(
                project_id=rig.project, kind=kinds.FINDING, domain="electrical", origin="system",
                name="finding",
                attrs={
                    "rule_id": "stream_gap", "severity": "warning", "status": "open",
                    "source": "observer", "subjects": [str(rig.encoder)], "evidence": {},
                    "last_seen": rig.clock.utc().isoformat(),
                },
            )  # fmt: skip
            db.add(row)
            await db.flush()
            ids.append(row.id)
        await db.commit()
    for second in range(10):
        for index in range(50):
            await hook(rig.robot, [ids[second * 50 + index]])
        await rig.clock.advance(0.99 if second == 9 else 1.0)
    await _tlsc_quiet(rig)
    end = rig.clock.utc()
    within = [r for r in tlsf.caller.requests if r.moment < end]
    assert 1 <= len(within) <= 2 and tlsf.caller.most == 1
    await rig.clock.advance(10)
    assert tlsf.caller.most == 1
    assert rig.calls(session) == {"look": len(tlsf.caller.requests)}


async def test_the_forty_first_trigger_is_refused_with_one_note(tlsf: _TlsfRig) -> None:
    rig = tlsf.rig
    session = await _tlsf_cadence(rig)
    await rig.clock.advance(41 * 5 + 10, step=1.0)
    assert len(tlsf.caller.requests) == 40 and rig.calls(session) == {"look": 40}
    assert await rig.events("bench.look_skipped") == [
        {"session_id": str(session), "reason": "cap_reached"}
    ]
    (exceeded,) = await rig.events("rate_limit.exceeded")
    assert exceeded["budget"] == "bench_look_session"
    status = rig.scheduler.status(rig.project, session)
    assert status is not None and status.note == "cap_reached" and status.used == 40


async def test_a_429_pauses_the_cadence_for_its_retry(tlsf: _TlsfRig) -> None:
    rig = tlsf.rig
    tlsf.caller.results.append(LookResult("rate_limited", None, None, 3, False, retry_after_s=20))
    session = await _tlsf_cadence(rig)
    await rig.clock.advance(26)
    moments = [(r.moment - rig.clock.utc()).total_seconds() for r in tlsf.caller.requests]
    assert moments == [-21.0, -1.0]  # at 5 s, then at 25 s once the 20 s pause ran out
    assert rig.calls(session) == {"look": 1}  # the 429 sent nothing
    assert await rig.events("bench.look_skipped") == [
        {"session_id": str(session), "reason": "rate_limited"}
    ]


async def test_a_402_pauses_five_minutes_and_is_said_once(tlsf: _TlsfRig) -> None:
    rig = tlsf.rig
    tlsf.caller.results.append(LookResult("budget", None, None, 3, False))
    session = await _tlsf_cadence(rig)
    await rig.clock.advance(120, step=1.0)
    assert len(tlsf.caller.requests) == 1 and rig.calls(session) == {}
    assert await rig.events("bench.look_skipped") == [
        {"session_id": str(session), "reason": "budget"}
    ]
    await rig.clock.advance(190, step=1.0)
    assert len(tlsf.caller.requests) > 1


async def test_three_timeouts_open_the_breaker_and_are_counted(tlsf: _TlsfRig) -> None:
    rig = tlsf.rig
    timed_out = LookResult("timed_out", None, None, 3, True)
    tlsf.caller.results.extend([timed_out] * 3)
    session = await _tlsf_cadence(rig)
    await rig.clock.advance(40, step=1.0)
    assert len(tlsf.caller.requests) == 3 and rig.calls(session) == {"look": 3}
    assert await rig.events("bench.look_skipped") == [
        {"session_id": str(session), "reason": "breaker"}
    ]


async def test_a_looks_own_finding_fed_back_makes_no_look(tlsf: _TlsfRig) -> None:
    rig = tlsf.rig
    session = await rig.started(rig.alice, rig.cam1)
    concern = LookConcern(part="P1", what="The cable is loose.")
    tlsf.caller.results.append(LookResult("raised", "A loose cable.", concern, 3, True))
    result = await rig.scheduler.look_now(
        rig.project, session, asker=rig.alice_id, team_id=rig.team_id, part_id=None,
        question=None, turn=None, turn_id=None, mode=SolMode.GUIDE,
    )  # fmt: skip
    assert result.outcome == "raised"
    async with rig.maker() as db:
        ids = list(
            await db.scalars(
                select(GraphEntity.id).where(
                    GraphEntity.project_id == rig.project,
                    GraphEntity.kind == kinds.FINDING,
                    GraphEntity.attrs["rule_id"].astext == "sol_look",
                )
            )
        )
    assert len(ids) == 1
    await rig.clock.advance(6)
    await _tlsc_hook(rig, session)(rig.robot, ids)
    await _tlsc_quiet(rig)
    await rig.clock.advance(6)
    assert len(tlsf.caller.requests) == 1
    observer = await _tlsc_finding(rig)
    await _tlsc_hook(rig, session)(rig.robot, [observer])
    await _tlsc_eventually(lambda: len(tlsf.caller.requests) == 2)


def _tlsf_turn(*, counted: bool) -> PerceptionTurn:
    noted: list[int] = []
    limits = replace(turn_limits(ActionMode.DO), max_model_calls=6)
    budget = TurnBudget(limits, on_call=(lambda: noted.append(1)) if counted else None)
    return PerceptionTurn(budget)


@pytest.mark.parametrize(("counted", "looks"), [(True, 0), (False, 1)])
async def test_a_look_in_a_turn_that_counts_its_calls_is_not_counted_again(
    tlsf: _TlsfRig, counted: bool, looks: int
) -> None:
    rig = tlsf.rig
    session = await rig.started(rig.alice, rig.cam1)
    result = await rig.scheduler.look_now(
        rig.project, session, asker=rig.alice_id, team_id=rig.team_id, part_id=None,
        question="Is the cable clear?", turn=_tlsf_turn(counted=counted), turn_id=uuid.uuid4(),
        mode=SolMode.EXPERT,
    )  # fmt: skip
    assert result.outcome == "looked"
    assert rig.calls(session).get("look", 0) == looks
    assert tlsf.caller.requests[0].question == "Is the cable clear?"
    assert tlsf.caller.requests[0].moment == rig.clock.utc() - timedelta(seconds=0)


@pytest.mark.parametrize(("counted", "looks"), [(True, 0), (False, 1)])
async def test_a_recorded_look_in_a_turn_that_counts_its_calls_is_not_counted_again(
    tlsf: _TlsfRig, monkeypatch: pytest.MonkeyPatch, counted: bool, looks: int
) -> None:
    rig, run = tlsf.rig, uuid.uuid4()
    noted: list[str] = []

    async def count_run_call(db: Any, project_id: uuid.UUID, run_id: uuid.UUID, kind: str) -> None:
        noted.append(kind)

    monkeypatch.setattr("solus_api.livebench.runs.store.count_run_call", count_run_call)
    result = await rig.scheduler.look_recording(
        rig.project, run, asker=rig.alice_id, team_id=rig.team_id,
        build=_TlscBuild(_tlsc_recorded(rig, run)), after_raise=None,
        turn=_tlsf_turn(counted=counted), turn_id=uuid.uuid4(), mode=SolMode.EXPERT,
    )  # fmt: skip
    assert result.outcome == "looked" and result.called
    assert noted == ["look"] * looks
    assert rig.guards.used((run, rig.alice_id)) == 1 and len(tlsf.caller.requests) == 1
