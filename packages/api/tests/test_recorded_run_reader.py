"""SOLUSDEV-330 P4-15: `RecordedRunReader`, a run's signals read from where the run keeps them
(P4 spec 1.12; docs/api/bench-runs.md, "Reading a run's signals").

Three sources: the overview for a whole-run window at a width the overview can draw, the
full-rate segments for any other window of a run that has them, the sample (the manifest) for a
run with none. Segments are written here with the MCAP writer as the recorder lays them out. The
unit cases hand the reader a fake fetch; the database cases read through `segment_fetcher`, the
system-view fetch every caller builds with the session in hand.
"""

from __future__ import annotations

import io
import math
import uuid
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from conftest import create_project
from fastapi import FastAPI
from httpx import AsyncClient
from mcap.writer import CompressionType, Writer
from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.codec import encode_json
from solus_api.graph.packet import TelemetryPacket
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.livebench.runs import run_signal_reader, run_visibility
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import RecordedPacket, RunManifest, RunSummary
from solus_api.livebench.runs.recording_reader import iter_segment
from solus_api.livebench.runs.recording_types import OverviewRow, RecordingSegment, RunRecording
from solus_api.livebench.runs.run_signal_reader import (
    ManifestSignalReader,
    RecordedRunReader,
    recorded_origin,
    segment_fetcher,
)
from solus_api.livebench.runs.run_signal_types import RunSignalReader
from solus_api.models import Artifact, Domain, GraphEntity
from solus_api.services.artifacts import RECORDING_TOOL, create_artifact
from sqlalchemy.ext.asyncio import AsyncSession
from test_in_graph import _Team, _team
from test_run_subject import _hide

_TRD_START = datetime(2026, 11, 19, 9, 0, tzinfo=UTC)
_TRD_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_TRD_ELBOW, _TRD_WRIST = uuid.UUID(int=0x7701), uuid.UUID(int=0x7702)
_TRD_SERVO_A, _TRD_SERVO_B, _TRD_LOOSE = "servo A", "servo B", "BOARD-0001"


def _trd_packet(device: str, ms: int) -> TelemetryPacket:
    """`device`'s position at `ms` from the start: the value is `ms / 100`."""
    return TelemetryPacket(
        device_id=device,
        timestamp=_TRD_START + timedelta(milliseconds=ms),
        values={"position": ms / 100},
        units={"position": "deg"},
    )


def _trd_ramp(device: str, from_ms: int, to_ms: int, step_ms: int = 100) -> list[TelemetryPacket]:
    return [_trd_packet(device, ms) for ms in range(from_ms, to_ms, step_ms)]


def _trd_segment(packets: Sequence[TelemetryPacket]) -> bytes:
    """One segment as the recorder writes it: a json channel a device, `log_time` the packet's."""
    stream = io.BytesIO()
    writer = Writer(stream, chunk_size=1024 * 1024, compression=CompressionType.ZSTD)
    writer.start(profile="", library="test")
    schema = writer.register_schema(name="solus.TelemetryPacket", encoding="jsonschema", data=b"{}")
    channels: dict[str, int] = {}
    for packet in sorted(packets, key=lambda one: one.timestamp):
        if packet.device_id not in channels:
            channels[packet.device_id] = writer.register_channel(
                topic=packet.device_id, message_encoding="json", schema_id=schema
            )
        ns = (packet.timestamp - _TRD_EPOCH) // timedelta(microseconds=1) * 1000
        data = encode_json(packet).encode()
        writer.add_message(
            channel_id=channels[packet.device_id], log_time=ns, data=data, publish_time=ns
        )
    writer.finish()
    return stream.getvalue()


def _trd_row(
    packets: Sequence[TelemetryPacket], index: int, artifact: uuid.UUID
) -> tuple[RecordingSegment, bytes]:
    data = _trd_segment(packets)
    times = [packet.timestamp for packet in packets]
    row = RecordingSegment(
        artifact_id=artifact,
        index=index,
        from_at=min(times),
        to_at=max(times),
        message_count=len(packets),
        bytes=len(data),
    )
    return row, data


class _TrdFetch:
    """A `SegmentFetch` over segments held in memory; it counts each fetch, and an id it does not
    hold is refused as `fetch_artifact_bytes` refuses an unknown artifact."""

    def __init__(self) -> None:
        self.held: dict[uuid.UUID, bytes] = {}
        self.fetched: list[uuid.UUID] = []

    def hold(self, packets: Sequence[TelemetryPacket], index: int = 0) -> RecordingSegment:
        row, data = _trd_row(packets, index, uuid.uuid4())
        self.held[row.artifact_id] = data
        return row

    async def __call__(self, project_id: uuid.UUID, artifact_id: uuid.UUID) -> bytes:
        self.fetched.append(artifact_id)
        if artifact_id not in self.held:
            raise APIError(404, "not_found", "Artifact not found")
        return self.held[artifact_id]


def _trd_parts() -> list[dict[str, Any]]:
    return [
        {"entity_id": str(_TRD_ELBOW), "name": "elbow", "device_id": _TRD_SERVO_A},
        {"entity_id": str(_TRD_WRIST), "name": "wrist", "device_id": _TRD_SERVO_B},
    ]


def _trd_manifest(
    *,
    packets: Sequence[TelemetryPacket] = (),
    segments: Sequence[RecordingSegment] = (),
    overview: Sequence[OverviewRow] = (),
    bucket_ms: int = 0,
    devices: Sequence[str] = (_TRD_SERVO_A, _TRD_SERVO_B),
) -> RunManifest:
    return RunManifest.model_validate(
        {
            "subject": {"kind": "parts", "part_ids": [str(_TRD_ELBOW), str(_TRD_WRIST)]},
            "started_at": _TRD_START,
            "parts": _trd_parts(),
            "packets": [packet.model_dump() for packet in packets],
            "devices": list(devices),
            "overview_bucket_ms": bucket_ms,
            "overview": [row.model_dump() for row in overview],
            "segments": [row.model_dump() for row in segments],
        }
    )


def _trd_record(ended_ms: int | None = None) -> GraphEntity:
    ended = None if ended_ms is None else _TRD_START + timedelta(milliseconds=ended_ms)
    info = RunSummary.model_validate(
        {
            "id": uuid.uuid4(),
            "subject": {"kind": "parts", "part_ids": [str(_TRD_ELBOW), str(_TRD_WRIST)]},
            "name": "a sweep",
            "origin": "live",
            "status": "completed",
            "started_at": _TRD_START,
            "ended_at": ended,
        }
    )
    return run_store.new_record(uuid.uuid4(), info, uuid.uuid4())


def _trd_overview_row(device: str, buckets: int, bucket_ms: int) -> OverviewRow:
    """Bucket i holds low i and high i + 0.5."""
    return OverviewRow(
        device_id=device,
        signal="position",
        unit="deg",
        count=buckets,
        first_at=_TRD_START,
        last_at=_TRD_START + timedelta(milliseconds=(buckets - 1) * bucket_ms),
        min=0.0,
        max=buckets - 0.5,
        lo=[float(i) for i in range(buckets)],
        hi=[i + 0.5 for i in range(buckets)],
    )


async def _trd_window(
    reader: RunSignalReader, record: GraphEntity, manifest: RunManifest, **over: Any
) -> Any:
    asked: dict[str, Any] = {
        "part_ids": [_TRD_ELBOW],
        "signals": None,
        "from_ms": None,
        "to_ms": None,
        "points": 600,
        **over,
    }
    return await reader.window(record, manifest, **asked)


class _TrdSpy:
    """`iter_segment` as the reader calls it, keeping the device set of every call."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.devices: list[frozenset[str]] = []
        real = iter_segment

        def spy(data: bytes, **kwargs: Any) -> Iterator[RecordedPacket]:
            self.devices.append(kwargs["devices"])
            return real(data, **kwargs)

        monkeypatch.setattr(run_signal_reader, "iter_segment", spy)


# ------------------------------------------------------------------------------ the three sources


def test_the_recorded_reader_is_a_run_signal_reader() -> None:
    reader: RunSignalReader = RecordedRunReader(_TrdFetch())
    assert isinstance(reader, RecordedRunReader)


async def test_a_whole_run_window_at_a_width_the_overview_draws_reads_the_overview() -> None:
    """A run whose servo streamed for its first 300 s of 700: at the default 600 points the
    requested bucket (1,167 ms) is at least the overview's (1,000 ms), so the overview's buckets
    fold onto it, min of lo and max of hi, and no segment is fetched."""
    fetch = _TrdFetch()
    segment = fetch.hold(_trd_ramp(_TRD_SERVO_A, 0, 300_000, 1000))
    row = _trd_overview_row(_TRD_SERVO_A, 300, 1000)
    manifest = _trd_manifest(segments=[segment], overview=[row], bucket_ms=1000)

    window = await _trd_window(RecordedRunReader(fetch), _trd_record(700_000), manifest)

    width = math.ceil((700_000 + 1) / 600)
    assert (window.source, window.bucket_ms, window.from_ms, window.to_ms) == (
        "overview",
        width,
        0,
        700_000,
    )
    folded: dict[int, tuple[float, float]] = {}
    for i in range(300):
        low, high = folded.get(i * 1000 // width, (math.inf, -math.inf))
        folded[i * 1000 // width] = (min(low, float(i)), max(high, i + 0.5))
    (series,) = window.series
    assert (series.part_id, series.device_id, series.unit) == (_TRD_ELBOW, _TRD_SERVO_A, "deg")
    assert series.t_ms == [k * width for k in sorted(folded)]
    assert series.lo == [folded[k][0] for k in sorted(folded)]
    assert series.hi == [folded[k][1] for k in sorted(folded)]
    assert (window.truncated, window.t0, fetch.fetched) == (False, None, [])


async def test_a_whole_run_window_finer_than_the_overview_reads_the_recording() -> None:
    fetch = _TrdFetch()
    segment = fetch.hold(_trd_ramp(_TRD_SERVO_A, 0, 300_000, 1000))
    row = _trd_overview_row(_TRD_SERVO_A, 300, 1000)
    manifest = _trd_manifest(segments=[segment], overview=[row], bucket_ms=1000)

    window = await _trd_window(
        RecordedRunReader(fetch), _trd_record(700_000), manifest, points=2000
    )

    assert window.source == "recording" and window.bucket_ms < 1000
    assert fetch.fetched == [segment.artifact_id]
    (series,) = window.series
    assert series.lo[0] == 0.0 and series.hi[-1] == 2990.0  # every full-rate sample is read
    assert window.truncated is False


async def test_a_zoomed_window_reads_only_the_segments_it_overlaps() -> None:
    fetch = _TrdFetch()
    segments = [
        fetch.hold(_trd_ramp(_TRD_SERVO_A, 60_000 * n, 60_000 * (n + 1)), n) for n in range(3)
    ]
    manifest = _trd_manifest(segments=segments, packets=_trd_ramp(_TRD_SERVO_A, 0, 180_000, 5000))

    window = await _trd_window(
        RecordedRunReader(fetch), _trd_record(180_000), manifest, from_ms=70_000, to_ms=100_000
    )

    assert window.source == "recording"
    assert fetch.fetched == [segments[1].artifact_id]
    (series,) = window.series
    assert series.t_ms[0] == 70_000 and series.t_ms[-1] <= 100_000
    assert series.lo[0] == 700.0  # the full rate: the sample holds one packet in 50
    assert max(series.hi) == 1000.0


async def test_two_windows_of_a_run_whose_sample_starts_early_count_from_one_origin() -> None:
    """A lagging clock: the sample's first packet is 2 s before `started_at`. Every window of
    the run counts from `recorded_origin`, whatever packets it decodes."""
    fetch = _TrdFetch()
    early = _trd_ramp(_TRD_SERVO_A, -2000, 30_000)
    manifest = _trd_manifest(segments=[fetch.hold(early)], packets=early[::10])
    reader, record = RecordedRunReader(fetch), _trd_record(30_000)
    origin = _TRD_START - timedelta(seconds=2)
    assert recorded_origin(manifest) == origin

    first = await _trd_window(reader, record, manifest, from_ms=0, to_ms=10_000, points=10)
    second = await _trd_window(reader, record, manifest, from_ms=10_000, to_ms=20_000, points=10)

    assert first.t0 == second.t0 == origin
    assert first.series[0].lo[0] == -20.0  # the packet at the origin
    assert second.series[0].t_ms[0] == 10_000 and second.series[0].lo[0] == 80.0


async def test_a_run_with_no_segments_reads_its_sample_exactly_as_before() -> None:
    fetch = _TrdFetch()
    packets = [*_trd_ramp(_TRD_SERVO_A, 0, 5000), *_trd_ramp(_TRD_SERVO_B, 0, 5000)]
    manifest = _trd_manifest(packets=packets)
    record = _trd_record(5000)
    recorded, plain = RecordedRunReader(fetch), ManifestSignalReader()

    asks: list[dict[str, Any]] = [{}, {"from_ms": 1000, "to_ms": 2000, "points": 5}]
    for over in [*asks, {"part_ids": []}]:
        assert await _trd_window(recorded, record, manifest, **over) == await _trd_window(
            plain, record, manifest, **over
        )
    one = await recorded.channel_samples(record, manifest, _TRD_SERVO_A, "position")
    assert one == await plain.channel_samples(record, manifest, _TRD_SERVO_A, "position")
    keys = [(_TRD_SERVO_A, "position"), (_TRD_SERVO_B, "position")]
    many = await recorded.samples_of_channels(record, manifest, keys)
    assert many == await plain.samples_of_channels(record, manifest, keys)
    assert many[keys[0]] == one and len(one.values) == 50
    assert fetch.fetched == []


# ------------------------------------------------------------------------------ what is decoded


async def test_samples_decode_only_the_devices_of_the_keys_asked_in_one_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spy = _TrdSpy(monkeypatch)
    fetch = _TrdFetch()
    every = [_TRD_SERVO_A, _TRD_SERVO_B, _TRD_LOOSE]
    segments = [
        fetch.hold([p for d in every for p in _trd_ramp(d, 60_000 * n, 60_000 * (n + 1))], n)
        for n in range(2)
    ]
    manifest = _trd_manifest(segments=segments, devices=every)
    reader, record = RecordedRunReader(fetch), _trd_record(120_000)

    one = await reader.channel_samples(record, manifest, _TRD_SERVO_A, "position")
    assert spy.devices == [frozenset({_TRD_SERVO_A})] * 2
    assert len(one.values) == 1200 and one.values[:2] == (0.0, 1.0)
    assert (one.unit, one.mixed_units, one.truncated) == ("deg", False, False)
    assert one.first_at == _TRD_START and one.last_at == _TRD_START + timedelta(seconds=119.9)

    spy.devices.clear()
    fetch.fetched.clear()
    keys = [(_TRD_SERVO_A, "position"), (_TRD_SERVO_B, "position"), (_TRD_SERVO_A, "absent")]
    many = await reader.samples_of_channels(record, manifest, keys)
    assert spy.devices == [frozenset({_TRD_SERVO_A, _TRD_SERVO_B})] * 2
    assert fetch.fetched == [segment.artifact_id for segment in segments]  # each segment once
    assert [len(many[key].values) for key in keys] == [1200, 1200, 0]
    assert many[keys[0]] == one

    capped = await reader.samples_of_channels(record, manifest, keys[:1], limit=100)
    assert len(capped[keys[0]].values) == 100 and capped[keys[0]].truncated is True


async def test_a_window_decodes_only_the_asked_parts_devices(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spy = _TrdSpy(monkeypatch)
    fetch = _TrdFetch()
    every = [_TRD_SERVO_A, _TRD_SERVO_B, _TRD_LOOSE]
    segment = fetch.hold([p for d in every for p in _trd_ramp(d, 0, 10_000)])
    manifest = _trd_manifest(segments=[segment], devices=every)
    reader, record = RecordedRunReader(fetch), _trd_record(10_000)

    window = await _trd_window(reader, record, manifest, from_ms=1000, points=10)
    assert spy.devices == [frozenset({_TRD_SERVO_A})]
    assert [series.device_id for series in window.series] == [_TRD_SERVO_A]

    spy.devices.clear()
    unknown = await _trd_window(reader, record, manifest, part_ids=[uuid.uuid4()], from_ms=1000)
    assert unknown.series == [] and spy.devices == []  # no part: nothing decoded, never all


async def test_a_missing_segment_marks_the_window_and_the_samples_truncated() -> None:
    fetch = _TrdFetch()
    kept = fetch.hold(_trd_ramp(_TRD_SERVO_A, 0, 60_000), 0)
    lost, _ = _trd_row(_trd_ramp(_TRD_SERVO_A, 60_000, 120_000), 1, uuid.uuid4())
    manifest = _trd_manifest(segments=[kept, lost])
    reader, record = RecordedRunReader(fetch), _trd_record(120_000)

    window = await _trd_window(reader, record, manifest, from_ms=1000, points=10)
    samples = await reader.channel_samples(record, manifest, _TRD_SERVO_A, "position")

    assert window.truncated is True and window.series[0].lo[0] == 10.0
    assert samples.truncated is True and len(samples.values) == 600


async def test_more_messages_than_a_window_reads_mark_it_truncated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(run_signal_reader, "WINDOW_READ_MAX", 50)
    fetch = _TrdFetch()
    manifest = _trd_manifest(segments=[fetch.hold(_trd_ramp(_TRD_SERVO_A, 0, 30_000))])
    reader, record = RecordedRunReader(fetch), _trd_record(30_000)

    cut = await _trd_window(reader, record, manifest, from_ms=0, to_ms=30_000, points=10)
    whole = await _trd_window(reader, record, manifest, from_ms=0, to_ms=4000, points=10)

    assert cut.truncated is True and max(cut.series[0].hi) == 49.0  # the first 50 only
    assert whole.truncated is False


# ------------------------------------------------------------------------------ the database


async def _trd_segment_artifact(
    db: AsyncSession, app: FastAPI, project: uuid.UUID, user: uuid.UUID, data: bytes
) -> uuid.UUID:
    artifact = await create_artifact(
        db,
        app.state.artifact_store,
        project_id=project,
        created_by=user,
        data=data,
        media_type="application/x-mcap",
        source_tool=RECORDING_TOOL,
        tool_call_id=None,
    )
    artifact.retained = True
    await db.commit()
    return artifact.id


async def _trd_entity(db: AsyncSession, project: uuid.UUID, name: str, kind: str) -> uuid.UUID:
    entity = GraphEntity(
        project_id=project, kind=kind, domain=Domain.ELECTRICAL, origin="manual", name=name
    )
    db.add(entity)
    await db.commit()
    return entity.id


async def _trd_filed(
    db: AsyncSession, app: FastAPI, team: _Team, manifest: RunManifest, subject: dict[str, Any]
) -> GraphEntity:
    """A finished live run of Alice's, a recording of a real session."""
    info = RunSummary.model_validate(
        {
            "id": uuid.uuid4(),
            "robot_id": manifest.robot_id,
            "subject": subject,
            "name": "a sweep",
            "origin": "live",
            "status": "completed",
            "started_at": _TRD_START,
            "ended_at": _TRD_START + timedelta(seconds=60),
        }
    )
    record = run_store.new_record(team.project_id, info, team.alice_id, real=True)
    db.add(record)
    await db.flush()
    store = app.state.artifact_store
    recording = RunRecording(mode="full", segments=manifest.segments)  # the recorder's own list
    await run_store.save(
        db, store, record, info, manifest, team.alice_id, final=True, recording=recording
    )
    return record


async def test_a_teammate_never_decodes_a_hidden_parts_or_a_recorder_only_device(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A robot's run of a part Bob may see, a part Alice keeps out of the graph, and a loose
    board no part is (the recorder's alone). Bob's reads decode only the part he may see, read
    through the visible manifest and the system-view fetch; Alice's decode her own."""
    spy = _TrdSpy(monkeypatch)
    team = await _team(client, alice_headers, bob_headers)
    bob = uuid.UUID(team.bob["id"])
    robot = await _trd_entity(db, team.project_id, "arm", kinds.PHYSICAL_ROBOT)
    shown = await _trd_entity(db, team.project_id, "elbow", kinds.PART)
    secret = await _trd_entity(db, team.project_id, "gripper", kinds.PART)
    await _hide(db, team.alice_id, secret)
    every = [_TRD_SERVO_A, _TRD_SERVO_B, _TRD_LOOSE]
    data = _trd_segment([p for d in every for p in _trd_ramp(d, 0, 10_000)])
    artifact = await _trd_segment_artifact(db, app, team.project_id, team.alice_id, data)
    row, _ = _trd_row([p for d in every for p in _trd_ramp(d, 0, 10_000)], 0, artifact)
    subject = {"kind": "robot", "root_id": str(robot), "part_ids": [str(shown), str(secret)]}
    stored = RunManifest.model_validate(
        {
            "robot_id": str(robot),
            "subject": subject,
            "started_at": _TRD_START,
            "parts": [
                {"entity_id": str(shown), "name": "elbow", "device_id": _TRD_SERVO_A},
                {"entity_id": str(secret), "name": "gripper", "device_id": _TRD_SERVO_B},
            ],
            "devices": every,
            "segments": [row.model_dump()],
        }
    )
    record = await _trd_filed(db, app, team, stored, subject)
    ttl = app.state.settings.artifact_ttl_seconds

    async def read(viewer: uuid.UUID) -> tuple[Any, Any]:
        with bind_scope(GraphReadScope(team.project_id, viewer_id=viewer)):
            entity = await run_store.record(db, team.project_id, record.id)
            manifest = await run_visibility.load_visible(
                db, app.state.artifact_store, entity, viewer, ttl
            )
            reader = RecordedRunReader(
                segment_fetcher(
                    db, app.state.artifact_store, entity, user_id=viewer, ttl_seconds=ttl
                )
            )
            window = await reader.window(
                entity,
                manifest,
                part_ids=[shown, secret],
                signals=None,
                from_ms=1000,
                to_ms=None,
                points=10,
            )
            every_device = await reader.window(
                entity, manifest, part_ids=[], signals=None, from_ms=1000, to_ms=None, points=10
            )
            return window, every_device

    his, his_all = await read(bob)
    assert spy.devices == [frozenset({_TRD_SERVO_A})] * 2
    assert {s.device_id for s in [*his.series, *his_all.series]} == {_TRD_SERVO_A}
    assert his.truncated is False

    spy.devices.clear()
    hers, hers_all = await read(team.alice_id)
    assert spy.devices == [frozenset({_TRD_SERVO_A, _TRD_SERVO_B}), frozenset(every)]
    assert {s.device_id for s in hers_all.series} == set(every)


async def test_a_segment_of_another_project_or_deleted_is_a_missing_segment(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """`segment_fetcher` reads in the system view, so the run's own reader gets the bytes; a row
    naming another project's artifact or a deleted one is refused by `fetch_artifact_bytes` and
    the window reads it as missing."""
    team = await _team(client, alice_headers, bob_headers)
    other = await create_project(client, alice_headers, team.team)
    packets = [_trd_ramp(_TRD_SERVO_A, 20_000 * n, 20_000 * (n + 1)) for n in range(3)]
    owners = [team.project_id, uuid.UUID(other["id"]), team.project_id]
    ids = [
        await _trd_segment_artifact(db, app, owner, team.alice_id, _trd_segment(batch))
        for owner, batch in zip(owners, packets, strict=True)
    ]
    rows = [_trd_row(batch, n, ids[n])[0] for n, batch in enumerate(packets)]
    manifest = _trd_manifest(segments=rows, devices=[_TRD_SERVO_A])
    record = _trd_record(60_000)
    record.project_id = team.project_id
    # the record lists all three, as the recorder wrote them: the fetch refuses the rows' own
    record.attrs = {
        **record.attrs,
        "recording": RunRecording(mode="full", segments=rows).model_dump(mode="json"),
    }
    ttl = app.state.settings.artifact_ttl_seconds
    reader = RecordedRunReader(
        segment_fetcher(
            db, app.state.artifact_store, record, user_id=team.alice_id, ttl_seconds=ttl
        )
    )

    first = await _trd_window(reader, record, manifest, from_ms=0, to_ms=19_000, points=10)
    second = await _trd_window(reader, record, manifest, from_ms=21_000, to_ms=39_000)
    assert (first.truncated, len(first.series)) == (False, 1)
    assert (second.truncated, second.series) == (True, [])

    deleted = await db.get(Artifact, ids[2])
    assert deleted is not None
    deleted.deleted_at = _TRD_START
    await db.commit()
    third = await _trd_window(reader, record, manifest, from_ms=41_000, to_ms=59_000)
    assert (third.truncated, third.series) == (True, [])
