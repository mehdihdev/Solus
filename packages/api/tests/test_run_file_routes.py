"""SOLUSDEV-330 P4-16: a run's files (P4 spec 1.11; docs/api/bench-runs.md, "A run's files").

`GET /bench/runs/{run_id}/window`, `/recording`, `/manifest` and `/sensors/{artifact_id}`: the
window through `RecordedRunReader`, the export one MCAP rewritten for the caller from the visible
manifest's segments and devices, the manifest download the visible manifest's bytes, a sensor
file only when the visible manifest lists it. The two downloads emit `bench.run_exported` and
commit it. Segments are written here with the MCAP writer as the recorder lays them out.
"""

from __future__ import annotations

import asyncio
import io
import threading
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import IO, Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from mcap.reader import make_reader
from solus_api.graph import kinds
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.livebench.runs import run_file_routes, run_visibility
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import RunManifest, RunSummary, encode_manifest
from solus_api.livebench.runs.recording_reader import (
    ReadTally,
    RecordingRewrite,
    iter_segment,
)
from solus_api.livebench.runs.recording_types import RecordingSegment, RunRecording
from solus_api.livebench.runs.run_signal_types import SignalWindow
from solus_api.models import DataEvent, User
from solus_api.services.artifacts import RUN_SENSOR_TOOL, create_artifact
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from test_in_graph import _Team, _team
from test_recorded_run_reader import (
    _TRD_LOOSE,
    _TRD_SERVO_A,
    _TRD_SERVO_B,
    _TRD_START,
    _trd_entity,
    _trd_overview_row,
    _trd_ramp,
    _trd_row,
    _trd_segment,
    _trd_segment_artifact,
)

_TRF_DEVICES = (_TRD_SERVO_A, _TRD_SERVO_B, _TRD_LOOSE)
_TRF_NAME = "Elbow sweep: #1/2"
_TRF_SAFE = "Elbow sweep_ _1_2"
_TRF_SENSOR = b"\xff\xd8 a camera frame"
#: Every segment holds 100 packets a device: 10 s at 100 ms.
_TRF_PER_SEGMENT = 100


@dataclass(frozen=True)
class _TrfRun:
    """A run Alice recorded of a robot's elbow and wrist, with a loose board no part is."""

    team: _Team
    run: uuid.UUID
    robot: uuid.UUID
    elbow: uuid.UUID
    wrist: uuid.UUID
    segments: tuple[RecordingSegment, ...]
    sensor: uuid.UUID

    def url(self, *path: str, run: uuid.UUID | None = None) -> str:
        return self.team.url("bench", "runs", str(run or self.run), *path)


async def _trf_segments(
    db: AsyncSession, app: FastAPI, team: _Team, count: int, devices: Sequence[str]
) -> list[RecordingSegment]:
    """`count` stored segments of 10 s each, every device at 100 ms."""
    rows = []
    for index in range(count):
        batch = [p for d in devices for p in _trd_ramp(d, 10_000 * index, 10_000 * (index + 1))]
        artifact = await _trd_segment_artifact(
            db, app, team.project_id, team.alice_id, _trd_segment(batch)
        )
        rows.append(_trd_row(batch, index, artifact)[0])
    return rows


async def _trf_sensor(db: AsyncSession, app: FastAPI, team: _Team) -> uuid.UUID:
    artifact = await create_artifact(
        db,
        app.state.artifact_store,
        project_id=team.project_id,
        created_by=team.alice_id,
        data=_TRF_SENSOR,
        media_type="image/jpeg",
        source_tool=RUN_SENSOR_TOOL,  # a recorded camera file, as `run_video_filing` keeps it
        tool_call_id=None,
    )
    artifact.retained = True
    await db.commit()
    return artifact.id


def _trf_manifest(
    robot: uuid.UUID,
    parts: Sequence[tuple[uuid.UUID, str, str]],
    segments: Sequence[RecordingSegment],
    sensors: Sequence[uuid.UUID] = (),
) -> RunManifest:
    return RunManifest.model_validate(
        {
            "robot_id": str(robot),
            "subject": _trf_subject(robot, [part for part, _, _ in parts]),
            "started_at": _TRD_START,
            "parts": [
                {"entity_id": str(part), "name": name, "device_id": device}
                for part, name, device in parts
            ],
            "devices": list(_TRF_DEVICES),
            "overview_bucket_ms": 1000,
            "overview": [_trd_overview_row(d, 20, 1000).model_dump() for d in _TRF_DEVICES],
            "segments": [row.model_dump() for row in segments],
            "sensors": [
                {
                    "artifact_id": str(sensor),
                    "timestamp": _TRD_START,
                    "kind": "camera",
                    "device_id": _TRD_SERVO_A,
                }
                for sensor in sensors
            ],
        }
    )


def _trf_subject(robot: uuid.UUID, parts: Sequence[uuid.UUID]) -> dict[str, Any]:
    return {"kind": "robot", "root_id": str(robot), "part_ids": [str(part) for part in parts]}


async def _trf_save(
    db: AsyncSession,
    app: FastAPI,
    team: _Team,
    manifest: RunManifest,
    *,
    running: bool = False,
    name: str = _TRF_NAME,
    recording: RunRecording | None = None,
) -> uuid.UUID:
    """The run saved as a capture saves it (a recording of a real session): a checkpoint while
    `running`, else the final save."""
    info = RunSummary.model_validate(
        {
            "id": uuid.uuid4(),
            "robot_id": manifest.robot_id,
            "subject": manifest.model_dump(mode="json")["subject"],
            "name": name,
            "origin": "live",
            "status": "running" if running else "completed",
            "started_at": _TRD_START,
            "ended_at": None if running else _TRD_START + timedelta(seconds=20),
        }
    )
    record = run_store.new_record(team.project_id, info, team.alice_id, real=True)
    db.add(record)
    await db.flush()
    await run_store.save(
        db,
        app.state.artifact_store,
        record,
        info,
        manifest,
        team.alice_id,
        final=not running,
        recording=recording,
    )
    return info.id


async def _trf_recorded(
    db: AsyncSession, app: FastAPI, team: _Team, *, segments: int = 2, running: bool = False
) -> _TrfRun:
    """Alice's recorded run of an arm: its elbow (servo A), its wrist (servo B) and a loose
    board (the recorder's alone), `segments` segments of all three, one camera frame."""
    robot = await _trd_entity(db, team.project_id, "arm", kinds.PHYSICAL_ROBOT)
    elbow = await _trd_entity(db, team.project_id, "elbow", kinds.PART)
    wrist = await _trd_entity(db, team.project_id, "wrist", kinds.PART)
    return await _trf_run_of(db, app, team, (robot, elbow, wrist), segments, running=running)


async def _trf_run_of(
    db: AsyncSession,
    app: FastAPI,
    team: _Team,
    hardware: tuple[uuid.UUID, uuid.UUID, uuid.UUID],
    segments: int,
    *,
    running: bool = False,
) -> _TrfRun:
    """`_trf_recorded` of a given robot, elbow and wrist."""
    robot, elbow, wrist = hardware
    rows = await _trf_segments(db, app, team, segments, _TRF_DEVICES)
    sensor = await _trf_sensor(db, app, team)
    parts = [(elbow, "elbow", _TRD_SERVO_A), (wrist, "wrist", _TRD_SERVO_B)]
    manifest = _trf_manifest(robot, parts, rows, [sensor])
    recording = RunRecording(mode="full", segments=list(rows))  # the recorder's own list
    run = await _trf_save(db, app, team, manifest, running=running, recording=recording)
    return _TrfRun(team, run, robot, elbow, wrist, tuple(rows), sensor)


def _trf_read(data: bytes, devices: Sequence[str] = _TRF_DEVICES) -> dict[str, int]:
    """How many messages of each device an exported recording holds."""
    held: dict[str, int] = {}
    tally = ReadTally()
    for packet in iter_segment(data, devices=frozenset(devices), placed=frozenset(), tally=tally):
        held[packet.device_id] = held.get(packet.device_id, 0) + 1
    return held


def _trf_topics(data: bytes) -> set[str]:
    """The topics an MCAP's summary lists."""
    summary = make_reader(io.BytesIO(data)).get_summary()
    assert summary is not None
    return {channel.topic for channel in summary.channels.values()}


def _trf_code(response: Response) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]


async def _trf_exported(db: AsyncSession, project: uuid.UUID) -> list[dict[str, Any]]:
    rows = await db.scalars(
        select(DataEvent)
        .where(DataEvent.project_id == project, DataEvent.event_type == "bench.run_exported")
        .order_by(DataEvent.created_at)
    )
    return [row.payload for row in rows]


@pytest.fixture
async def trf(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> _TrfRun:
    """Alice's recorded run in a team with Bob, both consenting to data events."""
    team = await _team(client, alice_headers, bob_headers)
    await db.execute(update(User).values(data_collection_consent=True))
    await db.commit()
    return await _trf_recorded(db, app, team)


# ------------------------------------------------------------------------------ the window


async def test_the_window_answers_a_signal_window_read_from_the_recording(
    client: AsyncClient, trf: _TrfRun, alice_headers: dict[str, str]
) -> None:
    params: dict[str, Any] = {
        "part_ids": [str(trf.elbow)],
        "from_ms": 1000,
        "to_ms": 15_000,
        "points": 50,
    }

    response = await client.get(trf.url("window"), params=params, headers=alice_headers)

    assert response.status_code == 200, response.text
    window = SignalWindow.model_validate(response.json()["data"])
    assert window.source == "recording"
    assert (window.from_ms, window.to_ms, window.truncated) == (1000, 15_000, False)
    ((series),) = window.series
    assert (series.part_id, series.device_id, series.signal) == (
        trf.elbow,
        _TRD_SERVO_A,
        "position",
    )
    assert series.t_ms[0] == 1000 and series.t_ms[-1] <= 15_000
    assert series.lo[0] == pytest.approx(10.0)


@pytest.mark.parametrize(
    "params",
    [
        {"part_ids": [str(uuid.uuid4()) for _ in range(17)]},
        {"points": 2001},
        {"points": 15},
        {"from_ms": -1},
        {"to_ms": -1},
        {"from_ms": 10**13 + 1},  # past any time a window can count to: never an OverflowError
        {"to_ms": 2**53 - 1},
        {"signals": ["x" * 129]},
        {"signals": [f"s{n}" for n in range(65)]},
        {"part_ids": "not-a-uuid"},
        {"part_ids": None},
    ],
    ids=[
        "17-parts",
        "2001-points",
        "15-points",
        "negative-from",
        "negative-to",
        "huge-from",
        "huge-to",
        "long-signal",
        "65-signals",
        "bad-part",
        "no-part",
    ],
)
async def test_the_window_refuses_query_values_out_of_their_bounds(
    client: AsyncClient, trf: _TrfRun, alice_headers: dict[str, str], params: dict[str, Any]
) -> None:
    asked: dict[str, Any] = {
        key: value for key, value in {"part_ids": [str(trf.elbow)], **params}.items() if value
    }

    response = await client.get(trf.url("window"), params=asked, headers=alice_headers)

    assert _trf_code(response) == (422, "validation_error")


# ------------------------------------------------------------------------------ the export


async def test_the_export_streams_one_mcap_holding_every_visible_message(
    client: AsyncClient, trf: _TrfRun, alice_headers: dict[str, str]
) -> None:
    response = await client.get(trf.url("recording"), headers=alice_headers)

    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/x-mcap"
    disposition = response.headers["content-disposition"]
    assert disposition == f'attachment; filename="{_TRF_SAFE}.mcap"'
    expected = 2 * _TRF_PER_SEGMENT
    assert _trf_read(response.content) == {device: expected for device in _TRF_DEVICES}


async def test_a_teammates_export_still_holds_every_device_but_the_recorder_only_one(
    client: AsyncClient, trf: _TrfRun, bob_headers: dict[str, str]
) -> None:
    """The segments are listed whole for every viewer (1.8): a recorder-only device in them
    takes nothing else from a teammate's export."""
    response = await client.get(trf.url("recording"), headers=bob_headers)

    assert response.status_code == 200, response.text
    expected = 2 * _TRF_PER_SEGMENT
    assert _trf_read(response.content) == {_TRD_SERVO_A: expected, _TRD_SERVO_B: expected}


async def test_a_run_with_no_segment_has_no_recording(
    client: AsyncClient, app: FastAPI, db: AsyncSession, trf: _TrfRun, alice_headers: dict[str, str]
) -> None:
    bare = await _trf_recorded(db, app, trf.team, segments=0)

    response = await client.get(bare.url("recording"), headers=alice_headers)

    assert _trf_code(response) == (404, "no_recording")


async def test_a_running_run_is_not_exported(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    trf: _TrfRun,
    alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A run a capture still holds (a lost one is exported: test_run_lost_capture_routes)."""
    running = await _trf_recorded(db, app, trf.team, segments=1, running=True)
    monkeypatch.setitem(app.state.bench_runs.active, running.run, object())

    response = await client.get(running.url("recording"), headers=alice_headers)

    assert _trf_code(response) == (409, "run_active")


async def test_a_second_export_in_flight_is_busy(
    client: AsyncClient,
    trf: _TrfRun,
    alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """While Alice's first export is being written, her second is refused; once it is done
    she exports again."""
    started, release = threading.Event(), threading.Event()
    real = RecordingRewrite

    def held(out: IO[bytes], *, devices: frozenset[str]) -> RecordingRewrite:
        started.set()
        release.wait(10)
        return real(out, devices=devices)

    monkeypatch.setattr(run_file_routes, "RecordingRewrite", held)
    first = asyncio.create_task(client.get(trf.url("recording"), headers=alice_headers))
    assert await asyncio.to_thread(started.wait, 10)

    second = await client.get(trf.url("recording"), headers=alice_headers)
    release.set()
    done = await first

    assert _trf_code(second) == (409, "export_busy")
    assert done.status_code == 200, done.text
    again = await client.get(trf.url("recording"), headers=alice_headers)
    assert again.status_code == 200, again.text


async def test_an_export_whose_claim_lapsed_during_its_rewrite_is_503_and_emits_nothing(
    client: AsyncClient,
    db: AsyncSession,
    trf: _TrfRun,
    alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P4 review round 2 (T2.5): a rewrite that outlives the claim's hold (a slow store) is
    refused, 503 `export_expired`, never a 200 over a closed file; nothing is emitted, and the
    person's next export is accepted."""
    clock = [1_000.0]
    exports = run_file_routes._RfExports(4, clock=lambda: clock[0])
    monkeypatch.setattr(run_file_routes, "_RF_EXPORTS", exports)
    real = RecordingRewrite

    def slow(out: IO[bytes], *, devices: frozenset[str]) -> RecordingRewrite:
        clock[0] += run_file_routes.EXPORT_HOLD_SECONDS
        return real(out, devices=devices)

    monkeypatch.setattr(run_file_routes, "RecordingRewrite", slow)
    lapsed = await client.get(trf.url("recording"), headers=alice_headers)
    monkeypatch.setattr(run_file_routes, "RecordingRewrite", real)
    again = await client.get(trf.url("recording"), headers=alice_headers)

    assert _trf_code(lapsed) == (503, "export_expired")
    assert again.status_code == 200, again.text
    assert await _trf_exported(db, trf.team.project_id) == [
        {"run_id": str(trf.run), "file": "recording"}
    ]


# ------------------------------------------------------------------------------ the manifest


async def test_the_manifest_download_is_the_visible_manifests_bytes(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    trf: _TrfRun,
    bob_headers: dict[str, str],
) -> None:
    bob = uuid.UUID(trf.team.bob["id"])
    with bind_scope(GraphReadScope(trf.team.project_id, viewer_id=bob)):
        record = await run_store.record(db, trf.team.project_id, trf.run)
        visible = await run_visibility.load_visible(
            db, app.state.artifact_store, record, bob, app.state.settings.artifact_ttl_seconds
        )

    response = await client.get(trf.url("manifest"), headers=bob_headers)

    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/vnd.solus.bench-run+json"
    disposition = response.headers["content-disposition"]
    assert disposition == f'attachment; filename="{_TRF_SAFE}.bench-run.json"'
    assert response.content == encode_manifest(visible)
    assert _TRD_LOOSE not in response.text


# ------------------------------------------------------------------------------ sensors


async def test_the_sensor_route_serves_a_listed_sensor_and_404s_an_unlisted_one(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    trf: _TrfRun,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    unlisted = await _trf_sensor(db, app, trf.team)

    for headers in (alice_headers, bob_headers):
        listed = await client.get(trf.url("sensors", str(trf.sensor)), headers=headers)
        assert listed.status_code == 200, listed.text
        assert listed.content == _TRF_SENSOR
        assert listed.headers["content-type"] == "image/jpeg"
        refused = await client.get(trf.url("sensors", str(unlisted)), headers=headers)
        assert _trf_code(refused) == (404, "not_found")
        segment = await client.get(
            trf.url("sensors", str(trf.segments[0].artifact_id)), headers=headers
        )
        assert _trf_code(segment) == (404, "not_found")


# ------------------------------------------------------------------------------ the data event


async def test_each_download_emits_bench_run_exported_and_commits_it(
    client: AsyncClient, db: AsyncSession, trf: _TrfRun, alice_headers: dict[str, str]
) -> None:
    recording = await client.get(trf.url("recording"), headers=alice_headers)
    manifest = await client.get(trf.url("manifest"), headers=alice_headers)
    window = await client.get(
        trf.url("window"), params={"part_ids": [str(trf.elbow)]}, headers=alice_headers
    )
    sensor = await client.get(trf.url("sensors", str(trf.sensor)), headers=alice_headers)

    assert [r.status_code for r in (recording, manifest, window, sensor)] == [200] * 4
    assert await _trf_exported(db, trf.team.project_id) == [
        {"run_id": str(trf.run), "file": "recording"},
        {"run_id": str(trf.run), "file": "manifest"},
    ]


async def test_a_download_that_fails_before_its_first_byte_emits_nothing(
    client: AsyncClient, app: FastAPI, db: AsyncSession, trf: _TrfRun, alice_headers: dict[str, str]
) -> None:
    bare = await _trf_recorded(db, app, trf.team, segments=0)

    refused = await client.get(bare.url("recording"), headers=alice_headers)

    assert refused.status_code == 404
    assert await _trf_exported(db, trf.team.project_id) == []
