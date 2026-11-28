"""SOLUSDEV-330 P5-07 — the measure branches of `sensor_out_of_range` and `sensor_frozen`: a
camera's (or a lidar's) stream measures judged on their own (`Needs.each`, spec 1.8 M2, M3).
Called only from those two rules, in `each` mode (`rule_base.each_mode`).

- Out of range: each measure of the mode with a stated `limit`, in `MEASURES` order, read past
  it (tolerance 0). One hit a window at most (the evaluator keeps one hit a subject, and a
  finding is keyed by rule, subjects and bucket): it speaks for the first measure that fired and
  lists every one that did in `breaches`.
- Frozen: the frame signature bit-identical for `FROZEN_MIN_SAMPLES` samples over at least
  `FROZEN_MIN_SECONDS`, reaching a new one. Frame rate and brightness are quantised and never
  judged frozen.

No hit carries a cause (ruling 7: none fits). Pure, as every rule is.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import groupby
from typing import TYPE_CHECKING, Any, Final

from solus_api.livebench.findings.measure_limits import MEASURES, SIGNATURE
from solus_api.livebench.findings.rules.rule_base import (
    RuleHit,
    SignalRule,
    WindowContext,
    amount,
    entity_label,
    is_new,
    judged,
    make_hit,
    past,
    readings,
    unit_of,
)

if TYPE_CHECKING:
    from solus_api.graph.packet import RecentSample

#: (quantity, side) -> the headline's words after the part's name (Expert words, as every rule's).
_SM_HEADLINES: Final[dict[tuple[str, str], str]] = {
    ("frame_rate", "lower"): "frame rate is {value}, below its {bound} limit",
    ("brightness", "lower"): "picture is dark: brightness {value}, below its {bound} limit",
    ("brightness", "upper"): "picture is too bright: brightness {value}, above its {bound} limit",
    ("closest_range", "lower"): "sees something {value} away, closer than its {bound} limit",
}
_SM_PAST: Final = "{quantity} reads {value}, past its {bound} limit"


@dataclass(frozen=True)
class _SmBreach:
    """One measure read past its limit this window: the worst sample, the edge and side it lies
    past, every sample that did, the envelope's unit and where its limit came from."""

    quantity: str
    worst: RecentSample
    bound: float
    side: str
    found: tuple[RecentSample, ...]
    unit: str | None
    source: str | None

    def record(self) -> dict[str, Any]:
        return {
            "quantity": self.quantity,
            "value": self.worst.value,
            "bound": self.bound,
            "side": self.side,
            "unit": self.unit,
            "samples": len(self.found),
        }


def _sm_breach(ctx: WindowContext, quantity: str) -> _SmBreach | None:
    """The quantity's breach this window; None without a stated limit, a channel or a new sample
    past it."""
    envelope = ctx.envelopes.get(quantity)
    band = envelope.limit if envelope is not None else None
    channel, values = readings(ctx, quantity)
    if envelope is None or band is None or channel is None:
        return None
    found = past(values, band, 0.0, judged(ctx, channel))
    if not found:
        return None
    worst, edge, side = max(found, key=lambda item: abs(item[0].value - item[1]))
    samples = tuple(sample for sample, *_ in found)
    source = envelope.bounds_source.get("limit")
    return _SmBreach(quantity, worst, edge, side, samples, envelope.unit, source)


def _sm_headline(ctx: WindowContext, breach: _SmBreach) -> str:
    words = _SM_HEADLINES.get((breach.quantity, breach.side), _SM_PAST)
    told = words.format(
        quantity=breach.quantity.replace("_", " "),
        value=amount(breach.worst.value, breach.unit),
        bound=amount(breach.bound, breach.unit),
    )
    return f"{entity_label(ctx.graph, ctx.part_id)} {told}"


def measure_out_of_range(
    rule: SignalRule, ctx: WindowContext, quantities: Sequence[str]
) -> list[RuleHit]:
    """`sensor_out_of_range` on the window's stream measures (spec 1.8 M2): one hit for the first
    of `quantities`, in `MEASURES` order, read past its stated limit, with every one in
    `breaches`; [] when none is."""
    breaches = [
        breach
        for quantity in MEASURES
        if quantity in quantities and (breach := _sm_breach(ctx, quantity)) is not None
    ]
    if not breaches:
        return []
    first = breaches[0]
    evidence = {
        **first.record(),
        "bounds_source": first.source,
        "window_start": first.found[0].timestamp.isoformat(),
        "window_end": first.found[-1].timestamp.isoformat(),
        "breaches": [breach.record() for breach in breaches],
    }
    return [make_hit(rule, ctx, headline=_sm_headline(ctx, first), evidence=evidence)]


def signature_frozen(rule: SignalRule, ctx: WindowContext) -> list[RuleHit]:
    """`sensor_frozen` on the window's frame signature (spec 1.8 M3): the first run of identical
    signatures long enough and reaching a new sample; [] when there is none."""
    # function-local: `sensor_rules` imports this module and owns the frozen thresholds
    from solus_api.livebench.findings.rules.sensor_rules import (
        FROZEN_MIN_SAMPLES,
        FROZEN_MIN_SECONDS,
    )

    channel, values = readings(ctx, SIGNATURE)
    if channel is None:
        return []
    cut = judged(ctx, channel)
    for _, group in groupby(values, key=lambda sample: sample.value):
        run = list(group)
        span = (run[-1].timestamp - run[0].timestamp).total_seconds()
        if len(run) >= FROZEN_MIN_SAMPLES and span >= FROZEN_MIN_SECONDS:
            if is_new(run[-1].timestamp, cut):
                return [_sm_frozen_hit(rule, ctx, run)]
    return []


def _sm_frozen_hit(rule: SignalRule, ctx: WindowContext, run: Sequence[RecentSample]) -> RuleHit:
    evidence = {
        "quantity": SIGNATURE,
        "value": run[0].value,
        "samples": len(run),
        "unit": unit_of(ctx, SIGNATURE) or run[-1].unit,
        "window_start": run[0].timestamp.isoformat(),
        "window_end": run[-1].timestamp.isoformat(),
    }
    headline = (
        f"{entity_label(ctx.graph, ctx.part_id)} shows the same picture for {len(run)} samples"
    )
    return make_hit(rule, ctx, headline=headline, evidence=evidence)
