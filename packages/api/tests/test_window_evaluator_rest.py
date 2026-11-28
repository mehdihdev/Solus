"""SOLUSDEV-330 P5 review round 3 (C1, T1 and T2): a part that returns from a rest is judged
from its new arrivals, never from the ones before the rest.

A part at rest leaves the session's live parts (`SessionView.parts`), so the evaluator reads
nothing of it. At the top of each tick, before any early return, the evaluator forgets the
arrival times of every part it tracks that is not live: a channel the returning stream has not
sent yet (the app sends no `frame_rate` in a stream's first second) is not silent for the whole
rest. Once the returning stream stops, its `stream_gap` is raised as for any stream. The real
evaluator and the real `StreamGap`; fakes only for the wall clock.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Final

import pytest
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.livebench.findings.rules.sensor_rules import StreamGap
from solus_api.livebench.findings.window_evaluator import WindowEvaluator
from solus_api.livebench.sessions import SessionView
from sqlalchemy.ext.asyncio import AsyncEngine
from test_window_evaluator import (
    Maker,
    _arm,
    _Clock,
    _evaluator,
    _event_time,
    _feed,
    _findings,
    _maker,
    _session_view,
)

_TWER_HZ: Final = 5.0  # the app's measure tap
_TWER_RATE: Final = "servo3.velocity"  # sent once a second has passed, like `frame_rate`
_TWER_LEVEL: Final = "servo3.current"  # sent from the first packet, like `brightness`
_TWER_OTHER: Final = "servo2.current"


async def _twer_gapped(maker: Maker, project: uuid.UUID) -> set[uuid.UUID]:
    """The parts the project's `stream_gap` findings are about (one finding a part)."""
    rows = await _findings(maker, project)
    return {
        uuid.UUID(subject)
        for row in rows
        if row.attrs["rule_id"] == "stream_gap"
        for subject in row.attrs["subjects"]
    }


async def _twer_send(
    buffer: InMemoryTelemetryBuffer,
    project: uuid.UUID,
    part: uuid.UUID,
    channels: tuple[str, ...],
    start: float,
) -> None:
    """Two seconds of each channel at 5 Hz from `start` seconds of event time."""
    for channel in channels:
        await _feed(buffer, project, part, channel, None, [1.0] * 10, start=start, hz=_TWER_HZ)


async def _twer_ticks(evaluator: WindowEvaluator, clock: _Clock, view: SessionView, n: int) -> None:
    for _ in range(n):
        clock.at += timedelta(seconds=1)
        await evaluator.tick(view)


@pytest.mark.parametrize("twin", [False, True], ids=["all-at-rest", "a-twin-stays-live"])
async def test_a_part_back_from_a_rest_is_judged_from_its_new_arrivals(
    engine: AsyncEngine, twin: bool
) -> None:
    maker = _maker(engine)
    project, arm = await _arm(maker)
    servo, other = arm.parts[2], arm.parts[1]
    buffer, clock = InMemoryTelemetryBuffer(capacity=4096), _Clock()
    began = {_TWER_RATE: _event_time(0), _TWER_LEVEL: _event_time(0)}
    parts: dict[uuid.UUID, Mapping[str, datetime]] = {servo: began}
    if twin:
        parts[other] = {_TWER_OTHER: _event_time(0)}
    view = _session_view(project, arm, parts)  # the session's live parts, read at each tick
    evaluator = _evaluator(maker, buffer, rules=(StreamGap(),), now=clock)

    await _twer_send(buffer, project, servo, (_TWER_RATE, _TWER_LEVEL), 0.0)
    await _twer_send(buffer, project, other, (_TWER_OTHER,), 0.0)
    await evaluator.tick(view)  # both of servo 3's channels arrive

    del parts[servo]  # the app closed its socket 1000: at rest
    for second in range(60):  # a minute at rest, the twin streaming on
        await _twer_send(buffer, project, other, (_TWER_OTHER,), 2.0 + second)
        await _twer_ticks(evaluator, clock, view, 1)
    assert await _twer_gapped(maker, project) == set()

    parts[servo] = began  # back on the bench: its level first, no rate for a second
    await _twer_send(buffer, project, servo, (_TWER_LEVEL,), 70.0)
    await _twer_send(buffer, project, other, (_TWER_OTHER,), 70.0)
    await _twer_ticks(evaluator, clock, view, 1)
    assert await _twer_gapped(maker, project) == set()  # its rate was not silent a minute

    await _twer_send(buffer, project, servo, (_TWER_RATE, _TWER_LEVEL), 72.0)
    await _twer_ticks(evaluator, clock, view, 1)
    await _twer_ticks(evaluator, clock, view, 3)  # then every packet stops: a fault, each judged
    gapped = await _twer_gapped(maker, project) & {servo, other}  # the parts, not their robot
    assert gapped == ({servo, other} if twin else {servo})
