"""SOLUSDEV-330 P7 review round 3 (findings 1, 2, 4; bench-sessions.md 16.6): the scheduler's
shutdown. A keep cut at close ends a tool caller that was never cancelled with no finding, not
with a CancelledError (the never-raises tool seam); a real cancel of the caller still propagates.
Close waits, up to its bound, for bookkeeping that starts during the wait, and refuses a recorded
look asked once it began. A recorded look whose keep absorbed the cut is not filed past it. The
rig is `test_look_scheduler_sent.py`'s (no model call)."""

from __future__ import annotations

import asyncio
import uuid
from contextlib import suppress
from typing import Any

import pytest
from solus_api.livebench.looks import look_sched_record, look_scheduler
from solus_api.livebench.looks.look_types import LookResult
from sqlalchemy.ext.asyncio import AsyncSession
from test_look_scheduler import _tlsc_recorded
from test_look_scheduler_sent import _Tlss, _tlss_build, _tlss_raising, _TlssGate
from test_look_scheduler_sent import tlss as _ts3_rig  # noqa: F401  (registers the rig fixture)

_TS3_BOUND = 0.05  # the close bound these tests patch in


@pytest.fixture
def ts3(request: pytest.FixtureRequest) -> _Tlss:
    rig: _Tlss = request.getfixturevalue("_ts3_rig")
    return rig


async def _ts3_turns(n: int = 20) -> None:
    """Lets every ready task take its next steps (no real time passes)."""
    for _ in range(n):
        await asyncio.sleep(0)


async def _ts3_live_in_keep(rigged: _Tlss, monkeypatch: pytest.MonkeyPatch) -> Any:
    """A tool's live look, as a plain task, parked in its keep (the gate shut)."""
    rig, gate = rigged.rig, _TlssGate()
    finding = _tlss_raising(rigged, monkeypatch, gate.pass_)
    session = await rig.started(rig.alice, rig.cam1)
    task = asyncio.create_task(rigged.now(session))
    await asyncio.wait_for(gate.entered.wait(), 5)
    return task, gate, finding, session


# ------------------------------------------------------------------- finding 1: the cut keep


async def test_a_keep_cut_at_close_ends_an_uncancelled_tool_look_with_no_finding(
    ts3: _Tlss, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(look_scheduler, "_LSC_CLOSE_S", _TS3_BOUND)
    task, gate, _, session = await _ts3_live_in_keep(ts3, monkeypatch)
    async with asyncio.timeout(3):
        await ts3.rig.scheduler.aclose()
        result = await task  # no CancelledError: nobody cancelled the tool's turn
    assert result.outcome == "raised" and result.finding_id is None
    assert gate.seen == [] and await ts3.rig.events("bench.look") == []
    assert ts3.rig.calls(session) == {"look": 1}  # it was sent: 1.4's rule


async def test_a_cancel_of_the_tool_caller_before_close_cuts_its_keep_still_propagates(
    ts3: _Tlss, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(look_scheduler, "_LSC_CLOSE_S", _TS3_BOUND)
    task, _, _, _ = await _ts3_live_in_keep(ts3, monkeypatch)
    task.cancel()
    async with asyncio.timeout(3):
        await ts3.rig.scheduler.aclose()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert await ts3.rig.events("bench.look") == []


# ------------------- P7 review round 4 (findings 1, 3): the cancel and the cut in the same step


def _ts4_spy(monkeypatch: pytest.MonkeyPatch) -> list[tuple[bool, int, bool]]:
    """Notes, per call of the scheduler's guard: the keep cut, its caller's cancels, the answer."""
    seen: list[tuple[bool, int, bool]] = []
    guard = look_sched_record.lss_keep_cut

    def spy(keep: asyncio.Future[Any]) -> bool:
        task, answer = asyncio.current_task(), guard(keep)
        seen.append((keep.cancelled(), -1 if task is None else task.cancelling(), answer))
        return answer

    monkeypatch.setattr(look_scheduler, "lss_keep_cut", spy)
    return seen


async def test_a_cancel_of_the_tool_caller_in_the_same_step_as_the_cut_still_propagates(
    ts3: _Tlss, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(look_scheduler, "_LSC_CLOSE_S", 0.0)  # close cuts at once
    seen = _ts4_spy(monkeypatch)
    task, gate, _, _ = await _ts3_live_in_keep(ts3, monkeypatch)
    (keep,) = ts3.rig.scheduler._tails
    keep.add_done_callback(lambda _: task.cancel())  # the caller's cancel lands with the cut
    async with asyncio.timeout(3):
        await ts3.rig.scheduler.aclose()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert seen == [(True, 1, False)]  # the handler saw the keep cut AND its caller cancelled
    assert gate.seen == [] and await ts3.rig.events("bench.look") == []


async def _ts4_answer(keep: asyncio.Future[Any], cancelled_once: bool) -> bool:
    """`lss_keep_cut(keep)` asked inside a fresh task, cancelled once first if asked."""

    async def probe() -> bool:
        if cancelled_once:
            task = asyncio.current_task()
            assert task is not None
            task.cancel()
            with suppress(asyncio.CancelledError):
                await asyncio.sleep(0)
            assert task.cancelling() == 1
        return look_sched_record.lss_keep_cut(keep)

    return await asyncio.wait_for(asyncio.create_task(probe()), 5)


async def _ts4_future(state: str) -> asyncio.Future[Any]:
    future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    if state == "cancelled":
        future.cancel()
    elif state == "finished":
        future.set_result(None)
    return future


@pytest.mark.parametrize(
    ("state", "cancelled_once", "expected"),
    [
        ("cancelled", True, False),  # a real cancel of the caller is raised again
        ("cancelled", False, True),  # the shutdown's cut, nobody cancelled the caller
        ("finished", True, False),
        ("finished", False, False),
        ("pending", False, False),
    ],
)
async def test_lss_keep_cut_answers_true_only_for_a_cut_keep_of_an_uncancelled_caller(
    state: str, cancelled_once: bool, expected: bool
) -> None:
    keep = await _ts4_future(state)
    assert await _ts4_answer(keep, cancelled_once) is expected
    keep.cancel()  # nothing left pending


# ------------------------------------------- finding 2: bookkeeping that starts during the wait


async def test_close_waits_for_a_look_s_bookkeeping_that_starts_during_its_wait(
    ts3: _Tlss, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = ts3.rig
    emitting, emit_open = asyncio.Event(), asyncio.Event()
    real_emit = rig.scheduler._emit

    async def slow_emit(*args: Any) -> None:
        emitting.set()
        await emit_open.wait()
        await real_emit(*args)

    monkeypatch.setattr(rig.scheduler, "_emit", slow_emit)
    task, gate, finding, _ = await _ts3_live_in_keep(ts3, monkeypatch)
    closing = asyncio.create_task(rig.scheduler.aclose())
    await _ts3_turns()
    gate.open.set()  # the keep ends inside close's wait; the bookkeeping starts only now
    await asyncio.wait_for(emitting.wait(), 5)
    await _ts3_turns()
    assert not closing.done()  # close waits for the bookkeeping, not only the keep
    emit_open.set()
    async with asyncio.timeout(5):
        await closing
        result = await task
    assert result.finding_id == finding
    (event,) = await rig.events("bench.look")
    assert event["finding_id"] == str(finding)


async def test_a_recorded_look_asked_once_close_began_is_refused_and_sends_nothing(
    ts3: _Tlss,
) -> None:
    rig, run = ts3.rig, uuid.uuid4()
    ts3.caller.open.set()
    await rig.scheduler.aclose()
    build = _tlss_build(_tlsc_recorded(rig, run))
    result = await asyncio.wait_for(ts3.recorded(run, build), 5)
    assert result.outcome == "unavailable" and not result.called
    assert not build.entered.is_set() and ts3.caller.calls == 0
    assert rig.guards.used((run, rig.alice_id)) == 0 and ts3.windows() == (0, 0)
    assert not rig.scheduler._tails and await rig.events("bench.look") == []


# ------------------------------------------- finding 4: a keep that absorbs the cut is not filed


async def test_a_recorded_keep_that_absorbs_the_cut_is_not_filed_past_the_bound(
    ts3: _Tlss, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(look_scheduler, "_LSC_CLOSE_S", _TS3_BOUND)
    rig, run, finding = ts3.rig, uuid.uuid4(), uuid.uuid4()
    tidying, drop_open = asyncio.Event(), asyncio.Event()

    async def keep_look(*args: Any, **kwargs: Any) -> uuid.UUID:
        """Committed, then its tidy's slow delete absorbs a cancel (as `_le_tidy` does)."""
        tidying.set()
        try:
            await drop_open.wait()
        except asyncio.CancelledError:
            pass
        return finding

    filed: list[uuid.UUID] = []

    async def after_raise(db: AsyncSession, finding_id: uuid.UUID) -> None:
        filed.append(finding_id)

    monkeypatch.setattr(look_scheduler, "keep_look", keep_look)
    ts3.caller.answer = LookResult("raised", "A loose cable.", None, 1, True)
    ts3.caller.open.set()
    build = _tlss_build(_tlsc_recorded(rig, run))
    task = asyncio.create_task(ts3.recorded(run, build, after_raise))
    await asyncio.wait_for(tidying.wait(), 5)
    async with asyncio.timeout(3):
        await rig.scheduler.aclose()
        await asyncio.wait({task})
    assert filed == [] and ts3.counted == []
    assert await rig.events("bench.look") == []
