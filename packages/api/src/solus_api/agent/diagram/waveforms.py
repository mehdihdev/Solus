"""A circuit simulation's trace as an SVG (SOLUSDEV-341, ADR-048 item 8).

One row per signal, like an oscilloscope: each has its own axis, so volts and amps never share
one. A check's limits are dashed lines in its signal's row, and its verdict is written out above
it. Everything here came from the person's machine, so it is validated and bounded first, and
every string is escaped. No scripts, no external references.
"""

from __future__ import annotations

import math
from typing import Annotated, Final, Literal
from xml.sax.saxutils import escape

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

_Text = Annotated[str, StringConstraints(max_length=400)]
#: Far past any circuit, and small enough that no sum or square here overflows.
_Number = Annotated[float, Field(allow_inf_nan=False, ge=-1e15, le=1e15)]

_PART: Final = ConfigDict(frozen=True, extra="ignore")
_WIDTH, _LEFT, _RIGHT, _PLOT, _LINE = 760, 64, 696, 96, 18
_INK, _MUTED, _GRID, _SERIES = "#191919", "#666666", "#e4e4e4", "#257de0"
_VERDICT: Final = {
    "pass": ("✓", "#0aac23"),
    "fail": ("✕", "#dc3c3d"),
    "not_simulated": ("–", _MUTED),
}
_ENGINES: Final = {"ltspice": "LTspice", "ngspice": "ngspice"}
_PREFIXES: Final = ((1.0, ""), (1e-3, "m"), (1e-6, "µ"), (1e-9, "n"))
_TEXT_CHARS: Final = 108
_STYLE: Final = (
    f"text{{font:12px system-ui,sans-serif;fill:{_INK}}}.title{{font-size:16px;font-weight:600}}"
    f".signal{{font-size:13px;font-weight:600}}.muted{{fill:{_MUTED}}}.tick{{font-size:11px;"
    f"fill:{_MUTED}}}.grid{{stroke:{_GRID};stroke-width:1}}"
    f".limit{{stroke:{_MUTED};stroke-width:1.5;stroke-dasharray:5 4}}"
    f".wave{{stroke:{_SERIES};stroke-width:2;fill:none;stroke-linejoin:round}}"
)


class Check(BaseModel):
    """One check's verdict, as the simulator reports it."""

    model_config = _PART

    name: _Text
    status: Literal["pass", "fail", "not_simulated"]
    unit: Literal["V", "A", "s"]
    value: _Number | None = None
    minimum: _Number | None = Field(default=None, alias="min")
    maximum: _Number | None = Field(default=None, alias="max")
    why: _Text | None = None


class Series(BaseModel):
    model_config = _PART

    label: _Text
    unit: Literal["V", "A"]
    checks: tuple[_Text, ...] = Field(default=(), max_length=24)
    points: tuple[tuple[_Number, _Number], ...] = Field(min_length=2, max_length=2000)


class Trace(BaseModel):
    model_config = _PART

    from_s: _Number
    to_s: _Number
    series: tuple[Series, ...] = Field(min_length=1, max_length=8)


class Unmodelled(BaseModel):
    model_config = _PART

    reference: _Text


class Run(BaseModel):
    """What `simulate_circuit` answers with, as far as a chart needs it."""

    model_config = _PART

    schematic_path: _Text
    status: Literal["pass", "fail", "not_simulated"]
    engine: Literal["ltspice", "ngspice"] | None = None
    scope: _Text
    checks: tuple[Check, ...] = Field(max_length=24)
    not_simulated: tuple[Unmodelled, ...] = Field(default=(), max_length=100)
    #: What the bench assumed, one plain line each; answered with a trace only.
    conditions: tuple[_Text, ...] = Field(default=(), max_length=100)
    leaves_out: _Text | None = None
    trace: Trace | None = None

    @property
    def engine_name(self) -> str:
        return _ENGINES.get(self.engine or "", "no simulator")


def quantity(value: float, unit: str) -> str:
    """`0.0033 A` as `3.3 mA`."""
    scale, prefix = next(((s, p) for s, p in _PREFIXES if abs(value) >= s * 0.9995), (1e-9, "n"))
    return f"0 {unit}" if value == 0 else f"{value / scale:.4g} {prefix}{unit}"


def wanted(check: Check) -> str:
    low, high = check.minimum, check.maximum
    if low is not None and high is not None:
        return f"wanted {quantity(low, check.unit)} to {quantity(high, check.unit)}"
    if low is not None:
        return f"wanted at least {quantity(low, check.unit)}"
    return "" if high is None else f"wanted at most {quantity(high, check.unit)}"


def _text(x: float, y: float, words: str, kind: str = "", extra: str = "") -> str:
    short = words if len(words) <= _TEXT_CHARS else words[: _TEXT_CHARS - 1] + "…"
    shown = "".join(ch for ch in short if ch.isprintable())
    return f'<text x="{x:.1f}" y="{y:.1f}" class="{kind}"{extra}>{escape(shown)}</text>'


def _verdict(check: Check, y: float) -> list[str]:
    icon, color = _VERDICT[check.status]
    word = {"pass": "Pass", "fail": "Fail", "not_simulated": "Not simulated"}[check.status]
    found = None if check.value is None else quantity(check.value, check.unit)
    said = ", ".join(part for part in (found, wanted(check), check.why) if part)
    return [
        f'<text x="{_LEFT}" y="{y:.1f}" style="fill:{color};font-weight:700">{icon}</text>',
        _text(_LEFT + 16, y, f"{word}: {check.name}" + (f" ({said})" if said else "")),
    ]


def ticks(low: float, high: float, count: int) -> list[float]:
    raw = (high - low) / count
    size = 10 ** math.floor(math.log10(raw))
    step = next(size * m for m in (1, 2, 5, 10) if size * m >= raw * 0.999)
    first, last = math.ceil(low / step - 1e-9), math.floor(high / step + 1e-9)
    return [n * step for n in range(first, last + 1)]


def domain(series: Series, checks: list[Check]) -> tuple[float, float]:
    limits = [v for c in checks for v in (c.minimum, c.maximum) if v is not None]
    values = [*(v for _, v in series.points), *limits]
    low, high = min(values), max(values)
    margin = (high - low) * 0.1 or abs(high) * 0.1 or 1.0
    return low - margin, high + margin


def _plot(series: Series, checks: list[Check], span: tuple[float, float], top: float) -> list[str]:
    start, end = span
    # A time check's limits are seconds: they are written in its verdict, not drawn here.
    drawn = [check for check in checks if check.unit == series.unit]
    low, high = domain(series, drawn)

    def at_y(value: float) -> float:
        return top + _PLOT * (high - value) / (high - low)

    def at_x(time: float) -> float:
        inside = min(max(time, start), end)
        return _LEFT + (_RIGHT - _LEFT) * (inside - start) / (end - start)

    out: list[str] = []
    for tick in ticks(low, high, 3):
        y = at_y(tick)
        out.append(f'<line class="grid" x1="{_LEFT}" x2="{_RIGHT}" y1="{y:.1f}" y2="{y:.1f}"/>')
        out.append(
            _text(_LEFT - 8, y + 4, quantity(tick, series.unit), "tick", ' text-anchor="end"')
        )
    path = " ".join(f"{at_x(t):.1f},{at_y(v):.1f}" for t, v in series.points)
    out.append(f'<polyline class="wave" points="{path}"/>')
    limits = {("min", c.minimum) for c in drawn} | {("max", c.maximum) for c in drawn}
    free = top + _PLOT + 12.0  # where the next label up may start, so close limits stay legible
    for word, limit in sorted((v, w) for w, v in limits if v is not None):
        y = at_y(word)
        out.append(f'<line class="limit" x1="{_LEFT}" x2="{_RIGHT}" y1="{y:.1f}" y2="{y:.1f}"/>')
        free = min(y + 4, free - 12)
        out.append(_text(_RIGHT + 6, free, f"{limit} {quantity(word, '')}".strip(), "tick"))
    return out


def _time_axis(span: tuple[float, float], y: float) -> list[str]:
    start, end = span
    return [
        _text(
            _LEFT + (_RIGHT - _LEFT) * (tick - start) / (end - start),
            y,
            quantity(tick, "s"),
            "tick",
            ' text-anchor="middle"',
        )
        for tick in ticks(start, end, 6)
    ]


def render_waveforms(run: Run) -> str:
    """`run` drawn. It must carry a trace that spans some time."""
    if run.trace is None or run.trace.to_s <= run.trace.from_s:
        raise ValueError("the run has no waveform to draw")
    span = (run.trace.from_s, run.trace.to_s)
    body = [
        _text(_LEFT, 32, "Circuit simulation", "title"),
        _text(_LEFT, 51, f"{run.schematic_path} · {run.engine_name} · {run.scope}", "muted"),
    ]
    y = 82.0
    plotted: set[str] = set()
    for series in run.trace.series:
        checks = [c for c in run.checks if c.name in series.checks and c.name not in plotted]
        plotted |= {check.name for check in checks}
        body.append(_text(_LEFT, y, series.label, "signal"))
        for check in checks:
            y += _LINE
            body += _verdict(check, y)
        y += 10
        body += _plot(series, checks, span, y)
        y += _PLOT + 34
    body += _time_axis(span, y - 16)
    y += 10
    for check in run.checks:
        if check.name not in plotted:
            body += _verdict(check, y)
            y += _LINE
    if run.not_simulated:
        parts = ", ".join(part.reference for part in run.not_simulated)
        body.append(_text(_LEFT, y, f"Left out, no model: {parts}", "muted"))
        y += _LINE
    height = math.ceil(y + 6)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{_WIDTH}" height="{height}" '
        f'viewBox="0 0 {_WIDTH} {height}" role="img"><style>{_STYLE}</style>'
        f'<rect width="{_WIDTH}" height="{height}" fill="#ffffff"/>{"".join(body)}</svg>'
    )
