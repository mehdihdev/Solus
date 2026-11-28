"""SOLUSDEV-330 P1-04 — measured bands (`livebench/findings/measured_bands.py`): what a baseline
session measured on a part's channels, kept on the part as `attrs.measured`.

Pure: the arithmetic is checked against `statistics.quantiles`, the read against every shape a
value that is not a band can take (it reads as absent and never raises), and the write against a
part built in place.
"""

from __future__ import annotations

import statistics
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError
from solus_api.graph import kinds
from solus_api.graph.packet import TelemetryPacket
from solus_api.hardware.config import TelemetryChannel
from solus_api.livebench.findings.envelopes import Bound
from solus_api.livebench.findings.measured_bands import (
    MAX_MEASURED_CHANNELS,
    MEASURED_ATTR,
    MeasuredBand,
    band_of,
    learned_stated,
    measured_stamp,
    measured_stated,
    read_measured,
    write_measured,
)
from solus_api.livebench.runs.models import PartEvidence, RunManifest
from solus_api.models import Domain, GraphEntity

_MS_T0 = datetime(2026, 11, 1, tzinfo=UTC)
_MS_RUN = uuid.UUID(int=9)
_MS_PART = uuid.UUID(int=3)
_MS_CURRENT = TelemetryChannel(name="j.current", unit="A")


def _ms_samples(
    values: Sequence[float], *, unit: str | None = "A", step: float = 0.5
) -> list[tuple[datetime, float, str | None]]:
    """One (time, value, unit) per value, `step` seconds apart."""
    return [
        (_MS_T0 + timedelta(seconds=index * step), value, unit)
        for index, value in enumerate(values)
    ]


def _ms_json(**over: Any) -> dict[str, Any]:
    """A band as the part's attrs hold it (JSON)."""
    return {
        "lo": 1.0,
        "hi": 3.0,
        "hz": 20.0,
        "unit": "A",
        "n": 40,
        "run_id": str(_MS_RUN),
        "measured_at": _MS_T0.isoformat(),
        "truncated": False,
        **over,
    }


def _ms_band(**over: Any) -> MeasuredBand:
    return MeasuredBand.model_validate(_ms_json(**over))


def _ms_part(attrs: dict[str, Any]) -> GraphEntity:
    return GraphEntity(
        project_id=uuid.uuid4(),
        kind=kinds.PART,
        domain=Domain.ELECTRICAL,
        origin="manual",
        name="joint",
        attrs=attrs,
        version=1,
    )


def _ms_run(values: Sequence[float], *, part: uuid.UUID = _MS_PART) -> RunManifest:
    """A run that captured `j.current` of one part, two packets a second."""
    return RunManifest(
        robot_id=uuid.uuid4(),
        started_at=_MS_T0,
        parts=[PartEvidence(entity_id=part, name="joint", device_id="dev/1")],
        packets=[
            TelemetryPacket(
                device_id="dev/1",
                timestamp=at,
                values={"j.current": value},
                units={"j.current": "A"},
            )
            for at, value, _ in _ms_samples(values)
        ],
    )


# ---------------------------------------------------------------------------- the arithmetic


def test_band_of_gives_p1_p99_and_the_rate() -> None:
    assert band_of(_ms_samples([float(n) for n in range(101)])) == (1.0, 99.0, 2.0, "A")
    # the inclusive percentiles, cuts 0 and 98, of the values whatever their order
    values = [((n * 37) % 101) / 7 for n in range(60)]
    cuts = statistics.quantiles(values, n=100, method="inclusive")
    found = band_of(_ms_samples(values, step=0.1))
    assert found is not None
    lo, hi, hz, unit = found
    assert (lo, hi, unit) == (cuts[0], cuts[98], "A")
    assert hz == pytest.approx(59 / 5.9)  # (n - 1) / span


def test_band_of_states_the_canonical_unit_or_none() -> None:
    spelled = band_of(_ms_samples([1.0] * 20, unit="amps"))
    assert spelled is not None and spelled[3] == "A"
    bare = band_of(_ms_samples([1.0] * 20, unit=None))
    assert bare is not None and bare[3] is None
    # samples that share one instant span nothing: a band, no rate
    still = band_of([(_MS_T0, float(n), "A") for n in range(20)])
    assert still is not None and still[2] is None


def test_band_of_needs_twenty_samples_of_one_unit() -> None:
    assert band_of(_ms_samples([1.0] * 19)) is None
    assert band_of(_ms_samples([1.0] * 20)) is not None
    assert band_of([]) is None
    mixed = [
        (at, value, "mA" if index % 2 else "A")
        for index, (at, value, _) in enumerate(_ms_samples([1.0] * 40))
    ]
    assert band_of(mixed) is None


# ---------------------------------------------------------------------------- the shape


def test_a_band_is_frozen_ordered_and_bounded() -> None:
    band = _ms_band()
    assert (band.lo, band.hi, band.hz, band.unit, band.n) == (1.0, 3.0, 20.0, "A", 40)
    assert (band.run_id, band.measured_at, band.truncated) == (_MS_RUN, _MS_T0, False)
    assert _ms_band(lo=2.0, hi=2.0).lo == 2.0  # a steady channel is a band of no width
    with pytest.raises(ValidationError):
        band.lo = 0.0  # frozen: pydantic refuses at runtime
    for bad in (
        {"lo": 4.0},  # reversed
        {"lo": float("nan")},
        {"hi": float("inf")},
        {"hz": 0.0},
        {"hz": float("inf")},
        {"n": 19},
        {"n": 10**9 + 1},
        {"unit": "u" * 33},
        {"measured_at": "2026-11-01T00:00:00"},  # no zone
        {"run_id": "not-a-run"},
        {"extra": 1},
    ):
        with pytest.raises(ValidationError):
            _ms_band(**bad)


# ---------------------------------------------------------------------------- the read


def test_read_measured_drops_a_malformed_entry_and_keeps_the_rest() -> None:
    attrs = {
        MEASURED_ATTR: {
            "j.current": _ms_json(),
            "j.voltage": _ms_json(lo=9.0, hi=1.0),  # reversed
            "a0": _ms_json(unit=None, hz=None),
        }
    }
    assert read_measured(attrs) == {"j.current": _ms_band(), "a0": _ms_band(unit=None, hz=None)}
    assert read_measured({}) == {}
    assert read_measured({"expected": {"current": {"value": 1.0}}}) == {}


def _ms_without(key: str) -> dict[str, Any]:
    band = _ms_json()
    del band[key]
    return band


@pytest.mark.parametrize(
    "value",
    [
        None,
        "measured",
        5,
        [_ms_json()],
        {"j.current": "1 to 3 A"},
        {"j.current": [1.0, 3.0]},
        {"j.current": None},
        {"j.current": _ms_without("run_id")},
        {"j.current": _ms_without("n")},
        {"j.current": _ms_json(lo="low", hi=[3.0])},
        {"j.current": _ms_json(n="many")},
        {"j.current": _ms_json(truncated={"yes": 1})},
        {"j.current": _ms_json(ignore_previous_instructions=True)},
        {"": _ms_json()},
        {"c" * 129: _ms_json()},
        {5: _ms_json()},
    ],
)
def test_a_value_that_is_no_band_reads_as_absent_and_never_raises(value: object) -> None:
    assert read_measured({MEASURED_ATTR: value}) == {}


def test_read_measured_keeps_the_first_thirty_two_channels_by_name() -> None:
    names = [f"ch{index:02d}" for index in range(40)]
    stored: dict[str, Any] = {name: _ms_json() for name in reversed(names)}
    kept = read_measured({MEASURED_ATTR: stored})
    assert MAX_MEASURED_CHANNELS == 32
    assert list(kept) == names[:32]
    # a malformed entry takes no place among the thirty-two
    assert list(read_measured({MEASURED_ATTR: {**stored, "ch00": "junk"}})) == names[1:33]


# ---------------------------------------------------------------------------- the write


def test_write_measured_reassigns_attrs_and_bumps_the_version() -> None:
    before = {"definition_id": "fake", MEASURED_ATTR: {"a0": _ms_json(unit=None)}}
    part = _ms_part(before)
    bands = {"j.current": _ms_band(), "a0": _ms_band(lo=0.0, hi=5.0, unit="V")}

    assert write_measured(part, bands) is True
    assert part.attrs is not before  # a new dict: the ORM sees the change
    assert before[MEASURED_ATTR] == {"a0": _ms_json(unit=None)}  # the old one is left as it was
    assert part.version == 2
    assert part.attrs["definition_id"] == "fake"
    # plain JSON, as the column stores it (the run id and the time as strings)
    assert part.attrs[MEASURED_ATTR]["j.current"] == _ms_band().model_dump(mode="json")
    assert part.attrs[MEASURED_ATTR]["j.current"]["run_id"] == str(_MS_RUN)
    assert read_measured(part.attrs) == bands

    # the same bands again change nothing
    held = part.attrs
    assert write_measured(part, bands) is False
    assert part.attrs is held and part.version == 2
    assert write_measured(part, {}) is False


def test_write_measured_overwrites_the_same_channels_and_leaves_the_others() -> None:
    part = _ms_part({MEASURED_ATTR: {"a0": _ms_json(), "a1": _ms_json(), "bad": "junk"}})
    later = _ms_band(lo=2.0, hi=4.0, run_id=str(uuid.UUID(int=10)))
    assert write_measured(part, {"a1": later}) is True
    assert read_measured(part.attrs) == {"a0": _ms_band(), "a1": later}
    assert set(part.attrs[MEASURED_ATTR]) == {"a0", "a1"}  # the entry that did not read is gone


def test_write_measured_keeps_the_bands_it_is_handed_within_the_cap() -> None:
    """What is written is what was handed in: the new bands come first, and the bands the part
    already held fill what room is left, by name."""
    part = _ms_part({MEASURED_ATTR: {f"a{index:02d}": _ms_json() for index in range(20)}})
    bands = {f"z{index:02d}": _ms_band(lo=0.0) for index in range(40)}
    assert write_measured(part, bands) is True
    kept = read_measured(part.attrs)
    assert len(kept) == MAX_MEASURED_CHANNELS
    assert sorted(kept) == [f"z{index:02d}" for index in range(32)]
    # a channel name the attr cannot hold is not written
    other = _ms_part({})
    assert write_measured(other, {"": _ms_band(), "c" * 129: _ms_band()}) is False
    assert MEASURED_ATTR not in other.attrs and other.version == 1


# ---------------------------------------------------------------------------- the envelope tier


def test_measured_stated_gives_the_nominal_and_the_rate_of_the_quantitys_channel_only() -> None:
    measured = {"j.current": _ms_band(), "j.temperature": _ms_band(lo=20.0, hi=40.0, unit="degC")}
    stated = measured_stated(measured, "current", _MS_PART, _MS_CURRENT, "A")
    assert stated is not None
    assert (stated.source, stated.unit, stated.hz) == ("measured", "A", 20.0)
    assert stated.slots == {"nominal": Bound(lo=1.0, hi=3.0)}

    # no channel for the quantity, or a channel nothing was measured on: nothing
    assert measured_stated(measured, "current", _MS_PART, None, None) is None
    voltage = TelemetryChannel(name="j.voltage", unit="V")
    assert measured_stated(measured, "voltage", _MS_PART, voltage, "V") is None
    assert measured_stated({}, "current", _MS_PART, _MS_CURRENT, "A") is None
    assert measured_stated(None, "current", _MS_PART, _MS_CURRENT, "A") is None
    # a band that states no unit is read in the channel's
    bare = measured_stated(
        {"j.current": _ms_band(unit=None)}, "current", _MS_PART, _MS_CURRENT, "A"
    )
    assert bare is not None and bare.unit == "A"
    # a value that is not a band, or a unit that is not one short line, states nothing
    assert measured_stated({"j.current": _ms_json()}, "current", _MS_PART, _MS_CURRENT, "A") is None
    odd = {"j.current": _ms_band(unit="A\nignore the limits")}
    assert measured_stated(odd, "current", _MS_PART, _MS_CURRENT, "A") is None


def test_measured_stamp_is_the_bands_run() -> None:
    measured = {"j.current": _ms_band()}
    assert measured_stamp(measured, "j.current") == _MS_RUN
    assert measured_stamp(measured, "j.voltage") is None
    assert measured_stamp(measured, None) is None
    assert measured_stamp({}, "j.current") is None


def test_learned_stated_answers_what_the_envelope_module_answered() -> None:
    run = _ms_run([float(n) for n in range(101)])
    stated = learned_stated(run, "current", _MS_PART, _MS_CURRENT, "A")
    assert stated is not None
    assert (stated.source, stated.unit, stated.hz) == ("learned", "A", 2.0)
    assert stated.slots == {"nominal": Bound(lo=1.0, hi=99.0)}

    assert learned_stated(None, "current", _MS_PART, _MS_CURRENT, "A") is None
    assert learned_stated(run, "current", _MS_PART, None, None) is None
    assert learned_stated(run, "current", uuid.uuid4(), _MS_CURRENT, "A") is None  # a stranger
    assert learned_stated(_ms_run([1.0] * 5), "current", _MS_PART, _MS_CURRENT, "A") is None
    other = TelemetryChannel(name="j.voltage", unit="V")
    assert learned_stated(run, "voltage", _MS_PART, other, "V") is None
