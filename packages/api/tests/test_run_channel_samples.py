"""SOLUSDEV-330 P1 and P4: a read's channel samples (`run_channel_samples`), moved out of
`run_signal_reader` when that module reached its 800-line cap (P4 review round 3). One pass
over the packets collects each wanted (device, signal), at most `limit` each, all of them
under one shared budget. Pure: no database."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from solus_api.graph.packet import TelemetryPacket
from solus_api.livebench.runs.models import RunManifest
from solus_api.livebench.runs.run_channel_samples import (
    SAMPLES_READ_MAX,
    SampleBudget,
    channel_collectors,
    collect_packets,
    collected_samples,
    manifest_channel_samples,
    manifest_samples_of_channels,
)

_TRCS_START = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)


def _trcs_packet(device: str, at_ms: int, unit: str = "V", **values: float) -> TelemetryPacket:
    return TelemetryPacket(
        device_id=device,
        timestamp=_TRCS_START + timedelta(milliseconds=at_ms),
        values=values,
        units={name: unit for name in values},
    )


def _trcs_manifest(packets: list[TelemetryPacket]) -> RunManifest:
    return RunManifest.model_validate(
        {
            "robot_id": uuid.UUID(int=1),
            "started_at": _TRCS_START,
            "packets": [packet.model_dump() for packet in packets],
        }
    )


def test_the_read_budget_is_thirty_two_channels_of_ten_minutes_at_100_hz() -> None:
    assert SAMPLES_READ_MAX == 32 * 10 * 60 * 100


def test_each_key_keeps_its_values_in_order_with_its_first_and_last_time() -> None:
    manifest = _trcs_manifest(
        [_trcs_packet("board", ms, volts=float(ms), amps=1.0) for ms in (0, 100, 200)]
    )

    got = manifest_samples_of_channels(manifest, [("board", "volts")], 10, False)

    samples = got[("board", "volts")]
    assert samples.values == (0.0, 100.0, 200.0)
    assert (samples.first_at, samples.last_at) == (
        _TRCS_START,
        _TRCS_START + timedelta(milliseconds=200),
    )
    assert (samples.unit, samples.mixed_units, samples.truncated) == ("V", False, False)


def test_the_limit_cuts_a_channel_and_marks_it_truncated() -> None:
    manifest = _trcs_manifest([_trcs_packet("board", ms, volts=float(ms)) for ms in range(5)])

    samples = manifest_channel_samples(manifest, "board", "volts", 2, False)

    assert (samples.values, samples.truncated) == ((0.0, 1.0), True)


def test_a_key_with_no_values_answers_empty_and_the_runs_truncation_carries() -> None:
    manifest = _trcs_manifest([_trcs_packet("board", 0, volts=1.0)])

    samples = manifest_channel_samples(manifest, "other", "volts", 10, True)

    assert (samples.values, samples.first_at, samples.unit) == ((), None, None)
    assert samples.truncated is True


def test_two_units_on_one_channel_are_mixed_and_the_first_is_stated() -> None:
    manifest = _trcs_manifest(
        [_trcs_packet("board", 0, "V", volts=1.0), _trcs_packet("board", 1, "mV", volts=2.0)]
    )

    samples = manifest_channel_samples(manifest, "board", "volts", 10, False)

    assert (samples.unit, samples.mixed_units) == ("V", True)


def test_every_collector_of_one_read_shares_one_budget() -> None:
    """Two channels of 10 values under a budget of 15: the first packets fill both until the
    budget is spent; both are marked truncated."""
    keys = [("board", "a"), ("board", "b")]
    budget = SampleBudget(15)
    held = channel_collectors(keys, 100, budget)

    collect_packets((_trcs_packet("board", ms, a=1.0, b=2.0) for ms in range(10)), held)

    got = collected_samples(keys, held, False)
    assert sum(len(got[key].values) for key in keys) == 15
    assert budget.spent
    assert {got[key].truncated for key in keys} == {True}


def test_a_negative_budget_or_limit_keeps_nothing() -> None:
    held = channel_collectors([("board", "a")], -1, SampleBudget(-5))

    collect_packets([_trcs_packet("board", 0, a=1.0)], held)

    assert collected_samples([("board", "a")], held, False)[("board", "a")].values == ()
