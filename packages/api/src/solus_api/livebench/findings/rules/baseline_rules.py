"""SOLUSDEV-330 P1-04 — the baseline: does a channel still read as it did when it was measured?

- `outside_baseline_band`: a channel with a measured band (`WindowContext.bands`: what a baseline
  session measured on it) reads outside that band by more than `BASELINE_MARGIN_FRACTION` of the
  band's width, and never by less than `BASELINE_MIN_MARGIN_FRACTION` of its magnitude (a band of
  no width keeps a margin), for `BASELINE_MIN_SAMPLES` samples in a row over
  `BASELINE_SUSTAIN_SECONDS`, the last of them new to this tick. Any channel is judged, one
  outside the six quantities included
  (`a0` has no envelope: its band is all there is to hold it against) — unless a source that
  outranks a measurement (config, definition, scene, sim) owns the nominal of its quantity. The
  frame signature (`measure_limits.SIGNATURE`) is excepted: a digest is an identity, not a value.

  A sample is compared in the band's unit. Its own unit is the one it states, else its
  envelope's (the unit the evaluator read it in); it is converted when the scale table knows the
  pair and left out when it does not, and with no unit on either side the numbers are compared
  as they are. One hit a part: the channel furthest out, counted in widths of its band (in its
  margin, when that is more: a band of no width is not always furthest out), with the
  others under `evidence["channels"]`. No causes: a band says what was normal, not why a reading
  is not. WARNING.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final

from solus_contracts.relations import MatrixCell

from solus_api.checkers.interface import Severity
from solus_api.livebench.findings.envelopes import Bound, canonical_unit, convert_unit
from solus_api.livebench.findings.measure_limits import SIGNATURE
from solus_api.livebench.findings.rules.rule_base import (
    Needs,
    Point,
    RuleHit,
    SignalRule,
    WindowContext,
    amount,
    entity_label,
    is_new,
    judged,
    make_hit,
    outside,
    runs,
    sane,
    shown,
    since,
    unmet,
    window_evidence,
)

if TYPE_CHECKING:
    from solus_api.graph.packet import RecentSample
    from solus_api.livebench.findings.measured_bands import MeasuredBand

#: How far past an edge of its band a reading must lie, as a share of the band's width.
BASELINE_MARGIN_FRACTION: Final = 0.1
#: The margin's floor, as a share of the band's magnitude (its edge furthest from 0).
BASELINE_MIN_MARGIN_FRACTION: Final = 0.01
BASELINE_MIN_SAMPLES: Final = 3
BASELINE_SUSTAIN_SECONDS: Final = 1.0
#: The sources that outrank a measurement: a nominal one of them states is not second-guessed.
_STATED_SOURCES: Final = frozenset({"config", "definition", "scene", "sim"})
#: (event time, the value in the band's unit — None when nothing converts it).
type _Reading = tuple[datetime, float | None]


@dataclass(frozen=True)
class Excursion:
    """A channel's sustained stretch outside its band: the stretch in the band's unit, the
    reading furthest out with the edge it is past and the side, and how far that is in widths of
    the band or in its margin when that is more (infinite only for a band flat at 0)."""

    channel: str
    band: MeasuredBand
    unit: str | None
    run: tuple[Point, ...]
    value: float
    bound: float
    side: str
    reach: float


def _stated_above(ctx: WindowContext, channel: str) -> bool:
    """Whether a source that outranks a measurement owns the nominal of the channel's quantity."""
    envelope = ctx.envelopes.get(channel.rsplit(".", 1)[-1])
    if envelope is None or envelope.nominal is None:
        return False
    return envelope.bounds_source.get("nominal") in _STATED_SOURCES


def _in_band_unit(sample: RecentSample, read_in: str | None, unit: str | None) -> float | None:
    """The sample's value in the band's `unit`. The sample's own unit is the one it states, else
    `read_in` (its envelope's); with no unit on one side the value is taken as it is, and a pair
    the scale table does not know gives None."""
    source = canonical_unit(sample.unit) or read_in
    if source is None or unit is None:
        return sample.value
    return convert_unit(sample.value, source, unit)


def _sustained(run: Sequence[_Reading], cut: datetime | None) -> bool:
    """`BASELINE_MIN_SAMPLES` readings over `BASELINE_SUSTAIN_SECONDS`, reaching a new one."""
    return (
        len(run) >= BASELINE_MIN_SAMPLES
        and (run[-1][0] - run[0][0]).total_seconds() >= BASELINE_SUSTAIN_SECONDS
        and is_new(run[-1][0], cut)
    )


def _margin(band: MeasuredBand) -> float:
    """How far past an edge a reading must lie: `BASELINE_MARGIN_FRACTION` of the band's width,
    at least `BASELINE_MIN_MARGIN_FRACTION` of its magnitude (a band of no width still allows a
    sensor's step and a unit's round trip; one flat at exactly 0 allows nothing)."""
    width = BASELINE_MARGIN_FRACTION * (band.hi - band.lo)
    return max(width, BASELINE_MIN_MARGIN_FRACTION * max(abs(band.lo), abs(band.hi)))


def _furthest(
    channel: str, band: MeasuredBand, unit: str | None, run: Sequence[_Reading]
) -> Excursion:
    """The stretch as an excursion: its reading furthest past an edge of the band."""
    readings = tuple((at, value) for at, value in run if value is not None)
    value = max((value for _, value in readings), key=lambda v: max(v - band.hi, band.lo - v))
    side = "upper" if value > band.hi else "lower"
    bound = band.hi if side == "upper" else band.lo
    scale = max(band.hi - band.lo, _margin(band))
    reach = abs(value - bound) / scale if scale > 0 else math.inf
    return Excursion(channel, band, unit, readings, value, bound, side, reach)


def _excursion(ctx: WindowContext, channel: str, band: MeasuredBand) -> Excursion | None:
    """The channel's first sustained stretch outside `band` that reaches a new sample."""
    envelope = ctx.envelopes.get(channel.rsplit(".", 1)[-1])
    read_in = envelope.unit if envelope is not None else None
    unit = canonical_unit(band.unit)
    edges = Bound(lo=band.lo, hi=band.hi)
    margin = _margin(band)
    cut = judged(ctx, channel)
    rows: list[_Reading] = [
        (sample.timestamp, _in_band_unit(sample, read_in, unit))
        for sample in sane(ctx.samples[channel])
    ]

    def is_out(row: _Reading) -> bool:
        return row[1] is not None and outside(row[1], edges, margin) is not None

    for run in runs(since(rows, cut, BASELINE_SUSTAIN_SECONDS), is_out):
        if _sustained(run, cut):
            return _furthest(channel, band, unit, run)
    return None


class OutsideBaselineBand:
    """A channel reads outside the band a baseline session measured on it, and stays out."""

    rule_id = "outside_baseline_band"
    matrix_cell: MatrixCell | None = MatrixCell.ELECTRICAL_SOFTWARE
    needs = Needs()  # any channel a band was measured on
    judges: tuple[str, ...] = ()  # held per channel against its band: no fixed `<quantity>.<slot>`

    def severity(self, evidence: Mapping[str, Any]) -> Severity:
        return Severity.WARNING

    def evaluate(self, ctx: WindowContext) -> list[RuleHit]:
        found = [
            excursion
            for channel, band in sorted(ctx.bands.items(), key=lambda item: item[0])
            if channel in ctx.samples
            and channel.rsplit(".", 1)[-1] != SIGNATURE  # an identity, not a value
            and not _stated_above(ctx, channel)
            and (excursion := _excursion(ctx, channel, band)) is not None
        ]
        if unmet(self.needs, ctx) or not found:
            return []
        worst = max(found, key=lambda one: one.reach)  # the first by name among equals
        others = [one.channel for one in found if one is not worst]
        return [self._outside(ctx, worst, others)]

    def _outside(self, ctx: WindowContext, worst: Excursion, others: Sequence[str]) -> RuleHit:
        band, signal = worst.band, shown(worst.channel)
        unit = shown(worst.unit) if worst.unit else None
        evidence = {
            "channel": signal,
            "value": worst.value,
            "bound": worst.bound,
            "side": worst.side,
            "band_lo": band.lo,
            "band_hi": band.hi,
            "unit": unit,
            "bounds_source": "measured",
            "run_id": str(band.run_id),
            "samples": len(worst.run),
            **window_evidence(worst.run[0][0], worst.run[-1][0]),
            "channels": sorted(shown(name) for name in others),
        }
        where = "above" if worst.side == "upper" else "below"
        headline = (
            f"{entity_label(ctx.graph, ctx.part_id)} {signal} reads {amount(worst.value, unit)}, "
            f"{where} its baseline band of {amount(band.lo)} to {amount(band.hi, unit)} "
            f"for {amount(evidence['window_seconds'], 's')}"
        )
        return make_hit(self, ctx, headline=headline, evidence=evidence)


BASELINE_RULES: Final[tuple[SignalRule, ...]] = (OutsideBaselineBand(),)
