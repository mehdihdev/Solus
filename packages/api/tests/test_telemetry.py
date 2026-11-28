"""Telemetry plumbing: ingest → buffer → read (SOLUS-LNK-06).

Covers the ticket acceptance cases with the in-memory buffer + dict resolver (pure, no DB):
attach a sample stream to an entity and read it back, drop unresolved devices, and serve the
W0-07 `get_telemetry` window-summary shape deterministically.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from solus_api.agent.interfaces import TelemetrySummaryView, TelemetryWindow
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.packet import RecentValuesView, TelemetryPacket
from solus_api.graph.resolver import DictEntityResolver
from solus_api.graph.telemetry import IngestedPacket, TelemetryPlumbing

_T0 = datetime(2026, 7, 5, 12, 0, 0, tzinfo=UTC)


def _packet(device: str, offset: float, **values: float) -> TelemetryPacket:
    return TelemetryPacket(
        device_id=device, timestamp=_T0 + timedelta(seconds=offset), values=values
    )


def _plumbing_with(project: uuid.UUID, entity: uuid.UUID, device: str) -> TelemetryPlumbing:
    return TelemetryPlumbing(
        InMemoryTelemetryBuffer(), DictEntityResolver({(project, device): entity})
    )


async def test_ingest_attaches_stream_to_entity_and_reads_back() -> None:
    """Core acceptance: attach a sample stream to an entity, read it back."""
    project, entity = uuid.uuid4(), uuid.uuid4()
    plumbing = _plumbing_with(project, entity, "motor0")
    for i in range(5):
        result = await plumbing.ingest(project, _packet("motor0", i, current_a=1.0 + i))
        assert result.entity_id == entity
        assert result.accepted == 1
        assert result.signals == ["current_a"]

    view = await plumbing.get_recent_values(project, entity)
    assert isinstance(view, RecentValuesView)
    assert view.entity_id == entity
    series = {s.signal: s for s in view.signals}
    assert [p.value for p in series["current_a"].points] == [1.0, 2.0, 3.0, 4.0, 5.0]


async def test_ingest_buffers_every_signal_in_a_packet() -> None:
    project, entity = uuid.uuid4(), uuid.uuid4()
    plumbing = _plumbing_with(project, entity, "d")
    result = await plumbing.ingest(project, _packet("d", 0.0, a=1.0, b=2.0, c=3.0))
    assert result.accepted == 3
    assert result.signals == ["a", "b", "c"]


async def test_ingest_drops_packet_for_unresolved_device() -> None:
    project = uuid.uuid4()
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), DictEntityResolver({}))
    result = await plumbing.ingest(project, _packet("ghost", 0.0, x=1.0))
    assert result.entity_id is None
    assert result.accepted == 0  # dropped, not raised


async def test_get_recent_values_signal_filter() -> None:
    project, entity = uuid.uuid4(), uuid.uuid4()
    plumbing = _plumbing_with(project, entity, "d")
    await plumbing.ingest(project, _packet("d", 0.0, a=1.0, b=2.0))
    view = await plumbing.get_recent_values(project, entity, signals=["a"])
    assert [s.signal for s in view.signals] == ["a"]


async def test_recent_values_view_is_foxglove_serializable() -> None:
    """CON-03 (Foxglove) reads the same feed: the view must be JSON-serializable."""
    project, entity = uuid.uuid4(), uuid.uuid4()
    plumbing = _plumbing_with(project, entity, "d")
    await plumbing.ingest(project, _packet("d", 0.0, a=1.0))
    payload = (await plumbing.get_recent_values(project, entity)).model_dump_json()
    assert '"a"' in payload and str(entity) in payload


async def _seed_progression() -> tuple[TelemetryPlumbing, uuid.UUID]:
    project, entity = uuid.uuid4(), uuid.uuid4()
    plumbing = _plumbing_with(project, entity, "motor0")
    for i in range(10):
        await plumbing.ingest(project, _packet("motor0", i, current_a=1.0 + i))
    return plumbing, project


async def test_get_telemetry_returns_summary_view_with_stats() -> None:
    plumbing, project = await _seed_progression()
    view = await plumbing.get_telemetry(project, TelemetryWindow(duration_seconds=10))
    assert isinstance(view, TelemetrySummaryView)
    assert view.windows  # a progression, not empty
    for w in view.windows:
        assert w.window_start <= w.window_end and w.summary
    stats = view.windows[-1].signals.get("current_a")
    assert stats is not None
    assert set(stats) >= {"mean", "min", "max", "last", "count"}


async def test_get_telemetry_is_a_progression_across_buckets() -> None:
    plumbing, project = await _seed_progression()
    view = await plumbing.get_telemetry(project, TelemetryWindow(duration_seconds=10))
    assert len(view.windows) >= 2  # samples spread across sub-windows


async def test_get_telemetry_is_deterministic_anchored_to_latest_sample() -> None:
    plumbing, project = await _seed_progression()
    v1 = await plumbing.get_telemetry(project, TelemetryWindow(duration_seconds=10))
    v2 = await plumbing.get_telemetry(project, TelemetryWindow(duration_seconds=10))
    assert v1 == v2  # no wall-clock → repeatable


async def test_get_telemetry_signal_filter_narrows_output() -> None:
    plumbing, project = await _seed_progression()
    view = await plumbing.get_telemetry(
        project, TelemetryWindow(duration_seconds=10, signals=["nonexistent"])
    )
    assert view.windows == []  # nothing matches the requested signal


async def test_get_telemetry_empty_buffer_is_empty_progression() -> None:
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), DictEntityResolver({}))
    view = await plumbing.get_telemetry(uuid.uuid4(), TelemetryWindow(duration_seconds=10))
    assert view.windows == []


def test_plumbing_rejects_non_positive_buckets() -> None:
    with pytest.raises(ValueError):
        TelemetryPlumbing(InMemoryTelemetryBuffer(), DictEntityResolver({}), summary_buckets=0)


async def test_get_telemetry_stats_are_correct() -> None:
    project, entity = uuid.uuid4(), uuid.uuid4()
    plumbing = _plumbing_with(project, entity, "d")
    # all within one bucket window (duration large enough to bucket together at the end)
    for i, v in enumerate([2.0, 4.0, 6.0]):
        await plumbing.ingest(project, _packet("d", 100 + i * 0.01, load=v))
    view = await plumbing.get_telemetry(project, TelemetryWindow(duration_seconds=1))
    # find the signal stats in whichever bucket holds them
    stats = next(w.signals["load"] for w in view.windows if "load" in w.signals)
    assert stats["min"] == 2.0 and stats["max"] == 6.0
    assert stats["mean"] == 4.0 and stats["last"] == 6.0 and stats["count"] == 3.0


# ── SOLUSDEV-72: device-keyed recent values for UNRESOLVED devices ──────────────


async def test_unresolved_packet_lands_in_the_device_ring() -> None:
    project = uuid.uuid4()
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), DictEntityResolver({}))
    for i in range(3):
        await plumbing.ingest(project, _packet("serial:arm", i, qvel=float(i)))
    view = await plumbing.get_device_recent(project, "serial:arm")
    assert view.device_id == "serial:arm"
    assert view.resolved_entity_id is None
    series = {s.signal: s for s in view.signals}
    assert [p.value for p in series["qvel"].points] == [0.0, 1.0, 2.0]


async def test_resolved_devices_read_through_with_entity_id_not_the_ring() -> None:
    project, entity = uuid.uuid4(), uuid.uuid4()
    plumbing = _plumbing_with(project, entity, "motor0")
    await plumbing.ingest(project, _packet("motor0", 0.0, a=1.0))
    view = await plumbing.get_device_recent(project, "motor0")
    # The device view reads the entity buffer after resolution.
    assert view.resolved_entity_id == entity
    assert [p.value for p in view.signals[0].points] == [1.0]


async def test_device_ring_caps_distinct_devices_drop_new() -> None:
    project = uuid.uuid4()
    plumbing = TelemetryPlumbing(
        InMemoryTelemetryBuffer(), DictEntityResolver({}), unresolved_device_cap=2
    )
    for name in ("d1", "d2", "d3"):
        await plumbing.ingest(project, _packet(name, 0.0, v=1.0))
    assert (await plumbing.get_device_recent(project, "d1")).signals
    assert (await plumbing.get_device_recent(project, "d2")).signals
    assert (await plumbing.get_device_recent(project, "d3")).signals == []  # dropped, not grown


async def test_device_ring_is_project_scoped() -> None:
    project_a, project_b = uuid.uuid4(), uuid.uuid4()
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), DictEntityResolver({}))
    await plumbing.ingest(project_a, _packet("serial:arm", 0.0, v=1.0))
    assert (await plumbing.get_device_recent(project_a, "serial:arm")).signals
    assert (await plumbing.get_device_recent(project_b, "serial:arm")).signals == []


async def test_device_ring_bounds_samples_and_limit_narrows_reads() -> None:
    project = uuid.uuid4()
    plumbing = TelemetryPlumbing(
        InMemoryTelemetryBuffer(), DictEntityResolver({}), unresolved_samples_cap=4
    )
    for i in range(10):
        await plumbing.ingest(project, _packet("dev", i, v=float(i)))
    view = await plumbing.get_device_recent(project, "dev")
    points = view.signals[0].points
    assert [p.value for p in points] == [6.0, 7.0, 8.0, 9.0]  # bounded ring, oldest evicted
    narrowed = await plumbing.get_device_recent(project, "dev", limit=2)
    assert [p.value for p in narrowed.signals[0].points] == [8.0, 9.0]


async def test_device_ring_clears_when_the_device_resolves() -> None:
    # The RBT-05 transition: stream while unresolved, then the entity gets linked.
    project, entity = uuid.uuid4(), uuid.uuid4()
    resolver = DictEntityResolver({})
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), resolver)
    await plumbing.ingest(project, _packet("serial:arm", 0.0, qvel=1.0))
    assert (await plumbing.get_device_recent(project, "serial:arm")).signals

    resolver._mapping[(project, "serial:arm")] = entity  # RBT-05 confirms the link
    await plumbing.ingest(project, _packet("serial:arm", 1.0, qvel=2.0))

    view = await plumbing.get_device_recent(project, "serial:arm")
    assert view.resolved_entity_id == entity
    assert [p.value for p in view.signals[0].points] == [2.0]  # no stale pre-link sample


class _RecordingResolver:
    """A resolver that keeps the `source` each lookup carried (SOLUSDEV-322 P5-T2)."""

    def __init__(self, entity: uuid.UUID) -> None:
        self.entity = entity
        self.sources: list[str | None] = []

    async def resolve(
        self, project_id: uuid.UUID, device_id: str, *, source: str | None = None
    ) -> uuid.UUID | None:
        self.sources.append(source)
        return self.entity


async def test_ingest_forwards_the_session_source_to_the_resolver() -> None:
    """`ingest(..., source=<provider>)` is how a sim session's packets reach a part's alias rows;
    a real session (no source) and `get_device_recent` resolve by `external_ref` alone."""
    project, entity = uuid.uuid4(), uuid.uuid4()
    resolver = _RecordingResolver(entity)
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), resolver)

    assert (
        await plumbing.ingest(project, _packet("world/arm/elbow", 0.0, q=1.0))
    ).entity_id == entity
    result = await plumbing.ingest(project, _packet("world/arm/elbow", 1.0, q=2.0), source="sim-a")
    assert result.entity_id == entity and result.accepted == 1
    await plumbing.get_device_recent(project, "world/arm/elbow")

    assert resolver.sources == [None, "sim-a", None]


# ── SOLUSDEV-330 P3: the ingest seam (a placed packet, the capture sink after resolution) ──


class _TelFailingBuffer(InMemoryTelemetryBuffer):
    """A buffer whose every write raises (its store is down)."""

    async def append(self, *args: object, **kwargs: object) -> None:
        raise RuntimeError("the buffer is down")


class _TelFailingResolver:
    async def resolve(
        self, project_id: uuid.UUID, device_id: str, *, source: str | None = None
    ) -> uuid.UUID | None:
        raise RuntimeError("the resolver's database is down")


def _tel_sink(plumbing: TelemetryPlumbing) -> list[IngestedPacket]:
    """Every `IngestedPacket` the plumbing hands its capture sink."""
    seen: list[IngestedPacket] = []
    plumbing.capture_sink = seen.append
    return seen


async def test_an_offset_places_the_packet_in_the_entity_buffer_and_returns_it() -> None:
    project, entity = uuid.uuid4(), uuid.uuid4()
    plumbing = _plumbing_with(project, entity, "board")
    sent = _packet("board", 0.0, v=1.0)

    result = await plumbing.ingest(project, sent, offset=timedelta(seconds=-30))

    placed = _T0 - timedelta(seconds=30)
    assert result.packet.timestamp == placed and result.packet.values == {"v": 1.0}
    assert sent.timestamp == _T0  # the producer's packet is not touched
    view = await plumbing.get_recent_values(project, entity)
    assert [point.timestamp for point in view.signals[0].points] == [placed]


async def test_an_offset_places_an_unresolved_packet_in_the_device_ring() -> None:
    project = uuid.uuid4()
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), DictEntityResolver({}))

    result = await plumbing.ingest(project, _packet("raw", 0.0, v=1.0), offset=timedelta(hours=2))

    assert result.entity_id is None and result.packet.timestamp == _T0 + timedelta(hours=2)
    view = await plumbing.get_device_recent(project, "raw")
    assert [point.timestamp for point in view.signals[0].points] == [_T0 + timedelta(hours=2)]


async def test_no_offset_stores_as_sent_and_returns_the_same_packet() -> None:
    """The `POST /bench/telemetry` path passes no offset: the packet is stored as sent."""
    project, entity = uuid.uuid4(), uuid.uuid4()
    plumbing = _plumbing_with(project, entity, "board")
    sent = _packet("board", 5.0, v=2.0)

    result = await plumbing.ingest(project, sent)

    assert result.packet is sent
    view = await plumbing.get_recent_values(project, entity)
    assert [point.timestamp for point in view.signals[0].points] == [sent.timestamp]


async def test_the_sink_gets_one_ingested_packet_a_packet_after_resolution() -> None:
    project, entity, session = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    resolver = _RecordingResolver(entity)
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), resolver)
    seen = _tel_sink(plumbing)
    sent = _packet("world/arm/elbow", 0.0, q=1.0)

    await plumbing.ingest(project, sent, session_id=session, offset=timedelta(seconds=3))
    await plumbing.ingest(project, sent, session_id=session, source="sim-a")

    placed, as_sent = seen
    assert placed == IngestedPacket(
        project,
        session,
        sent.model_copy(update={"timestamp": _T0 + timedelta(seconds=3)}),
        _T0,
        entity,
        None,
    )
    assert as_sent == IngestedPacket(project, session, sent, None, entity, "sim-a")
    assert resolver.sources == [None, "sim-a"]  # the sink ran after each lookup


async def test_a_resolver_that_raises_records_nothing() -> None:
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), _TelFailingResolver())
    seen = _tel_sink(plumbing)

    with pytest.raises(RuntimeError):
        await plumbing.ingest(uuid.uuid4(), _packet("board", 0.0, v=1.0), session_id=uuid.uuid4())

    assert seen == []


async def test_a_buffer_that_raises_after_the_sink_still_recorded() -> None:
    project, entity = uuid.uuid4(), uuid.uuid4()
    plumbing = TelemetryPlumbing(_TelFailingBuffer(), DictEntityResolver({(project, "d"): entity}))
    seen = _tel_sink(plumbing)

    with pytest.raises(RuntimeError):
        await plumbing.ingest(project, _packet("d", 0.0, v=1.0), session_id=uuid.uuid4())

    assert [item.entity_id for item in seen] == [entity]


async def test_a_sink_that_raises_is_logged_and_the_ingest_goes_on(
    caplog: pytest.LogCaptureFixture,
) -> None:
    project, entity = uuid.uuid4(), uuid.uuid4()
    plumbing = _plumbing_with(project, entity, "d")

    def broken(item: IngestedPacket) -> None:
        raise ValueError("the capture is broken")

    plumbing.capture_sink = broken
    with caplog.at_level("WARNING", logger="solus_api.graph.telemetry"):
        result = await plumbing.ingest(project, _packet("d", 0.0, v=1.0), session_id=uuid.uuid4())

    assert result.accepted == 1
    assert f"project={project}" in caplog.text and "ValueError" in caplog.text
