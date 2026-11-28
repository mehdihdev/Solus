"""SOLUSDEV-330, the review of the merge of main (item 7; ADR-043 item 4, ADR-044 item 2): a LIVE
look's warning is a warning like any other. Once its keep returned a finding id, the routine
listeners of its robot (`RAISED`, the window evaluator's fan-out) hear (root, [finding]) once, so
a moving routine stops on it as on any warning. A look at a recording, or a look that kept
nothing, tells nobody; a listener that raises leaves the look's result and its one `bench.look`
as they were. The rig is `test_look_scheduler_sent.py`'s (no model call)."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from solus_api.livebench.findings.raised_fanout import RAISED
from solus_api.livebench.looks import look_scheduler
from solus_api.livebench.looks.look_types import LookRequest, LookResult
from test_look_scheduler import _tlsc_recorded
from test_look_scheduler_sent import _Tlss, _tlss_build
from test_look_scheduler_sent import tlss as _ts3_routines_rig  # noqa: F401  (the rig fixture)

_TS3_RAISED = LookResult("raised", "The arm will hit the fixture.", None, 1, True)


class _Ts3Heard:
    """A routine listener on `RAISED`: notes what it hears; raises when told to."""

    def __init__(self, fails: bool = False) -> None:
        self.heard: list[tuple[uuid.UUID, list[uuid.UUID]]] = []
        self.fails = fails

    async def __call__(self, robot_id: uuid.UUID, finding_ids: list[uuid.UUID]) -> None:
        self.heard.append((robot_id, list(finding_ids)))
        if self.fails:
            raise RuntimeError("listener broke")


@pytest.fixture
def ts3r(request: pytest.FixtureRequest) -> _Tlss:
    rig: _Tlss = request.getfixturevalue("_ts3_routines_rig")
    return rig


@pytest.fixture
def ts3_sent(ts3r: _Tlss, monkeypatch: pytest.MonkeyPatch) -> list[LookRequest]:
    """Each request the look caller was handed (the live look's root is read from it)."""
    seen: list[LookRequest] = []
    run_look = ts3r.caller.run_look

    async def noting(request: LookRequest, **kwargs: Any) -> LookResult:
        seen.append(request)
        return await run_look(request, **kwargs)

    monkeypatch.setattr(ts3r.caller, "run_look", noting)
    return seen


def _ts3_keeps(monkeypatch: pytest.MonkeyPatch, found: uuid.UUID | None) -> None:
    async def keep_look(*args: Any, **kwargs: Any) -> uuid.UUID | None:
        return found

    monkeypatch.setattr(look_scheduler, "keep_look", keep_look)


def _ts3_listening(project: uuid.UUID, *robots: uuid.UUID, fails: bool = False) -> Iterator[Any]:
    listener = _Ts3Heard(fails)
    offs = [RAISED.listen(project, robot, listener) for robot in robots]
    try:
        yield listener
    finally:
        for off in offs:
            off()


def _ts3_answers(ts3r: _Tlss) -> None:
    """The model answers a warning at once."""
    ts3r.caller.answer = _TS3_RAISED
    ts3r.caller.open.set()


async def _ts3_live(ts3r: _Tlss, found: uuid.UUID | None, mp: pytest.MonkeyPatch) -> LookResult:
    rig = ts3r.rig
    _ts3_keeps(mp, found)
    _ts3_answers(ts3r)
    session = await rig.started(rig.alice, rig.cam1)
    return await ts3r.now(session)


async def test_a_live_look_s_warning_is_heard_once_by_its_robot_s_routine_listeners(
    ts3r: _Tlss, ts3_sent: list[LookRequest], monkeypatch: pytest.MonkeyPatch
) -> None:
    rig, finding, elsewhere = ts3r.rig, uuid.uuid4(), uuid.uuid4()
    other = _Ts3Heard()
    off_other = RAISED.listen(uuid.uuid4(), rig.robot, other)  # another project, same robot id
    off_away = RAISED.listen(rig.project, elsewhere, other)  # this project, another robot
    try:
        for listener in _ts3_listening(rig.project, rig.robot):
            result = await _ts3_live(ts3r, finding, monkeypatch)
            (request,) = ts3_sent
            assert result.finding_id == finding
            assert listener.heard == [(request.root_id, [finding])]
    finally:
        off_other()
        off_away()
    assert other.heard == []
    (event,) = await rig.events("bench.look")
    assert event["finding_id"] == str(finding) and rig.calls(request.bucket) == {"look": 1}


async def test_a_live_look_that_kept_nothing_tells_no_routine(
    ts3r: _Tlss, ts3_sent: list[LookRequest], monkeypatch: pytest.MonkeyPatch
) -> None:
    for listener in _ts3_listening(ts3r.rig.project, ts3r.rig.robot):
        result = await _ts3_live(ts3r, None, monkeypatch)
        assert result.outcome == "raised" and result.finding_id is None
        assert listener.heard == []


async def test_a_look_at_a_recording_tells_no_routine(
    ts3r: _Tlss, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig, run, finding = ts3r.rig, uuid.uuid4(), uuid.uuid4()
    _ts3_keeps(monkeypatch, finding)
    _ts3_answers(ts3r)
    for listener in _ts3_listening(rig.project, rig.robot):
        result = await ts3r.recorded(run, _tlss_build(_tlsc_recorded(rig, run)))
        assert result.finding_id == finding and listener.heard == []


async def test_a_live_look_whose_keep_absorbs_the_cut_at_close_tells_no_routine(
    ts3r: _Tlss, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(look_scheduler, "_LSC_CLOSE_S", 0.05)
    rig, finding, tidying = ts3r.rig, uuid.uuid4(), asyncio.Event()

    async def keep_look(*args: Any, **kwargs: Any) -> uuid.UUID:
        """Committed, then its tidy absorbs the cut (as `_le_tidy` does)."""
        tidying.set()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.Event().wait()
        return finding

    monkeypatch.setattr(look_scheduler, "keep_look", keep_look)
    _ts3_answers(ts3r)
    session = await rig.started(rig.alice, rig.cam1)
    for listener in _ts3_listening(rig.project, rig.robot):
        task = asyncio.create_task(ts3r.now(session))
        await asyncio.wait_for(tidying.wait(), 5)
        async with asyncio.timeout(3):
            await rig.scheduler.aclose()
            await asyncio.wait({task})
        assert listener.heard == []
    assert await rig.events("bench.look") == []


async def test_a_routine_listener_that_raises_leaves_the_look_s_result_and_event(
    ts3r: _Tlss, ts3_sent: list[LookRequest], monkeypatch: pytest.MonkeyPatch
) -> None:
    rig, finding = ts3r.rig, uuid.uuid4()
    for listener in _ts3_listening(rig.project, rig.robot, fails=True):
        result = await _ts3_live(ts3r, finding, monkeypatch)
        assert len(listener.heard) == 1
    assert result.outcome == "raised" and result.finding_id == finding
    (event,) = await rig.events("bench.look")
    assert event["raised"] is True and event["finding_id"] == str(finding)
