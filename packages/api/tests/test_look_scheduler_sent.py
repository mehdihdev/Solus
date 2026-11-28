"""SOLUSDEV-330 P7 review round 1 (findings 4, 5, 30; P7 spec 1.4 and 1.8; bench-sessions.md 16.1):
a look whose model call was SENT keeps its guard slots and is counted, whatever happens next: a
person's Stop or the tool's timeout cancelling it, or a failure while its finding is kept. A look
refused before it was sent gives its slots back and is not counted. A recorded look's build is
bounded so the whole look fits the tool's timeout. The rig is `test_look_scheduler.py`'s, with a
look caller that answers only when the test lets it (no model call)."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.livebench.looks import look_scheduler
from solus_api.livebench.looks.look_types import (
    LOOK_SESSION_CAP,
    LOOK_TIMEOUT_TOOL_S,
    LOOK_TOOL_TIMEOUT_S,
    LookRequest,
    LookResult,
    StillDecoder,
)
from solus_api.models import SolMode
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from test_look_scheduler import _TLSC_LOGGER, _tlsc_build, _tlsc_recorded, _TlscRig

_TLSS_LOOKED = LookResult("looked", "A bench.", None, 1, True)


@dataclass
class _TlssCaller:
    """The look caller: notes each call entered, answers `answer` once `open` is set."""

    answer: LookResult = _TLSS_LOOKED
    open: asyncio.Event = field(default_factory=asyncio.Event)
    entered: asyncio.Event = field(default_factory=asyncio.Event)
    calls: int = 0

    async def run_look(self, request: LookRequest, **kwargs: Any) -> LookResult:
        self.calls += 1
        self.entered.set()
        await self.open.wait()
        return self.answer


@dataclass
class _Tlss:
    rig: _TlscRig
    caller: _TlssCaller
    counted: list[tuple[uuid.UUID, uuid.UUID, str]] = field(default_factory=list)

    async def now(self, session: uuid.UUID) -> LookResult:
        rig = self.rig
        return await rig.scheduler.look_now(
            rig.project, session, asker=rig.alice_id, team_id=rig.team_id, part_id=None,
            question=None, turn=None, turn_id=None, mode=SolMode.GUIDE,
        )  # fmt: skip

    async def recorded(self, run: uuid.UUID, build: Any, after_raise: Any = None) -> LookResult:
        rig = self.rig
        return await rig.scheduler.look_recording(
            rig.project, run, asker=rig.alice_id, team_id=rig.team_id, build=build,
            after_raise=after_raise, turn=None, turn_id=None, mode=SolMode.GUIDE,
        )  # fmt: skip

    def windows(self) -> tuple[int, int]:
        """The person's and the team's hourly stamps the guards hold."""
        guards: Any = self.rig.guards
        users, teams = guards._users, guards._teams
        return len(users.get(self.rig.alice_id, ())), len(teams.get(self.rig.team_id, ()))


@pytest.fixture
async def tlss(
    client: AsyncClient,
    app: FastAPI,
    engine: AsyncEngine,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[_Tlss]:
    caller = _TlssCaller()
    rig = await _tlsc_build(client, app, engine, alice_headers, bob_headers, monkeypatch, caller)
    out = _Tlss(rig, caller)

    async def count_run_call(
        db: AsyncSession, project_id: uuid.UUID, run_id: uuid.UUID, kind: str
    ) -> None:
        out.counted.append((project_id, run_id, kind))

    monkeypatch.setattr("solus_api.livebench.runs.store.count_run_call", count_run_call)
    try:
        yield out
    finally:
        caller.open.set()
        await rig.scheduler.aclose()
        await rig.manager.aclose_all()


def _tlss_build(request: Any, gate: asyncio.Event | None = None) -> Any:
    entered = asyncio.Event()

    async def build(db: AsyncSession, decoder: StillDecoder) -> Any:
        entered.set()
        if gate is not None:
            await gate.wait()
        return request

    build.entered = entered  # type: ignore[attr-defined]
    return build


async def _tlss_cancelled(task: asyncio.Task[Any]) -> None:
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)


# ---------------------------------------------------------------------------- a live look


async def test_a_live_look_cancelled_after_its_call_was_sent_keeps_its_slots_and_is_counted(
    tlss: _Tlss,
) -> None:
    rig = tlss.rig
    session = await rig.started(rig.alice, rig.cam1)
    task = asyncio.create_task(tlss.now(session))
    await asyncio.wait_for(tlss.caller.entered.wait(), 5)
    await _tlss_cancelled(task)
    assert rig.guards.used(session) == 1 and tlss.windows() == (1, 1)
    assert rig.calls(session) == {"look": 1}
    (event,) = await rig.events("bench.look")
    assert event["outcome"] == "timed_out" and event["stills"] >= 1 and not event["raised"]
    status = rig.scheduler.status(rig.project, session)
    assert status is not None and status.in_flight is None and status.used == 1


async def test_a_live_look_whose_finding_could_not_be_kept_still_answers_the_sent_result(
    tlss: _Tlss, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    rig = tlss.rig

    async def keep_look(*args: Any, **kwargs: Any) -> uuid.UUID | None:
        raise RuntimeError("database gone")

    monkeypatch.setattr(look_scheduler, "keep_look", keep_look)
    tlss.caller.answer = LookResult("raised", "A loose cable.", None, 1, True)
    tlss.caller.open.set()
    session = await rig.started(rig.alice, rig.cam1)
    with caplog.at_level(logging.WARNING, logger=_TLSC_LOGGER):
        result = await tlss.now(session)
    assert result.outcome == "raised" and result.called and result.finding_id is None
    assert rig.guards.used(session) == 1 and tlss.windows() == (1, 1)
    assert rig.calls(session) == {"look": 1}
    (event,) = await rig.events("bench.look")
    assert event["outcome"] == "raised" and event["finding_id"] is None
    lines = [r.getMessage() for r in caplog.records if "not kept" in r.getMessage()]
    assert len(lines) == 1 and "RuntimeError" in lines[0] and "database gone" not in lines[0]


# ---------------------------------------------------------------------------- a recorded look


async def test_recorded_looks_cancelled_after_the_send_each_count_until_the_cap_refuses(
    tlss: _Tlss,
) -> None:
    rig, run = tlss.rig, uuid.uuid4()
    build = _tlss_build(_tlsc_recorded(rig, run))
    for n in range(1, LOOK_SESSION_CAP + 1):
        tlss.caller.entered = asyncio.Event()
        task = asyncio.create_task(tlss.recorded(run, build))
        await asyncio.wait_for(tlss.caller.entered.wait(), 5)
        await _tlss_cancelled(task)
        assert rig.guards.used((run, rig.alice_id)) == n and tlss.windows() == (n, n)
    assert tlss.counted == [(rig.project, run, "look")] * LOOK_SESSION_CAP
    refused = await tlss.recorded(run, build)
    assert refused.outcome == "cap_reached" and tlss.caller.calls == LOOK_SESSION_CAP
    events = await rig.events("bench.look")
    assert len(events) == LOOK_SESSION_CAP and {e["outcome"] for e in events} == {"timed_out"}


async def test_a_recorded_look_cancelled_before_its_call_gives_its_slots_back_uncounted(
    tlss: _Tlss,
) -> None:
    rig, run = tlss.rig, uuid.uuid4()
    build = _tlss_build(_tlsc_recorded(rig, run), gate=asyncio.Event())
    task = asyncio.create_task(tlss.recorded(run, build))
    await asyncio.wait_for(build.entered.wait(), 5)
    await _tlss_cancelled(task)
    assert rig.guards.used((run, rig.alice_id)) == 0 and tlss.windows() == (0, 0)
    assert tlss.counted == [] and tlss.caller.calls == 0


async def test_a_recorded_build_past_its_bound_is_failed_with_no_call_sent(
    tlss: _Tlss, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    assert look_scheduler._LSC_BUILD_S == LOOK_TOOL_TIMEOUT_S - LOOK_TIMEOUT_TOOL_S - 2
    monkeypatch.setattr(look_scheduler, "_LSC_BUILD_S", 0.05)
    rig, run = tlss.rig, uuid.uuid4()
    build = _tlss_build(_tlsc_recorded(rig, run), gate=asyncio.Event())
    with caplog.at_level(logging.WARNING, logger=_TLSC_LOGGER):
        result = await asyncio.wait_for(tlss.recorded(run, build), 5)
    assert result == LookResult("failed", None, None, 0, False)
    assert rig.guards.used((run, rig.alice_id)) == 0 and tlss.windows() == (0, 0)
    assert tlss.counted == [] and tlss.caller.calls == 0
    lines = [r.getMessage() for r in caplog.records if "build" in r.getMessage()]
    assert len(lines) == 1 and str(run) in lines[0]


async def test_a_recorded_finding_whose_filing_fails_keeps_the_result_the_finding_and_the_count(
    tlss: _Tlss, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig, run, finding = tlss.rig, uuid.uuid4(), uuid.uuid4()

    async def keep_look(*args: Any, **kwargs: Any) -> uuid.UUID | None:
        return finding

    async def after_raise(db: AsyncSession, finding_id: uuid.UUID) -> None:
        raise RuntimeError("run gone")

    monkeypatch.setattr(look_scheduler, "keep_look", keep_look)
    tlss.caller.answer = LookResult("raised", "A loose cable.", None, 1, True)
    tlss.caller.open.set()
    result = await tlss.recorded(run, _tlss_build(_tlsc_recorded(rig, run)), after_raise)
    assert result.outcome == "raised" and result.called and result.finding_id == finding
    assert rig.guards.used((run, rig.alice_id)) == 1 and tlss.windows() == (1, 1)
    assert tlss.counted == [(rig.project, run, "look")]
    (event,) = await rig.events("bench.look")
    assert event["outcome"] == "raised" and event["finding_id"] == str(finding)


# ------------------------------------- keeping and filing are not cut by a cancel (review 2, 9)


@dataclass
class _TlssGate:
    """A step that blocks until the test opens it; it notes what it was given."""

    entered: asyncio.Event = field(default_factory=asyncio.Event)
    open: asyncio.Event = field(default_factory=asyncio.Event)
    seen: list[Any] = field(default_factory=list)

    async def pass_(self, value: Any) -> Any:
        self.entered.set()
        await self.open.wait()
        self.seen.append(value)
        return value


async def _tlss_settled(rig: _TlscRig) -> None:
    """Every look's own tasks (its keep, its bookkeeping) have ended."""
    async with asyncio.timeout(5):
        while rig.scheduler._tails:
            await asyncio.sleep(0.01)


def _tlss_raising(tlss: _Tlss, monkeypatch: pytest.MonkeyPatch, keep: Any) -> uuid.UUID:
    """The model answers a concern; `keep` stands for `keep_look` (its finding: returned)."""
    finding = uuid.uuid4()

    async def keep_look(*args: Any, **kwargs: Any) -> uuid.UUID | None:
        kept: uuid.UUID | None = await keep(finding)
        return kept

    monkeypatch.setattr(look_scheduler, "keep_look", keep_look)
    tlss.caller.answer = LookResult("raised", "A loose cable.", None, 1, True)
    tlss.caller.open.set()
    return finding


async def _tlss_kept_once(rig: _TlscRig, finding: uuid.UUID) -> None:
    (event,) = await rig.events("bench.look")
    assert event["raised"] is True and event["finding_id"] == str(finding)


@pytest.mark.parametrize("cut", ["keep", "filing"])
async def test_a_recorded_look_cancelled_while_kept_is_kept_filed_counted_and_told_once(
    tlss: _Tlss, monkeypatch: pytest.MonkeyPatch, cut: str
) -> None:
    rig, run, gate = tlss.rig, uuid.uuid4(), _TlssGate()

    async def at_once(value: Any) -> Any:
        return value

    finding = _tlss_raising(tlss, monkeypatch, gate.pass_ if cut == "keep" else at_once)
    filed: list[uuid.UUID] = []

    async def after_raise(db: AsyncSession, finding_id: uuid.UUID) -> None:
        if cut == "filing":
            await gate.pass_(finding_id)
        filed.append(finding_id)

    build = _tlss_build(_tlsc_recorded(rig, run))
    task = asyncio.create_task(tlss.recorded(run, build, after_raise))
    await asyncio.wait_for(gate.entered.wait(), 5)
    await _tlss_cancelled(task)  # the cancel ends the waiting at once, the step still blocked
    assert filed == [] and tlss.counted == []
    gate.open.set()
    await _tlss_settled(rig)
    assert gate.seen == [finding] and filed == [finding]
    assert tlss.counted == [(rig.project, run, "look")]
    assert rig.guards.used((run, rig.alice_id)) == 1
    await _tlss_kept_once(rig, finding)


async def test_a_live_look_cancelled_while_kept_is_kept_counted_once_and_told_once(
    tlss: _Tlss, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig, gate = tlss.rig, _TlssGate()
    finding = _tlss_raising(tlss, monkeypatch, gate.pass_)
    session = await rig.started(rig.alice, rig.cam1)
    task = asyncio.create_task(tlss.now(session))
    await asyncio.wait_for(gate.entered.wait(), 5)
    await _tlss_cancelled(task)
    gate.open.set()
    await _tlss_settled(rig)
    assert gate.seen == [finding] and rig.calls(session) == {"look": 1}
    await _tlss_kept_once(rig, finding)


async def test_aclose_cuts_a_keep_that_hangs_past_its_bound_and_logs_the_look(
    tlss: _Tlss, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(look_scheduler, "_LSC_CLOSE_S", 0.2)
    rig, gate = tlss.rig, _TlssGate()
    _tlss_raising(tlss, monkeypatch, gate.pass_)
    session = await rig.started(rig.alice, rig.cam1)
    task = asyncio.create_task(tlss.now(session))
    await asyncio.wait_for(gate.entered.wait(), 5)
    await _tlss_cancelled(task)
    with caplog.at_level(logging.WARNING, logger=_TLSC_LOGGER):
        async with asyncio.timeout(3):  # the bound, not the hanging keep
            await rig.scheduler.aclose()
    lines = [r.getMessage() for r in caplog.records if "cut at close" in r.getMessage()]
    assert lines and all("look=" in line for line in lines)
    assert not rig.scheduler._tails
    gate.open.set()
    # a cut look writes no event (round 3, finding 3); its sent call stays on the session ledger
    assert gate.seen == [] and await rig.events("bench.look") == []
    assert rig.calls(session) == {"look": 1}


# ------------------------------------------- a session that ends while its look is in flight (10)


async def _tlss_ended(tlss: _Tlss, session: uuid.UUID) -> None:
    """The session stops; the record's next step ends it (its guard bucket forgotten)."""
    rig = tlss.rig
    await rig.manager.stop(rig.project, session)
    await rig.clock.advance(2)
    assert (rig.project, session) not in rig.scheduler._records


async def test_a_look_waiting_for_stills_when_its_session_ends_gives_its_hour_back(
    tlss: _Tlss, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig, gate, asked = tlss.rig, asyncio.Event(), asyncio.Event()

    async def ask(**kwargs: Any) -> tuple[Any, ...]:
        asked.set()
        await gate.wait()
        return ()  # the app answered nothing: no picture

    monkeypatch.setattr(rig.broker, "ask", ask)
    session = await rig.started(rig.alice, rig.cam1)
    task = asyncio.create_task(tlss.now(session))
    await asyncio.wait_for(asked.wait(), 5)
    await _tlss_ended(tlss, session)
    gate.set()
    result = await asyncio.wait_for(task, 5)
    assert result.outcome == "no_picture" and not result.called
    assert tlss.windows() == (0, 0) and session not in rig.guards._buckets


async def test_a_watch_look_cancelled_before_its_call_when_its_session_ends_gives_its_hour_back(
    tlss: _Tlss, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig, gate, building = tlss.rig, asyncio.Event(), asyncio.Event()

    async def live_look_request(*args: Any, **kwargs: Any) -> Any:
        building.set()
        await gate.wait()
        return "failed"

    monkeypatch.setattr(look_scheduler, "live_look_request", live_look_request)
    session = await rig.started(rig.alice, rig.cam1)
    watch = await rig.scheduler.start_watch(
        rig.project, session, asker=rig.alice_id, team_id=rig.team_id, part_id=None, seconds=30
    )
    assert not isinstance(watch, str)
    await rig.clock.advance(6)  # the watch's first look is admitted and builds
    await asyncio.wait_for(building.wait(), 5)
    assert tlss.windows() == (1, 1)
    await _tlss_ended(tlss, session)
    state = rig.scheduler.watch_state(rig.project, watch.watch_id, asker=rig.alice_id)
    assert state is not None and state.ended == "session_ended"
    assert tlss.windows() == (0, 0) and session not in rig.guards._buckets
    assert tlss.caller.calls == 0


async def test_a_sent_look_whose_session_ends_keeps_its_hour_and_its_bucket_goes(
    tlss: _Tlss,
) -> None:
    rig = tlss.rig
    session = await rig.started(rig.alice, rig.cam1)
    task = asyncio.create_task(tlss.now(session))
    await asyncio.wait_for(tlss.caller.entered.wait(), 5)
    await _tlss_ended(tlss, session)
    tlss.caller.open.set()
    result = await asyncio.wait_for(task, 5)
    assert result.called and tlss.windows() == (1, 1)
    assert session not in rig.guards._buckets
