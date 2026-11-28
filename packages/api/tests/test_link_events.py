"""SOLUSDEV-330 P10 review: a robot link's three data events and its log lines (spec 1.15, 1.8).

`bench.robot_link_opened` at the link's first verified data, `bench.robot_link_carrier` at each
carrier switch, `bench.robot_link_ended` once on every end path; each written for the session's
owner in a database session of its own, and a failed write is logged and never raised into the
link. One summary log line every `LINK_SUMMARY_S` while the link is up, counts and closed-set words
only. The connection's side of it is `test_link_connection_report.py`.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

import pytest
from solus_api.livebench.robot_link import link_events
from solus_api.livebench.robot_link.link_events import (
    LINK_SUMMARY_S,
    LinkEventScope,
    LinkEventSink,
    LinkReport,
    LinkTally,
)
from solus_api.models import DataEvent, Project, Team, User
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

_TLE_BRAIN = uuid.UUID(int=0xB1)
_TLE_WAIT = 5.0
_TLE_TALLY = LinkTally(packets=40, rejected=3, late=1, dropped=7, queue_dropped=2)


class _TleSink:
    """The events a report hands on, in order; `drain` counted."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.drained = 0

    def emit(self, event: str, payload: dict[str, Any]) -> None:
        self.events.append((event, payload))

    async def drain(self) -> None:
        self.drained += 1


class _TleBeats:
    """A sleep that waits for the test's `beat()`: the summary loop's clock."""

    def __init__(self) -> None:
        self.slept: list[float] = []
        self._beats = asyncio.Semaphore(0)

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        await self._beats.acquire()

    def beat(self) -> None:
        self._beats.release()


def _tle_said(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records]


async def _tle_owner(engine: AsyncEngine, consent: bool = True) -> LinkEventScope:
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as db:
        user = User(supabase_user_id=str(uuid.uuid4()), email=f"{uuid.uuid4()}@example.test",
                    data_collection_consent=consent)  # fmt: skip
        team = Team(name="Link events")
        db.add_all([user, team])
        await db.flush()
        project = Project(team_id=team.id, name="Link events", created_by=user.id)
        db.add(project)
        await db.commit()
        return LinkEventScope(engine, user.id, team.id, project.id, uuid.uuid4())


async def _tle_rows(engine: AsyncEngine) -> list[DataEvent]:
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as db:
        return list(await db.scalars(select(DataEvent).order_by(DataEvent.created_at)))


# --- the report ----------------------------------------------------------------------------------
def test_opened_is_one_event_of_ids_words_and_a_count() -> None:
    sink = _TleSink()
    report = LinkReport(_TLE_BRAIN, sink)

    report.opened("udp", "chacha20poly1305", 5)
    report.opened("ssh", "chacha20poly1305", 5)  # the first data only

    assert sink.events == [(
        "bench.robot_link_opened",
        {"brain_id": str(_TLE_BRAIN), "carrier": "udp", "cipher": "chacha20poly1305",
         "channels": 5},
    )]  # fmt: skip


def test_each_carrier_switch_is_an_event() -> None:
    sink = _TleSink()
    report = LinkReport(_TLE_BRAIN, sink)

    report.switched("ssh", "udp_stopped")
    report.switched("udp", "udp_clean")

    assert [payload for _, payload in sink.events] == [
        {"brain_id": str(_TLE_BRAIN), "carrier": "ssh", "reason": "udp_stopped"},
        {"brain_id": str(_TLE_BRAIN), "carrier": "udp", "reason": "udp_clean"},
    ]
    assert {event for event, _ in sink.events} == {"bench.robot_link_carrier"}


async def test_ended_is_one_event_with_the_counts_its_line_and_nothing_after_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=link_events.__name__)
    sink = _TleSink()
    report = LinkReport(_TLE_BRAIN, sink)

    await report.ended("heartbeat", _TLE_TALLY)
    await report.ended("closed", _TLE_TALLY)
    report.opened("udp", "none", 1)
    report.switched("ssh", "udp_silent")

    assert sink.events == [(
        "bench.robot_link_ended",
        {"brain_id": str(_TLE_BRAIN), "reason": "heartbeat", "packets": 40, "rejected": 3,
         "late": 1, "dropped": 7},
    )]  # fmt: skip
    assert sink.drained == 1
    assert [m for m in _tle_said(caplog) if m.startswith("robot link ended")] == [
        f"robot link ended: brain={_TLE_BRAIN} reason=heartbeat packets=40 rejected=3 late=1 "
        "dropped=7 queue_dropped=2"
    ]


async def test_a_report_with_no_sink_still_logs_and_never_raises(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=link_events.__name__)
    report = LinkReport(_TLE_BRAIN, None)

    report.opened("udp", "none", 1)
    report.switched("ssh", "udp_silent")
    await report.ended("bye", _TLE_TALLY)

    assert any(m.startswith("robot link ended: ") for m in _tle_said(caplog))


async def test_a_sink_that_raises_is_logged_and_the_report_goes_on(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=link_events.__name__)

    class _Broken(_TleSink):
        def emit(self, event: str, payload: dict[str, Any]) -> None:
            raise RuntimeError("a robot's secret-text")

    report = LinkReport(_TLE_BRAIN, _Broken())
    report.opened("udp", "none", 1)
    report.switched("ssh", "udp_silent")
    await report.ended("bye", _TLE_TALLY)

    failed = [m for m in _tle_said(caplog) if m.startswith("robot link event failed")]
    assert failed[0] == (
        f"robot link event failed: event=bench.robot_link_opened brain={_TLE_BRAIN} "
        "error=RuntimeError"
    )
    assert len(failed) == 3 and "secret-text" not in caplog.text


async def test_one_summary_line_every_ten_seconds_with_counts_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=link_events.__name__)
    beats = _TleBeats()
    reads: list[int] = []

    def read() -> tuple[LinkTally, str]:
        reads.append(1)
        return _TLE_TALLY, "ssh"

    report = LinkReport(_TLE_BRAIN, _TleSink(), sleep=beats.sleep)
    loop = asyncio.create_task(report.run(read))
    try:
        for _ in range(2):
            async with asyncio.timeout(_TLE_WAIT):
                while len(beats.slept) <= len(reads):
                    await asyncio.sleep(0)
            beats.beat()
        async with asyncio.timeout(_TLE_WAIT):
            while len(reads) < 2:
                await asyncio.sleep(0)
    finally:
        loop.cancel()
        await asyncio.gather(loop, return_exceptions=True)

    assert set(beats.slept) == {LINK_SUMMARY_S} and LINK_SUMMARY_S == 10.0
    lines = [m for m in _tle_said(caplog) if m.startswith("robot link summary")]
    assert (
        lines
        == [
            f"robot link summary: brain={_TLE_BRAIN} carrier=ssh packets=40 rejected=3 late=1 "
            "dropped=7"
        ]
        * 2
    )


async def test_a_summary_that_cannot_be_read_is_logged_and_the_loop_goes_on(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=link_events.__name__)
    beats, reads = _TleBeats(), [0]

    def read() -> tuple[LinkTally, str]:
        reads[0] += 1
        if reads[0] == 1:
            raise RuntimeError("a robot's secret-text")
        return _TLE_TALLY, "udp"

    loop = asyncio.create_task(LinkReport(_TLE_BRAIN, None, sleep=beats.sleep).run(read))
    try:
        for _ in range(2):
            beats.beat()
        async with asyncio.timeout(_TLE_WAIT):
            while reads[0] < 2:
                await asyncio.sleep(0)
    finally:
        loop.cancel()
        await asyncio.gather(loop, return_exceptions=True)

    said = _tle_said(caplog)
    assert f"robot link summary failed: brain={_TLE_BRAIN} error=RuntimeError" in said
    assert any(m.startswith("robot link summary: ") for m in said)
    assert "secret-text" not in caplog.text


# --- the sink ------------------------------------------------------------------------------------
async def test_the_sink_writes_each_event_for_the_owner_in_its_own_session(
    engine: AsyncEngine,
) -> None:
    scope = await _tle_owner(engine)
    sink = LinkEventSink(scope)

    sink.emit("bench.robot_link_opened", {"brain_id": str(_TLE_BRAIN), "channels": 2})
    sink.emit("bench.robot_link_ended", {"brain_id": str(_TLE_BRAIN), "reason": "bye"})
    await asyncio.wait_for(sink.drain(), _TLE_WAIT)

    rows = await _tle_rows(engine)
    assert sorted(r.event_type for r in rows) == [
        "bench.robot_link_ended", "bench.robot_link_opened",
    ]  # fmt: skip
    assert {(r.user_id, r.team_id, r.project_id) for r in rows} == {
        (scope.user_id, scope.team_id, scope.project_id)
    }
    opened = next(r for r in rows if r.event_type == "bench.robot_link_opened")
    assert opened.payload == {
        "session_id": str(scope.session_id), "brain_id": str(_TLE_BRAIN), "channels": 2,
    }  # fmt: skip


async def test_an_owner_who_did_not_consent_gets_no_row(engine: AsyncEngine) -> None:
    sink = LinkEventSink(await _tle_owner(engine, consent=False))

    sink.emit("bench.robot_link_opened", {"channels": 1})
    await asyncio.wait_for(sink.drain(), _TLE_WAIT)

    assert await _tle_rows(engine) == []


class _TleBrokenBind:
    """A bind every session of which fails at its first query."""


async def test_a_failed_write_is_logged_by_its_type_and_never_raised(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger=link_events.__name__)
    session = uuid.uuid4()
    scope = LinkEventScope(_TleBrokenBind(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), session)
    sink = LinkEventSink(scope)

    sink.emit("bench.robot_link_carrier", {"carrier": "ssh", "reason": "udp_silent"})
    await asyncio.wait_for(sink.drain(), _TLE_WAIT)

    (line,) = [m for m in _tle_said(caplog) if m.startswith("robot link event failed")]
    assert line.startswith(
        f"robot link event failed: event=bench.robot_link_carrier session={session} error="
    )


async def test_a_write_that_hangs_is_given_up_after_its_deadline(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(link_events, "LINK_EVENT_S", 0.05)
    caplog.set_level(logging.WARNING, logger=link_events.__name__)
    held = asyncio.Event()

    class _Hung:
        async def __aenter__(self) -> _Hung:
            await held.wait()  # released only by the test, after the deadline
            return self

        async def __aexit__(self, *exc: object) -> None:
            return None

    monkeypatch.setattr(link_events, "AsyncSession", lambda *a, **k: _Hung())
    sink = LinkEventSink(LinkEventScope(object(), *(uuid.uuid4() for _ in range(4))))

    sink.emit("bench.robot_link_ended", {"reason": "bye"})
    await asyncio.wait_for(sink.drain(), _TLE_WAIT)
    held.set()

    assert any(m.endswith("error=TimeoutError") for m in _tle_said(caplog))
