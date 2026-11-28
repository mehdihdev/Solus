"""SOLUSDEV-330 P7-09 (P7 spec 1.8 "The watch"): `bench.watch`'s bounded burst.

A watch returns at once; it asks the owner's app for the next small still twice a second, makes
one look every 5 s with at most 10 of them, counted `watch`, keeps what SOL saw, and ends on its
own: on time, at the cap, when the camera's port goes, or when three looks in a row time out. The
cadence stands back while it runs; one watch a session; the owner's only. The rig and the real
look caller on the replay adapter are `test_look_scheduler.py`'s.
"""

from __future__ import annotations

import asyncio
import io
import time
import uuid
from collections.abc import Coroutine
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import pytest
from PIL import Image
from solus_api.livebench.looks import look_scheduler
from solus_api.livebench.looks.look_guards import LookGuards
from solus_api.livebench.looks.look_types import (
    WATCH_STILL_MAX_HEIGHT,
    WATCH_STILL_MAX_WIDTH,
    LookResult,
    LookStill,
)
from solus_api.livebench.looks.look_watch import LiveWatch, WatchStarted, run_watch
from solus_api.livebench.looks.still_broker import StillBroker
from solus_api.livebench.looks.still_port import RawStill
from solus_api.models import SolMode
from test_look_scheduler import _tlsc_jpeg, _tlsc_watch, _TlscRig, tlsc

__all__ = ["tlsc"]  # the rig's fixture, used here by name


async def test_a_watch_looks_every_five_seconds_at_small_next_stills_and_ends_on_time(
    tlsc: _TlscRig,
) -> None:
    session = await tlsc.started(tlsc.alice, tlsc.cam1)
    assert tlsc.scheduler.set_test_running(tlsc.project, session, True)
    started = time.perf_counter()
    watch = await tlsc.scheduler.start_watch(
        tlsc.project, session, asker=tlsc.alice_id, team_id=tlsc.team_id, part_id=None, seconds=30
    )
    assert isinstance(watch, WatchStarted) and time.perf_counter() - started < 0.5
    assert watch.looks_max == 12 and watch.ends_at == tlsc.clock.utc() + timedelta(seconds=30)
    again = await tlsc.scheduler.start_watch(
        tlsc.project, session, asker=tlsc.alice_id, team_id=tlsc.team_id, part_id=None, seconds=30
    )
    assert again == "in_flight"
    theirs = await tlsc.scheduler.start_watch(
        tlsc.project, session, asker=tlsc.bob_id, team_id=tlsc.team_id, part_id=None, seconds=30
    )
    assert theirs == "owner_only"
    await tlsc.clock.advance(31)
    assert tlsc.calls(session) == {"watch": 6}  # the cadence paused meanwhile
    assert all(len(call["images"]) <= 10 for call in tlsc.gateway.calls)
    asked = [ask for ask in tlsc.broker.asks if ask["mode"] == "next"]
    assert len(asked) >= 50 and {(a["count"], a["size"]) for a in asked} == {(1, (320, 180))}
    sent = [image for call in tlsc.gateway.calls for image in call["images"]]
    assert all(Image.open(io.BytesIO(i.data)).size[0] <= WATCH_STILL_MAX_WIDTH for i in sent)
    assert all(Image.open(io.BytesIO(i.data)).size[1] <= WATCH_STILL_MAX_HEIGHT for i in sent)
    state = tlsc.scheduler.watch_state(tlsc.project, watch.watch_id, asker=tlsc.alice_id)
    assert state is not None and not state.running and state.ended == "time"
    assert state.looks == 6 and len(state.sees) == 6
    assert tlsc.scheduler.watch_state(tlsc.project, watch.watch_id, asker=tlsc.bob_id) is None
    (ended,) = await tlsc.events("bench.watch_ended")
    assert ended == {
        "session_id": str(session),
        "watch_id": str(watch.watch_id),
        "looks": 6,
        "reason": "time",
    }
    (began,) = await tlsc.events("bench.watch_started")
    assert began == {"session_id": str(session), "watch_id": str(watch.watch_id), "seconds": 30}
    await tlsc.clock.advance(6)
    assert tlsc.calls(session).get("look", 0) >= 1  # the cadence again


async def test_a_watch_whose_port_goes_away_ends_camera_stopped(tlsc: _TlscRig) -> None:
    session = await tlsc.started(tlsc.alice, tlsc.cam1)
    watch = await _tlsc_watch(tlsc, session)
    await tlsc.clock.advance(6)
    assert tlsc.calls(session) == {"watch": 1}
    tlsc.broker.port = False
    await tlsc.clock.advance(12)
    state = tlsc.scheduler.watch_state(tlsc.project, watch, asker=tlsc.alice_id)
    assert state is not None and state.ended == "camera_stopped"
    assert tlsc.calls(session) == {"watch": 1}


async def test_a_watch_at_the_cap_ends_cap(tlsc: _TlscRig) -> None:
    session = await tlsc.started(tlsc.alice, tlsc.cam1)
    spent = LookResult("looked", "x", None, 1, True)
    for _ in range(39):
        admitted = tlsc.guards.admit(
            bucket=session, user_id=tlsc.alice_id, team_id=tlsc.team_id, scheduled=False
        )
        assert admitted is None
        tlsc.guards.finish(bucket=session, result=spent)
    watch = await _tlsc_watch(tlsc, session)
    await tlsc.clock.advance(12)
    state = tlsc.scheduler.watch_state(tlsc.project, watch, asker=tlsc.alice_id)
    assert state is not None and state.ended == "cap" and state.looks == 1


# ------------------------------------------------ the watch alone, on a host and a clock given


class _TlwClock:
    """Time moves only when the watch sleeps; a watch that never ends fails the test."""

    def __init__(self) -> None:
        self.at, self.wall_shift, self.sleeps = 0.0, 0.0, 0

    def mono(self) -> float:
        return self.at

    def utc(self) -> datetime:
        return _TLW_T0 + timedelta(seconds=self.at + self.wall_shift)

    async def sleep(self, seconds: float) -> None:
        self.sleeps += 1
        assert self.sleeps < 1000, "the watch never ended"
        self.at += seconds
        await asyncio.sleep(0)


class _TlwBroker(StillBroker):
    """The app's next stills: one a request; the port goes, or a request raises or hangs, at
    the request numbered `stop_at` (never when None)."""

    def __init__(self, stop: str | None = None, stop_at: int | None = None) -> None:
        super().__init__()
        self.stop, self.stop_at, self.asks = stop, stop_at, 0
        self.hang = asyncio.Event()

    def stopped(self, what: str) -> bool:
        return self.stop == what and self.stop_at is not None and self.asks >= self.stop_at

    def has_port(self, project_id: uuid.UUID, session_id: uuid.UUID, part_id: uuid.UUID) -> bool:
        return not self.stopped("camera_stopped")

    async def ask(self, **kwargs: Any) -> tuple[RawStill, ...]:
        self.asks += 1
        if self.stopped("raise"):
            raise RuntimeError("socket gone")
        if self.stopped("hang"):
            await self.hang.wait()
        return (RawStill(at_us=kwargs["at_us"], jpeg=_TLW_JPEG, index=0),)


@dataclass
class _TlwHost:
    broker: _TlwBroker
    looked: Any = None  # a refusal word; None: a look that saw something
    looks: int = 0
    told: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def watch_alive(self, watch: LiveWatch) -> bool:
        return not self.broker.stopped("session_ended")

    async def watch_look(self, watch: LiveWatch, stills: tuple[LookStill, ...]) -> Any:
        self.looks += 1
        return self.looked or (LookResult("looked", "A bench.", None, len(stills), True), None)

    async def watch_told(self, watch: LiveWatch, kind: str, payload: dict[str, Any]) -> None:
        self.told.append((kind, payload))


_TLW_T0: Final = datetime(2026, 11, 22, 9, tzinfo=UTC)
_TLW_JPEG: Final = _tlsc_jpeg()


def _tlw_watch(clock: _TlwClock, seconds: int) -> LiveWatch:
    watch, project, session, asker, team, camera = (uuid.uuid4() for _ in range(6))
    ends_at = clock.utc() + timedelta(seconds=seconds)
    return LiveWatch(watch, project, session, asker, team, camera, ends_at, seconds, SolMode.GUIDE)


def _tlw_run(host: _TlwHost, watch: LiveWatch, clock: _TlwClock) -> Coroutine[Any, Any, None]:
    return run_watch(
        host, watch, broker=host.broker, guards=LookGuards(now=clock.mono), now=clock.utc,
        sleep=clock.sleep, mono=clock.mono,
    )  # fmt: skip


@pytest.mark.parametrize(
    ("seconds", "stop", "ended"),
    [(7, None, "time"), (30, "camera_stopped", "camera_stopped"),
     (30, "session_ended", "session_ended"), (30, "raise", "breaker")],
)  # fmt: skip
async def test_an_ended_watch_keeps_none_of_the_stills_it_gathered_after_its_last_look(
    seconds: int, stop: str | None, ended: str
) -> None:
    clock = _TlwClock()
    host = _TlwHost(_TlwBroker(stop, 14))  # the look at 5 s used asks 1 to 11; 12 to 13 wait
    watch = _tlw_watch(clock, seconds)
    await asyncio.wait_for(_tlw_run(host, watch, clock), 5)
    assert watch.ended == ended and host.looks == 1 and host.broker.asks >= 13
    assert len(watch.stills) == 0


async def test_a_cancelled_watch_keeps_none_of_its_stills() -> None:
    clock = _TlwClock()
    host = _TlwHost(_TlwBroker("hang", 14))
    watch = _tlw_watch(clock, 30)
    task = asyncio.create_task(_tlw_run(host, watch, clock))
    deadline = time.monotonic() + 5
    while host.broker.asks < 14:
        assert time.monotonic() < deadline, "the watch never asked a 14th still"
        await asyncio.sleep(0.01)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled() and len(watch.stills) == 0


async def test_a_watch_whose_session_went_away_at_its_look_ends_session_ended() -> None:
    clock = _TlwClock()
    host = _TlwHost(_TlwBroker(), looked="not_live")
    watch = _tlw_watch(clock, 30)
    await asyncio.wait_for(_tlw_run(host, watch, clock), 5)
    assert watch.ended == "session_ended" and host.looks == 1 and watch.looks == 0
    ends = [payload for kind, payload in host.told if kind == "bench.watch_ended"]
    assert [end["reason"] for end in ends] == ["session_ended"]


@pytest.mark.parametrize("step_s", [-3600.0, 3600.0])
async def test_a_watch_runs_its_seconds_on_the_monotonic_clock_whatever_the_wall_clock_does(
    step_s: float,
) -> None:
    clock = _TlwClock()
    host = _TlwHost(_TlwBroker())
    watch = _tlw_watch(clock, 30)
    real_ask = host.broker.ask

    async def ask(**kwargs: Any) -> tuple[RawStill, ...]:
        clock.wall_shift = step_s  # the wall clock steps once the watch runs (an NTP step)
        return await real_ask(**kwargs)

    host.broker.ask = ask  # type: ignore[method-assign]
    await asyncio.wait_for(_tlw_run(host, watch, clock), 5)
    assert watch.ended == "time" and host.looks == watch.looks == 6
    assert host.broker.asks <= 30 * 2 + 1 and clock.at == pytest.approx(30.0)


async def test_a_running_watch_is_never_evicted_from_the_kept_watches_and_aclose_cancels_it(
    tlsc: _TlscRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(look_scheduler, "_LSC_WATCHES_KEPT", 0)  # every ended watch goes
    session = await tlsc.started(tlsc.alice, tlsc.cam1)
    first = await _tlsc_watch(tlsc, session)
    kept = tlsc.scheduler._watches
    assert list(kept) == [first] and kept[first].running  # running: kept past the bound
    await tlsc.clock.advance(61)  # it ends; the next start drops it
    second = await _tlsc_watch(tlsc, session)
    assert list(kept) == [second]
    task = kept[second].task
    assert task is not None and not task.done()
    await asyncio.wait_for(tlsc.scheduler.aclose(), 5)
    assert task.cancelled()


async def test_three_timed_out_watch_looks_end_it_breaker_each_counted(
    tlsc: _TlscRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(look_scheduler, "LOOK_TIMEOUT_SCHEDULED_S", 0.05)
    tlsc.adapter.hang = True
    session = await tlsc.started(tlsc.alice, tlsc.cam1)
    watch = await _tlsc_watch(tlsc, session)
    await tlsc.clock.advance(20)
    state = tlsc.scheduler.watch_state(tlsc.project, watch, asker=tlsc.alice_id)
    assert state is not None and state.ended == "breaker" and state.looks == 3
    assert tlsc.calls(session) == {"watch": 3}
