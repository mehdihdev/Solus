"""SOLUSDEV-330 P5 review, entry 27 — a measured band in the part views (`bench_part_views`): a
channel's band is never drawn twice: once through its quantity's envelope when the part declares
that exact channel for the quantity, else as a channel row (`_bpv_channel_bands`). A declared
channel's band that its envelope leaves out (a higher source owns the nominal, or another unit)
is drawn nowhere (round 2, R5: the doc says so).

The seed is the fake arm (`test_bench_part_views`); its first part declares `servo1.<quantity>`
for position, commanded position, current, temperature and voltage, and no measure.
"""

from __future__ import annotations

import uuid
from typing import Any, Final

from fixtures.fake_arm import LIMITS
from solus_api.livebench.bench_part_view_types import PartViewBound, PartViewRow
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_part_views import _bpv_patch, _bpv_read, _bpv_row, _bpv_seed
from test_measure_envelopes import _tme_configure

_BVM_BAND: Final[dict[str, Any]] = {
    "n": 40,
    "run_id": str(uuid.uuid4()),
    "measured_at": "2026-11-04T09:00:00+00:00",
}


def _bvm_measured(row: PartViewRow) -> list[PartViewBound]:
    return [bound for bound in row.bands if bound.source == "measured"]


async def test_an_undeclared_measure_with_a_measured_band_shows_as_a_channel_row(
    db: AsyncSession,
) -> None:
    """A camera that declares no brightness channel streams the bare `brightness`: no envelope
    can carry its band, so the band is its own channel row."""
    bench = await _bpv_seed(db)
    part = bench.arm.parts[0]
    measured = {"brightness": {**_BVM_BAND, "lo": 30.0, "hi": 70.0, "hz": 5.0, "unit": "%"}}
    await _bpv_patch(db, part, measured=measured)

    row = _bpv_row(await _bpv_read(db, bench.project), part)

    assert _bvm_measured(row) == [
        PartViewBound(
            slot="nominal", channel="brightness", lo=30.0, hi=70.0, unit="%", source="measured"
        ),
        PartViewBound(slot="rate", channel="brightness", hz=5.0, source="measured"),
    ]


async def test_a_declared_measure_shows_its_band_once_through_its_envelope(
    db: AsyncSession,
) -> None:
    bench = await _bpv_seed(db)
    part = bench.arm.parts[0]
    await _tme_configure(db, bench.project, part, LIMITS, (("cam.brightness", "%"),), version=1)
    measured = {"cam.brightness": {**_BVM_BAND, "lo": 30.0, "hi": 70.0, "unit": "%"}}
    await _bpv_patch(db, part, measured=measured)

    row = _bpv_row(await _bpv_read(db, bench.project), part)

    assert _bvm_measured(row) == [
        PartViewBound(
            slot="nominal", quantity="brightness", lo=30.0, hi=70.0, unit="%", source="measured"
        ),
    ]


async def test_a_band_on_another_channel_of_a_declared_quantity_keeps_its_channel_row(
    db: AsyncSession,
) -> None:
    """The part declares `servo1.temperature` and `cam.brightness`; bands on `aux.temperature`
    and on the bare `brightness` are not the declared channels, so their envelopes do not carry
    them and each stays a channel row; the band on `servo1.temperature` is the envelope's."""
    bench = await _bpv_seed(db)
    part = bench.arm.parts[0]
    declared = (("servo1.temperature", "degC"), ("cam.brightness", "%"))
    await _tme_configure(db, bench.project, part, LIMITS, declared, version=1)
    measured = {
        "servo1.temperature": {**_BVM_BAND, "lo": 20.0, "hi": 45.0, "unit": "degC"},
        "aux.temperature": {**_BVM_BAND, "lo": 25.0, "hi": 30.0, "unit": "degC"},
        "brightness": {**_BVM_BAND, "lo": 10.0, "hi": 20.0, "unit": "%"},
    }
    await _bpv_patch(db, part, measured=measured)

    row = _bpv_row(await _bpv_read(db, bench.project), part)

    bounds = _bvm_measured(row)
    assert (
        PartViewBound(
            slot="nominal", quantity="temperature", lo=20.0, hi=45.0, unit="degC", source="measured"
        )
        in bounds
    )
    rows = sorted((b.channel, b.lo, b.hi) for b in bounds if b.channel is not None)
    assert rows == [("aux.temperature", 25.0, 30.0), ("brightness", 10.0, 20.0)]
    assert len(bounds) == 3


async def test_a_declared_channels_band_under_a_higher_nominal_is_drawn_nowhere(
    db: AsyncSession,
) -> None:
    """R5: the sim's expected point owns the nominal of `temperature`; the measured band on the
    declared `servo1.temperature` is left out of the envelope and gets no channel row."""
    bench = await _bpv_seed(db)
    part = bench.arm.parts[0]
    declared = (("servo1.temperature", "degC"),)
    await _tme_configure(db, bench.project, part, LIMITS, declared, version=1)
    expected = {"temperature": {"value": 30.0, "unit": "degC", "sim_result_id": str(uuid.uuid4())}}
    measured = {"servo1.temperature": {**_BVM_BAND, "lo": 20.0, "hi": 45.0, "unit": "degC"}}
    await _bpv_patch(db, part, measured=measured, expected=expected)

    row = _bpv_row(await _bpv_read(db, bench.project), part)

    nominals = [b for b in row.bands if b.slot == "nominal" and b.quantity == "temperature"]
    assert [(b.source, b.lo, b.hi) for b in nominals] == [("sim", 30.0, 30.0)]
    assert _bvm_measured(row) == [] and not any(b.channel for b in row.bands)


async def test_a_declared_channels_band_in_another_unit_is_drawn_nowhere(
    db: AsyncSession,
) -> None:
    bench = await _bpv_seed(db)
    part = bench.arm.parts[0]
    await _tme_configure(db, bench.project, part, LIMITS, (("cam.brightness", "%"),), version=1)
    measured = {"cam.brightness": {**_BVM_BAND, "lo": 30.0, "hi": 70.0, "unit": "lx"}}
    await _bpv_patch(db, part, measured=measured)

    row = _bpv_row(await _bpv_read(db, bench.project), part)

    assert _bvm_measured(row) == [] and not any(b.channel for b in row.bands)
