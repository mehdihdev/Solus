"""SOLUSDEV-330 P1-04 — measured bands: what a baseline session measured on a part's channels,
kept on the part as `attrs.measured`, and the two tiers of the envelope that read a baseline.

`attrs.measured` is `{<channel name, 1..128 characters>: MeasuredBand JSON}`, at most
`MAX_MEASURED_CHANNELS` channels a part. The key is Solus-owned (`connectors/runtime.py`): the
baseline service writes it through `write_measured`, a re-sync keeps it and a connector can
neither set nor clear it. What the attr holds is read as untrusted all the same: an entry that
is not a band reads as absent (`read_measured` never raises), and past the cap the first
channels by name are the ones kept.

The envelope reads a band as its `measured` tier (`measured_stated`: the nominal band and the
expected rate of the quantity's channel, confidence 0.6, under every stated source and over the
`learned` tier). `learned_stated` is that last tier, the percentiles of the baseline run's own
packets; both share one arithmetic (`band_of`).

This module imports `envelopes`; `envelopes` imports it inside its functions only.
"""

from __future__ import annotations

import logging
import statistics
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Any, Final, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    ValidationError,
    model_validator,
)

from solus_api.graph.packet import MAX_SIGNAL_NAME_LEN
from solus_api.livebench.findings.envelopes import (
    MAX_UNIT_CHARS,
    MIN_LEARNED_SAMPLES,
    _Stated,
    _stating,
    canonical_unit,
)

if TYPE_CHECKING:
    from solus_api.hardware.config import TelemetryChannel
    from solus_api.livebench.runs.models import RunManifest
    from solus_api.livebench.runs.run_signal_types import ChannelSamples
    from solus_api.models import GraphEntity

logger = logging.getLogger("solus.livebench.findings.measured_bands")

MEASURED_ATTR: Final = "measured"
MAX_MEASURED_CHANNELS: Final = 32

#: (lo, hi, hz, unit) of one channel's samples (`band_of`, `band_of_samples`).
type ChannelBand = tuple[float, float, float | None, str | None]
#: A baseline run's bands by (device id, channel name), read from every sample of its recording.
type ChannelBands = Mapping[tuple[str, str], ChannelBand]


class MeasuredBand(BaseModel):
    """What a baseline session measured on one channel: the band its values stayed in (p1 to
    p99), the rate it streamed at (None when the samples spanned no time), the unit in its
    canonical spelling, how many samples say so, and the run they came from. `truncated`: that
    run's capture was cut, so the band saw only its start."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lo: FiniteFloat
    hi: FiniteFloat
    hz: Annotated[FiniteFloat, Field(gt=0)] | None = None
    unit: str | None = Field(default=None, max_length=MAX_UNIT_CHARS)
    n: int = Field(ge=MIN_LEARNED_SAMPLES, le=10**9)
    run_id: UUID
    measured_at: AwareDatetime
    truncated: bool = False

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.lo > self.hi:
            raise ValueError("a band's lo must not be above its hi")
        return self


def band_of(
    samples: Sequence[tuple[datetime, float, str | None]],
) -> ChannelBand | None:
    """(lo, hi, hz, unit) of one channel's samples, each (time, value, the unit it states): p1 and
    p99 of the values (the inclusive percentiles), the rate they came at — `(n - 1) / span`, None
    when they span no time — and the one unit they state, in its canonical spelling (None when
    none states any). None under `MIN_LEARNED_SAMPLES` samples or with two units among them."""
    stated = {spelled for _, _, raw in samples if (spelled := canonical_unit(raw))}
    if len(samples) < MIN_LEARNED_SAMPLES or len(stated) > 1:
        return None
    times = sorted(at for at, _, _ in samples)
    values = [value for _, value, _ in samples]
    return _band(values, times[0], times[-1], next(iter(stated), None))


def _band(
    values: Sequence[float], first_at: datetime, last_at: datetime, unit: str | None
) -> ChannelBand:
    """p1 and p99 (inclusive) of `values`, `(n - 1) / span` (None over no span) and `unit`."""
    cuts = statistics.quantiles(values, n=100, method="inclusive")
    span = (last_at - first_at).total_seconds()
    hz = (len(values) - 1) / span if span > 0 else None
    return cuts[0], cuts[98], hz, unit


def band_of_samples(samples: ChannelSamples) -> ChannelBand | None:
    """(lo, hi, hz, unit) of a channel's samples as a run reader reads them (every sample of a
    recording, not its thinned sample): p1 and p99 inclusive, hz = (n - 1) / (last_at -
    first_at), the samples' one unit. None under `MIN_LEARNED_SAMPLES` samples, with two units,
    or without times."""
    if samples.mixed_units or samples.first_at is None or samples.last_at is None:
        return None
    if len(samples.values) < MIN_LEARNED_SAMPLES:
        return None
    return _band(samples.values, samples.first_at, samples.last_at, samples.unit)


def _channel_name(name: object) -> bool:
    """Whether `name` can key a band: a string of 1 to `MAX_SIGNAL_NAME_LEN` characters."""
    return isinstance(name, str) and 0 < len(name) <= MAX_SIGNAL_NAME_LEN


def _as_band(raw: object) -> MeasuredBand | None:
    """`raw` as a band; None for anything that does not read as one."""
    if isinstance(raw, MeasuredBand):
        return raw
    try:
        return MeasuredBand.model_validate(raw)
    except ValidationError:
        return None


def read_measured(attrs: Mapping[str, Any]) -> dict[str, MeasuredBand]:
    """The bands `attrs.measured` holds, by channel name: the first `MAX_MEASURED_CHANNELS` that
    read, in name order. A value that is not a mapping is no bands, and an entry that is not a
    band under a channel name (wrong types, a missing field, a list, a string) is absent while
    the rest are kept. Never raises: the attr is data, whoever wrote it."""
    held = attrs.get(MEASURED_ATTR)
    if not isinstance(held, Mapping):
        return {}
    found: dict[str, MeasuredBand] = {}
    names = sorted(name for name in held if _channel_name(name))
    for name in names:
        band = _as_band(held[name])
        if band is not None:
            found[name] = band
        if len(found) == MAX_MEASURED_CHANNELS:
            break
    if len(found) < len(names) and len(found) < MAX_MEASURED_CHANNELS:
        logger.debug("measured bands left out, they do not read count=%s", len(names) - len(found))
    return found


def write_measured(part: GraphEntity, bands: Mapping[str, MeasuredBand]) -> bool:
    """Put `bands` on the part's `attrs.measured`, over the bands it holds: a channel in `bands`
    is overwritten and the others stay. `attrs` is reassigned, never edited in place, and
    `version` bumped, as every writer of a part's attrs does; the caller flushes and publishes.
    False, with the part untouched, when its bands already read as that.

    At most `MAX_MEASURED_CHANNELS` are kept: the bands handed in first (their first by name),
    then the held ones by name while there is room — so what a caller hands in within the cap is
    what is written. An entry the part held that did not read is not written back."""
    names = sorted(name for name in bands if _channel_name(name))[:MAX_MEASURED_CHANNELS]
    held = read_measured(part.attrs)
    room = MAX_MEASURED_CHANNELS - len(names)
    staying = [name for name in sorted(held) if name not in names][:room]
    merged = {name: bands[name] if name in names else held[name] for name in (*staying, *names)}
    if merged == held:
        return False
    stored = {name: merged[name].model_dump(mode="json") for name in sorted(merged)}
    part.attrs = {**part.attrs, MEASURED_ATTR: stored}
    part.version += 1
    return True


def measured_stated(
    measured: Mapping[str, Any] | None,
    quantity: str,
    part_id: UUID,
    channel: TelemetryChannel | None,
    channel_unit: str | None,
) -> _Stated | None:
    """What a baseline session measured on the part's channel for the quantity, as the nominal
    band, and the rate it streamed at, in the unit the band states or else the channel's
    (`channel_unit`, already bounded). Nothing without the channel or a band on it: a band on
    another channel says nothing of this quantity, and a value that is not a band says nothing."""
    band = (measured or {}).get(channel.name) if channel is not None else None
    if not isinstance(band, MeasuredBand):
        return None
    picks = {("nominal", "lo"): band.lo, ("nominal", "hi"): band.hi}
    unit = band.unit if band.unit is not None else channel_unit
    return _stating("measured", unit, picks, part_id=part_id, quantity=quantity, hz=band.hz)


def measured_stamp(measured: Mapping[str, Any] | None, channel_name: str | None) -> UUID | None:
    """The run the channel's band was measured in — what an envelope built from the band is
    stamped with; None without the channel or a band on it."""
    band = (measured or {}).get(channel_name) if channel_name is not None else None
    return band.run_id if isinstance(band, MeasuredBand) else None


def learned_stated(
    manifest: RunManifest | None,
    quantity: str,
    part_id: UUID,
    channel: TelemetryChannel | None,
    channel_unit: str | None,
    bands: ChannelBands | None = None,
) -> _Stated | None:
    """p1 / p99 of what the baseline run measured on the part's channel, as the nominal band, and
    the rate it streamed at, in the unit the packets state or else the channel's (`channel_unit`,
    already bounded). Nothing without the channel, the part in the run, enough samples
    (`MIN_LEARNED_SAMPLES`) or one unit across them. `bands`, given for a baseline with a
    full-rate recording, are read instead of the run's (thinned) sample: `bands[(device,
    channel)]`, nothing when it holds no band for it.

    ponytail: scans the run's packets per (part, quantity); the cache is what makes that once
    per baseline."""
    if manifest is None or channel is None:
        return None
    device = next((p.device_id for p in manifest.parts if p.entity_id == part_id), None)
    if device is None:
        return None
    found = (
        bands.get((device, channel.name))
        if bands is not None
        else band_of(
            [
                (packet.timestamp, packet.values[channel.name], packet.units.get(channel.name))
                for packet in manifest.packets
                if packet.device_id == device and channel.name in packet.values
            ]
        )
    )
    if found is None:
        return None
    lo, hi, hz, unit = found
    picks = {("nominal", "lo"): lo, ("nominal", "hi"): hi}
    stated_in = unit if unit is not None else channel_unit
    return _stating("learned", stated_in, picks, part_id=part_id, quantity=quantity, hz=hz)
