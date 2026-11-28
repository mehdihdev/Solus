"""SOLUSDEV-330 P1-09: `ManifestSignalReader`, the P1 reader behind `RunSignalReader`
(docs/api/bench-runs.md, "Reading a run's signals"). It reads `manifest.packets` and maps a
device to its part through `manifest.parts`; nothing here touches the database."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from solus_api.livebench.runs.models import RunManifest, RunSummary
from solus_api.livebench.runs.run_signal_reader import ManifestSignalReader, manifest_part_channels
from solus_api.livebench.runs.run_signal_types import RunSignalReader
from solus_api.livebench.runs.store import new_record
from solus_api.models import GraphEntity

_RSR_START = datetime(2026, 11, 2, 9, 0, tzinfo=UTC)
_RSR_ROBOT = uuid.UUID(int=1)
_RSR_ELBOW = uuid.UUID(int=2)
_RSR_WRIST = uuid.UUID(int=3)


def _rsr_packet(
    device: str, at_ms: int, units: dict[str, str] | None = None, **values: float
) -> Any:
    return {
        "device_id": device,
        "timestamp": _RSR_START + timedelta(milliseconds=at_ms),
        "values": values,
        "units": units if units is not None else {name: "deg" for name in values},
    }


def _rsr_manifest(packets: list[Any]) -> RunManifest:
    return RunManifest.model_validate(
        {
            "robot_id": _RSR_ROBOT,
            "started_at": _RSR_START,
            "parts": [
                {"entity_id": _RSR_ELBOW, "name": "elbow", "device_id": "arm/elbow"},
                {"entity_id": _RSR_WRIST, "name": "wrist", "device_id": "arm/wrist"},
            ],
            "packets": packets,
        }
    )


def _rsr_record(status: str = "completed") -> GraphEntity:
    info = RunSummary.model_validate(
        {
            "id": uuid.uuid4(),
            "robot_id": _RSR_ROBOT,
            "name": "a sweep",
            "origin": "live",
            "status": status,
            "started_at": _RSR_START,
        }
    )
    return new_record(uuid.uuid4(), info, uuid.uuid4())


def _rsr_ramp(device: str = "arm/elbow", count: int = 100) -> list[Any]:
    """`count` samples 10 ms apart: position n at n * 10 ms."""
    return [_rsr_packet(device, n * 10, position=float(n)) for n in range(count)]


async def _window(manifest: RunManifest, **overrides: Any) -> Any:
    wanted: dict[str, Any] = {
        "part_ids": [],
        "signals": None,
        "from_ms": None,
        "to_ms": None,
        "points": 10,
        **overrides,
    }
    return await ManifestSignalReader().window(_rsr_record(), manifest, **wanted)


def test_the_manifest_reader_is_a_run_signal_reader() -> None:
    reader: RunSignalReader = ManifestSignalReader()
    assert callable(reader.window) and callable(reader.channel_samples)


async def test_window_buckets_a_channel_into_at_most_points_buckets_with_min_and_max() -> None:
    window = await _window(_rsr_manifest(_rsr_ramp()), points=10)

    assert (window.source, window.truncated) == ("manifest", False)
    assert (window.from_ms, window.to_ms, window.bucket_ms) == (0, 990, 100)
    (series,) = window.series
    assert (series.part_id, series.device_id, series.signal) == (
        _RSR_ELBOW,
        "arm/elbow",
        "position",
    )
    assert series.unit == "deg"
    assert series.t_ms == [n * 100 for n in range(10)]
    assert series.lo == [float(n * 10) for n in range(10)]
    assert series.hi == [float(n * 10 + 9) for n in range(10)]


async def test_window_never_returns_more_buckets_than_points() -> None:
    manifest = _rsr_manifest(_rsr_ramp(count=997))
    for points in (1, 7, 200):
        (series,) = (await _window(manifest, points=points)).series
        assert 0 < len(series.t_ms) <= points
        assert (min(series.lo), max(series.hi)) == (0.0, 996.0)


async def test_window_honours_from_ms_and_to_ms() -> None:
    window = await _window(_rsr_manifest(_rsr_ramp()), from_ms=200, to_ms=399, points=2)

    assert (window.from_ms, window.to_ms, window.bucket_ms) == (200, 399, 100)
    (series,) = window.series
    assert series.t_ms == [200, 300]
    assert (series.lo, series.hi) == ([20.0, 30.0], [29.0, 39.0])


async def test_window_honours_part_ids_and_signals() -> None:
    packets = [
        _rsr_packet("arm/elbow", 0, position=1.0, current=0.2),
        _rsr_packet("arm/wrist", 10, position=2.0),
        _rsr_packet("loose/board", 20, position=3.0),
    ]
    manifest = _rsr_manifest(packets)

    everything = await _window(manifest)
    assert [(s.device_id, s.signal, s.part_id) for s in everything.series] == [
        ("arm/elbow", "current", _RSR_ELBOW),
        ("arm/elbow", "position", _RSR_ELBOW),
        ("arm/wrist", "position", _RSR_WRIST),
        ("loose/board", "position", None),
    ]
    wrist = await _window(manifest, part_ids=[_RSR_WRIST])
    assert [(s.device_id, s.signal) for s in wrist.series] == [("arm/wrist", "position")]
    current = await _window(manifest, signals=["current"])
    assert [(s.device_id, s.signal) for s in current.series] == [("arm/elbow", "current")]
    neither = await _window(manifest, part_ids=[_RSR_WRIST], signals=["current"])
    assert neither.series == [] and neither.truncated is False


async def test_window_caps_the_series_at_64_and_says_so() -> None:
    packets = [
        _rsr_packet("arm/elbow", n, units={}, **{f"signal{index:02d}": 1.0 for index in range(70)})
        for n in range(2)
    ]
    window = await _window(_rsr_manifest(packets))

    assert window.truncated is True
    assert [series.signal for series in window.series] == [f"signal{n:02d}" for n in range(64)]
    assert window.series[0].unit is None


async def test_a_run_with_no_packets_gives_an_empty_window() -> None:
    window = await _window(_rsr_manifest([]), from_ms=50)

    assert (window.from_ms, window.to_ms, window.series, window.truncated) == (50, 50, [], False)


async def test_channel_samples_are_the_values_with_first_and_last_time_and_the_unit() -> None:
    packets = [
        _rsr_packet("arm/elbow", 30, units={"temperature": "°C"}, temperature=31.0),
        _rsr_packet("arm/elbow", 10, units={"temperature": "degC"}, temperature=30.0),
        _rsr_packet("arm/elbow", 20, units={}, temperature=30.5),
        _rsr_packet("arm/wrist", 40, units={"temperature": "K"}, temperature=300.0),
    ]
    samples = await ManifestSignalReader().channel_samples(
        _rsr_record(), _rsr_manifest(packets), "arm/elbow", "temperature"
    )

    assert samples.values == (31.0, 30.0, 30.5)
    assert samples.first_at == _RSR_START + timedelta(milliseconds=10)
    assert samples.last_at == _RSR_START + timedelta(milliseconds=30)
    assert (samples.unit, samples.mixed_units, samples.truncated) == ("degC", False, False)


async def test_channel_samples_say_when_the_units_are_mixed_or_absent() -> None:
    mixed = [
        _rsr_packet("arm/elbow", 0, units={"current": "A"}, current=1.0),
        _rsr_packet("arm/elbow", 10, units={"current": "mA"}, current=900.0),
    ]
    reader = ManifestSignalReader()

    seen = await reader.channel_samples(_rsr_record(), _rsr_manifest(mixed), "arm/elbow", "current")
    assert (seen.unit, seen.mixed_units) == ("A", True)
    bare = [_rsr_packet("arm/elbow", 0, units={}, current=1.0)]
    unitless = await reader.channel_samples(
        _rsr_record(), _rsr_manifest(bare), "arm/elbow", "current"
    )
    assert (unitless.unit, unitless.mixed_units) == (None, False)


async def test_channel_samples_take_truncated_from_the_summary_status_and_the_limit() -> None:
    manifest = _rsr_manifest(_rsr_ramp(count=5))
    reader = ManifestSignalReader()

    cut_short = await reader.channel_samples(
        _rsr_record("truncated"), manifest, "arm/elbow", "position"
    )
    assert cut_short.truncated is True and len(cut_short.values) == 5
    limited = await reader.channel_samples(
        _rsr_record(), manifest, "arm/elbow", "position", limit=3
    )
    assert (limited.values, limited.truncated) == ((0.0, 1.0, 2.0), True)


async def test_an_unknown_device_or_signal_gives_no_samples() -> None:
    manifest = _rsr_manifest(_rsr_ramp(count=5))
    reader = ManifestSignalReader()

    for device, signal in (("arm/shoulder", "position"), ("arm/elbow", "torque")):
        samples = await reader.channel_samples(_rsr_record(), manifest, device, signal)
        assert samples.values == ()
        assert (samples.first_at, samples.last_at, samples.unit) == (None, None, None)
        assert (samples.mixed_units, samples.truncated) == (False, False)


async def test_window_keeps_samples_stamped_before_started_at() -> None:
    packets = [
        _rsr_packet("arm/elbow", -10_000, position=1.0),
        _rsr_packet("arm/elbow", -5_000, position=5.0),
        _rsr_packet("arm/elbow", 1_000, position=3.0),
    ]

    window = await _window(_rsr_manifest(packets), points=10)

    (series,) = window.series
    assert (window.from_ms, window.to_ms) == (0, 11_000)  # from the earliest sample
    assert series.t_ms[0] == 0 and all(at >= 0 for at in series.t_ms)
    assert sum(len(series.t_ms) for series in window.series) == 3
    assert (min(series.lo), max(series.hi)) == (1.0, 5.0)
    assert window.t0 == _RSR_START - timedelta(seconds=10)  # what its times count from


async def test_a_window_states_its_origin_only_when_that_is_not_the_runs_start() -> None:
    """`t0` is where `t_ms`, `from_ms` and `to_ms` count from. A run whose samples all came at
    or after `started_at` counts from `started_at` and states none; so does an empty run."""
    on_time = await _window(_rsr_manifest(_rsr_ramp(count=5)))
    empty = await _window(_rsr_manifest([]))
    mixed = await _window(
        _rsr_manifest(
            [
                _rsr_packet("arm/elbow", -86_400_000, position=1.0),  # a replayed log
                _rsr_packet("arm/wrist", 2_000, position=2.0),  # a live board
            ]
        ),
        points=2000,
    )

    assert (on_time.t0, empty.t0) == (None, None)
    assert mixed.t0 == _RSR_START - timedelta(days=1)
    live = next(series for series in mixed.series if series.device_id == "arm/wrist")
    assert mixed.t0 + timedelta(milliseconds=live.t_ms[0]) <= _RSR_START + timedelta(seconds=2)
    assert live.t_ms[0] > 86_000_000  # a day after the origin, not two seconds after it


async def test_a_run_whose_samples_all_came_before_started_at_still_has_a_window() -> None:
    replayed = [_rsr_packet("arm/elbow", n * 10 - 86_400_000, position=float(n)) for n in range(5)]

    window = await _window(_rsr_manifest(replayed), points=50)  # 1 ms buckets

    (series,) = window.series
    assert series.t_ms == [0, 10, 20, 30, 40]
    assert series.lo == [0.0, 1.0, 2.0, 3.0, 4.0]


async def test_a_parts_channels_are_listed_whatever_their_time() -> None:
    packets = [
        _rsr_packet("arm/elbow", -86_400_000, position=1.0, current=0.1),
        _rsr_packet("arm/elbow", 5, units={}, **{f"signal{n:02d}": 1.0 for n in range(70)}),
        _rsr_packet("arm/wrist", 10, position=2.0),
    ]
    manifest = _rsr_manifest(packets)

    elbow = await manifest_part_channels(manifest, _RSR_ELBOW)

    names = ["current", "position", *(f"signal{n:02d}" for n in range(70))]
    assert elbow == [(name, "arm/elbow") for name in sorted(names)]  # past 64 too
    assert await manifest_part_channels(manifest, _RSR_WRIST) == [("position", "arm/wrist")]
    assert await manifest_part_channels(manifest, uuid.uuid4()) == []


async def test_each_small_read_hands_the_event_loop_back() -> None:
    manifest = _rsr_manifest(_rsr_ramp(count=50))
    reader, record = ManifestSignalReader(), _rsr_record()
    ticks = 0

    async def ticker() -> None:
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0)

    task = asyncio.ensure_future(ticker())
    await asyncio.sleep(0)
    before = ticks
    for _ in range(10):
        await reader.channel_samples(record, manifest, "arm/elbow", "position")
        await reader.window(
            record, manifest, part_ids=[], signals=None, from_ms=None, to_ms=None, points=5
        )
        await manifest_part_channels(manifest, _RSR_ELBOW)
    task.cancel()

    assert ticks - before >= 30  # the loop ran between every read


async def test_a_large_manifest_reads_the_same_off_the_loop() -> None:
    manifest = _rsr_manifest(_rsr_ramp(count=5000))

    window = await _window(manifest, points=50)
    (series,) = window.series
    assert len(series.t_ms) == 50 and (series.lo[0], series.hi[-1]) == (0.0, 4999.0)
    samples = await ManifestSignalReader().channel_samples(
        _rsr_record(), manifest, "arm/elbow", "position"
    )
    assert len(samples.values) == 5000
