"""The simulation's waveforms on a report sheet: one row per signal with its own axis, limits as
dashed lines. The same rules as the chat's chart (`agent/diagram/waveforms.py`), as PDF vectors."""

from __future__ import annotations

from typing import Any, Final

from reportlab.lib.colors import HexColor  # type: ignore[import-untyped]

from solus_api.agent.diagram.waveforms import Check, Run, Series, domain, quantity, ticks
from solus_api.reports.sheets import (
    BOLD,
    FAINT,
    MUTED,
    Sheet,
    Step,
    fitted,
    line_step,
    text_step,
)

_AXIS, _LIMITS = 44.0, 50.0  # room left of a plot for its values, and right of it for its limits
_HEAD, _GAP = 14.0, 16.0
_WAVE: Final = "#257de0"


def _wave(points: list[tuple[float, float]]) -> Step:
    def draw(canvas: Any) -> None:
        path = canvas.beginPath()
        path.moveTo(*points[0])
        for point in points[1:]:
            path.lineTo(*point)
        canvas.setStrokeColor(HexColor(_WAVE))
        canvas.setLineWidth(1.3)
        canvas.setLineJoin(1)
        canvas.drawPath(path, stroke=1, fill=0)

    return draw


def _row(
    series: Series, checks: list[Check], span: tuple[float, float],
    left: float, right: float, top: float, height: float,
) -> list[Step]:  # fmt: skip
    drawn = [check for check in checks if check.unit == series.unit]
    low, high = domain(series, drawn)
    start, end = span

    def at_y(value: float) -> float:
        return top - height * (high - value) / (high - low)

    def at_x(time: float) -> float:
        return left + (right - left) * (min(max(time, start), end) - start) / (end - start)

    steps: list[Step] = []
    for tick in ticks(low, high, 3 if height > 50 else 2):
        y = at_y(tick)
        steps.append(line_step(left, y, right, y, color=FAINT, width=0.6))
        label = quantity(tick, series.unit)
        steps.append(text_step(left - 6, y - 2.5, label, size=7, color=MUTED, align="right"))
    steps.append(_wave([(at_x(time), at_y(value)) for time, value in series.points]))
    limits = {("min", c.minimum) for c in drawn} | {("max", c.maximum) for c in drawn}
    free = top - height - 8
    for value, word in sorted((v, w) for w, v in limits if v is not None):
        y = at_y(value)
        steps.append(line_step(left, y, right, y, color=MUTED, width=1, dash=(3, 3)))
        free = max(y - 2.5, free + 8)
        said = f"{word} {quantity(value, series.unit)}"
        steps.append(text_step(right + 5, free, said, size=7, color=MUTED))
    return steps


def draw_waveforms(
    sheet: Sheet, run: Run, x: float, width: float, top: float, bottom: float
) -> None:  # fmt: skip
    """`run`'s trace in the box given. It must carry one that spans some time."""
    trace = run.trace
    if trace is None or trace.to_s <= trace.from_s:
        raise ValueError("the run has no waveform to draw")
    span = (trace.from_s, trace.to_s)
    left, right = x + _AXIS, x + width - _LIMITS
    each = min((top - bottom - _GAP) / len(trace.series), 130.0)
    y = top
    for series in trace.series:
        checks = [check for check in run.checks if check.name in series.checks]
        shown = fitted(series.label, right - left, BOLD)
        sheet.steps.append(text_step(left, y - 9, shown, font=BOLD))
        sheet.steps += _row(series, checks, span, left, right, y - _HEAD, each - _HEAD - 8)
        y -= each
    for tick in ticks(*span, 5):
        at = left + (right - left) * (tick - span[0]) / (span[1] - span[0])
        sheet.steps.append(
            text_step(at, y - 4, quantity(tick, "s"), size=7, color=MUTED, align="middle")
        )
