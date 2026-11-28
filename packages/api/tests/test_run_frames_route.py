"""SOLUSDEV-330 P5-17: the frames route (P5 spec 1.9; docs/api/bench-runs.md, "The frames route").

`GET /bench/runs/{run_id}/sensors/{artifact_id}/frames` reads one camera's recorded video for the
caller: with `from_ms` alone the last key unit at or before it, with `to_ms` every unit from that
key through `to_ms`, both counted from the run's `started_at`. The answer is the frames body,
read back here with `video_frames`' own reader. The runs are recorded through P5-13's capture
with synthetic units: no camera, no device.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from mcap.writer import CompressionType
from solus_api.graph import kinds
from solus_api.livebench.media_units import AccessUnit, VideoSink
from solus_api.livebench.runs import run_frames_route, run_video_recorder
from solus_api.livebench.runs.run_signal_reader import recorded_origin
from solus_api.livebench.runs.run_signal_types import MAX_WINDOW_MS
from solus_api.livebench.runs.video_frames import (
    FRAMES_MAX_BYTES,
    FRAMES_MAX_SPAN_MS,
    read_frames_body,
)
from solus_api.models import Artifact, GraphEntity, Project
from solus_api.services.artifacts import RUN_SENSOR_TOOL
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from test_recorded_run_reader import _TRD_SERVO_A, _trd_entity
from test_run_capture_v3 import _tcv_feed, _tcv_item, _tcv_recording, _tcv_until
from test_run_file_routes import _trf_manifest, _trf_save
from test_run_frames_route_access import _trfra_video_row
from test_run_recorder_video import _trv2_recorder, _trv2_run, _trv2_sink
from test_run_recording_service import _loaded, _RrsRig
from test_run_recording_service import rig as rig
from test_run_video_recorder import _trvr_unit, _trvr_us
from test_video_frames import _tvf_segment, _tvf_unit, _tvf_video
from test_video_frames import decompressed as decompressed

_TRFR_MEDIA = "application/vnd.solus.video-units"
#: key units at 0, 1,000 and 2,000 ms after the run's start; delta units between them
_TRFR_PLAN = ((0, True), (100, False), (200, False), (1000, True), (1100, False), (1200, False))
_TRFR_LAST_KEY_MS = 2000
_TRFR_BIG_PAYLOAD = 1_000_000


def _trfr_url(rig: _RrsRig, run_id: uuid.UUID, artifact_id: uuid.UUID, query: str) -> str:
    path = ("bench", "runs", str(run_id), "sensors", str(artifact_id), "frames")
    return rig.team.url(*path) + query


async def _trfr_get(
    client: AsyncClient,
    rig: _RrsRig,
    run_id: uuid.UUID,
    artifact_id: uuid.UUID,
    query: str,
    headers: dict[str, str],
) -> Response:
    return await client.get(_trfr_url(rig, run_id, artifact_id, query), headers=headers)


def _trfr_at(start: datetime, ms: int) -> datetime:
    return start + timedelta(milliseconds=ms)


def _trfr_put(sink: VideoSink, start: datetime, plan: tuple[tuple[int, bool], ...]) -> None:
    for n, (ms, key) in enumerate(plan):
        assert sink.put(_trvr_unit(_trfr_at(start, ms), key=key, n=n))


def _trfr_seen(units: tuple[AccessUnit, ...], start: datetime) -> list[tuple[int, bool]]:
    """Each unit's time after `start` in ms, and whether it is a key unit."""
    origin = _trvr_us(start)
    return [((unit.capture_us - origin) // 1000, unit.key) for unit in units]


def _trfr_body(response: Response) -> tuple[bool, tuple[AccessUnit, ...]]:
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == _TRFR_MEDIA
    return read_frames_body(response.content)


async def _trfr_recorded(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path, *, before_start_s: float | None = None
) -> tuple[uuid.UUID, datetime, uuid.UUID]:
    """Alice records her board with one camera stream (`_TRFR_PLAN`, then a last key unit),
    optionally a telemetry packet `before_start_s` before the run's start; then stops. The run's
    id, its `started_at` and the camera row's artifact id."""
    manager, capture, session_id = await _trv2_run(rig, db, tmp_path / "spool")
    start = capture.info.started_at
    if before_start_s is not None:
        early = start - timedelta(seconds=before_start_s)
        manager.ingest(_tcv_item(rig, session_id, early))
    sink = _trv2_sink(manager, session_id)
    _trfr_put(sink, start, (*_TRFR_PLAN, (_TRFR_LAST_KEY_MS, True)))
    await manager.stop(capture.info.id)
    (row,) = (await _loaded(db, rig, capture.info.id)).sensors
    assert row.kind == "camera" and row.segment is not None
    return capture.info.id, start, row.artifact_id


# ── what the route answers ──────────────────────────────────────────────────────────────────


async def test_from_ms_alone_answers_the_one_key_unit_at_or_before_it(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, tmp_path: Path,
    alice_headers: dict[str, str],
) -> None:  # fmt: skip
    run_id, start, artifact = await _trfr_recorded(rig, db, tmp_path)

    between = _trfr_body(
        await _trfr_get(client, rig, run_id, artifact, "?from_ms=1500", alice_headers)
    )
    on_key = _trfr_body(
        await _trfr_get(client, rig, run_id, artifact, "?from_ms=1000", alice_headers)
    )
    past = _trfr_body(
        await _trfr_get(client, rig, run_id, artifact, "?from_ms=90000", alice_headers)
    )

    assert between[0] is False and _trfr_seen(between[1], start) == [(1000, True)]
    assert _trfr_seen(on_key[1], start) == [(1000, True)]
    assert _trfr_seen(past[1], start) == [(_TRFR_LAST_KEY_MS, True)]
    (unit,) = on_key[1]
    assert unit.payload == _trvr_unit(_trfr_at(start, 1000), key=True, n=3).payload


async def test_to_ms_answers_every_unit_from_that_key_through_to_ms(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, tmp_path: Path,
    alice_headers: dict[str, str],
) -> None:  # fmt: skip
    run_id, start, artifact = await _trfr_recorded(rig, db, tmp_path)

    span = await _trfr_get(client, rig, run_id, artifact, "?from_ms=1100&to_ms=1200", alice_headers)
    whole = await _trfr_get(client, rig, run_id, artifact, "?from_ms=0&to_ms=5000", alice_headers)

    assert _trfr_seen(_trfr_body(span)[1], start) == [(1000, True), (1100, False), (1200, False)]
    truncated, units = _trfr_body(whole)
    assert not truncated
    assert _trfr_seen(units, start) == [*_TRFR_PLAN, (_TRFR_LAST_KEY_MS, True)]


async def test_from_ms_counts_from_started_at_not_from_the_recorded_origin(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, tmp_path: Path,
    alice_headers: dict[str, str],
) -> None:  # fmt: skip
    """The run's sample starts 5 s before `started_at` (P4's window would count from there):
    `from_ms=1500` is 1.5 s after the start, so the key unit at 1,000 ms answers."""
    run_id, start, artifact = await _trfr_recorded(rig, db, tmp_path, before_start_s=5)
    assert recorded_origin(await _loaded(db, rig, run_id)) < start  # the window's origin

    answer = await _trfr_get(client, rig, run_id, artifact, "?from_ms=1500", alice_headers)
    first = await _trfr_get(client, rig, run_id, artifact, "?from_ms=0", alice_headers)

    assert _trfr_seen(_trfr_body(answer)[1], start) == [(1000, True)]
    assert _trfr_seen(_trfr_body(first)[1], start) == [(0, True)]


def _trfr_big(at: datetime, *, key: bool) -> AccessUnit:
    head = b"\x00\x00\x00\x01" + (b"\x65" if key else b"\x41")
    payload = head + b"\xab" * (_TRFR_BIG_PAYLOAD - len(head))
    return AccessUnit(
        key=key, capture_us=_trvr_us(at), payload=payload, nal_types=(5 if key else 1,)
    )


async def test_a_body_over_4_mib_is_cut_with_truncated_set(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, tmp_path: Path,
    alice_headers: dict[str, str],
) -> None:  # fmt: skip
    manager, capture, session_id = await _trv2_run(rig, db, tmp_path / "spool")
    start = capture.info.started_at
    sink = _trv2_sink(manager, session_id)
    for n in range(5):  # five units of 1 MB: the fifth would pass 4 MiB
        assert sink.put(_trfr_big(_trfr_at(start, 100 * n), key=n == 0))
    await manager.stop(capture.info.id)
    (row,) = (await _loaded(db, rig, capture.info.id)).sensors

    response = await _trfr_get(
        client, rig, capture.info.id, row.artifact_id, "?from_ms=0&to_ms=1000", alice_headers
    )

    truncated, units = _trfr_body(response)
    assert truncated and len(units) == 4 and len(response.content) <= FRAMES_MAX_BYTES
    assert _trfr_seen(units, start) == [(0, True), (100, False), (200, False), (300, False)]


async def test_more_units_than_the_reader_takes_are_cut_with_truncated_set(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, tmp_path: Path,
    alice_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The desktop reader takes at most 4,096 units an answer (`FRAMES_MAX_UNITS`)."""
    assert run_frames_route.FRAMES_MAX_UNITS == 4096
    monkeypatch.setattr(run_frames_route, "FRAMES_MAX_UNITS", 3)
    run_id, start, artifact = await _trfr_recorded(rig, db, tmp_path)

    cut = await _trfr_get(client, rig, run_id, artifact, "?from_ms=0&to_ms=5000", alice_headers)
    fits = await _trfr_get(client, rig, run_id, artifact, "?from_ms=1000&to_ms=1200", alice_headers)

    truncated, units = _trfr_body(cut)
    assert truncated and _trfr_seen(units, start) == list(_TRFR_PLAN[:3])
    assert _trfr_body(fits)[0] is False


@pytest.mark.parametrize(
    "query",
    [
        "?from_ms=2000&to_ms=1999",  # to_ms before from_ms
        f"?from_ms=0&to_ms={FRAMES_MAX_SPAN_MS + 1}",  # a span over 120 s
        "?from_ms=-1",
        "?from_ms=1.5",
        "?from_ms=abc",
        "?from_ms=0&to_ms=1.5",
        "",  # no from_ms
        f"?from_ms={MAX_WINDOW_MS + 1}",
        f"?from_ms=0&to_ms={MAX_WINDOW_MS + 1}",
    ],
)
async def test_a_query_out_of_its_bounds_is_422(
    rig: _RrsRig, client: AsyncClient, alice_headers: dict[str, str], query: str
) -> None:
    response = await _trfr_get(client, rig, uuid.uuid4(), uuid.uuid4(), query, alice_headers)

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "validation_error"


async def test_a_span_of_exactly_120_s_is_answered(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, tmp_path: Path,
    alice_headers: dict[str, str],
) -> None:  # fmt: skip
    run_id, start, artifact = await _trfr_recorded(rig, db, tmp_path)
    query = f"?from_ms=0&to_ms={FRAMES_MAX_SPAN_MS}"

    units = _trfr_body(await _trfr_get(client, rig, run_id, artifact, query, alice_headers))[1]

    assert len(units) == len(_TRFR_PLAN) + 1


# ── what may be read ────────────────────────────────────────────────────────────────────────


async def test_a_telemetry_segments_artifact_id_is_404(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, tmp_path: Path,
    alice_headers: dict[str, str],
) -> None:  # fmt: skip
    manager, capture, session_id = await _trv2_run(rig, db, tmp_path / "spool")
    _tcv_feed(manager, rig, session_id, 5)
    await manager.stop(capture.info.id)
    (segment,) = (await _tcv_recording(db, capture.info.id)).segments

    response = await _trfr_get(
        client, rig, capture.info.id, segment.artifact_id, "?from_ms=0", alice_headers
    )

    assert response.status_code == 404, response.text


async def test_a_listed_row_that_is_not_a_run_sensor_file_is_404_before_a_byte_is_read(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, tmp_path: Path,
    alice_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    run_id, _, artifact = await _trfr_recorded(rig, db, tmp_path)
    await db.execute(
        update(Artifact).where(Artifact.id == artifact).values(source_tool="camera.frame")
    )
    await db.commit()
    fetched: list[Any] = []

    async def fetch(*args: Any, **kwargs: Any) -> Any:
        fetched.append(kwargs)
        raise AssertionError("a byte was read")

    monkeypatch.setattr(run_frames_route, "fetch_artifact_bytes", fetch)

    response = await _trfr_get(client, rig, run_id, artifact, "?from_ms=0", alice_headers)

    assert response.status_code == 404, response.text
    assert fetched == []


def _trfr_unread(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Every read of the artifact store the route makes (each refused)."""
    fetched: list[Any] = []

    async def fetch(*args: Any, **kwargs: Any) -> Any:
        fetched.append(kwargs)
        raise AssertionError("a byte was read")

    monkeypatch.setattr(run_frames_route, "fetch_artifact_bytes", fetch)
    return fetched


async def test_a_listed_camera_row_missing_from_the_records_sensor_ids_is_404_before_a_byte_is_read(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, tmp_path: Path,
    alice_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """Review A1, entry 16: the visible manifest lists the row, the record does not hold it."""
    run_id, _, artifact = await _trfr_recorded(rig, db, tmp_path)
    entity = await db.get(GraphEntity, run_id, populate_existing=True)
    assert entity is not None and str(artifact) in entity.attrs["sensor_ids"]
    attrs = {**entity.attrs, "sensor_ids": []}
    await db.execute(update(GraphEntity).where(GraphEntity.id == run_id).values(attrs=attrs))
    await db.commit()
    fetched = _trfr_unread(monkeypatch)

    response = await _trfr_get(client, rig, run_id, artifact, "?from_ms=0", alice_headers)

    assert response.status_code == 404, response.text
    assert fetched == []


async def test_a_run_sensor_artifact_of_another_project_is_404_before_a_byte_is_read(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, tmp_path: Path,
    alice_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """Review A1, entry 16: still a `bench.run_sensor` file, listed and held, but its row now
    belongs to another project of Alice's."""
    run_id, _, artifact = await _trfr_recorded(rig, db, tmp_path)
    other = Project(team_id=uuid.UUID(rig.team.team), name="another project")
    db.add(other)
    await db.flush()
    moved = {"project_id": other.id}
    await db.execute(update(Artifact).where(Artifact.id == artifact).values(**moved))
    await db.commit()
    row = await db.get(Artifact, artifact, populate_existing=True)
    assert row is not None and row.source_tool == RUN_SENSOR_TOOL
    fetched = _trfr_unread(monkeypatch)

    response = await _trfr_get(client, rig, run_id, artifact, "?from_ms=0", alice_headers)

    assert response.status_code == 404, response.text
    assert fetched == []


async def test_a_compressed_segment_filed_as_a_runs_sensor_is_500_and_never_decompressed(
    rig: _RrsRig, db: AsyncSession, app: FastAPI, client: AsyncClient,
    alice_headers: dict[str, str], decompressed: list[str], caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """Review A1, entries 2 to 4: a zstd segment of the row's own device, listed and held as a
    run's video, is unreadable (one log line with the run and the artifact ids)."""
    team = rig.team
    robot = await _trd_entity(db, team.project_id, "arm", kinds.PHYSICAL_ROBOT)
    elbow = await _trd_entity(db, team.project_id, "elbow", kinds.PART)
    unit = _tvf_unit(0)
    data = _tvf_segment([_tvf_video(unit, _TRD_SERVO_A)], compression=CompressionType.ZSTD)
    video = await _trfra_video_row(db, app, team, data)
    listed = _trf_manifest(robot, [(elbow, "elbow", _TRD_SERVO_A)], [])
    run_id = await _trf_save(db, app, team, listed.model_copy(update={"sensors": [video]}))
    await db.commit()

    with caplog.at_level(logging.WARNING, logger=run_frames_route.__name__):
        response = await _trfr_get(
            client, rig, run_id, video.artifact_id, "?from_ms=0", alice_headers
        )

    assert response.status_code == 500, response.text
    assert response.json()["error"]["code"] == "recording_unreadable"
    assert decompressed == []
    lines = [r.getMessage() for r in caplog.records if "run frames unreadable" in r.getMessage()]
    assert lines == [
        f"run frames unreadable run={run_id} artifact={video.artifact_id}"
        " error=video segment unreadable: a compressed chunk"
    ]


async def test_a_span_from_before_the_first_key_answers_from_the_first_key_inside_it(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, tmp_path: Path,
    alice_headers: dict[str, str],
) -> None:  # fmt: skip
    """Review A1, entry 38: the run's video starts 300 ms after the run, as a camera's first
    segment does; Replay asks for the first 2 s."""
    manager, capture, session_id = await _trv2_run(rig, db, tmp_path / "spool")
    start = capture.info.started_at
    plan = ((300, True), (400, False), (1300, True), (1400, False), (2500, True))
    _trfr_put(_trv2_sink(manager, session_id), start, plan)
    await manager.stop(capture.info.id)
    (row,) = (await _loaded(db, rig, capture.info.id)).sensors
    run_id, artifact = capture.info.id, row.artifact_id

    first = await _trfr_get(client, rig, run_id, artifact, "?from_ms=0&to_ms=2000", alice_headers)
    alone = await _trfr_get(client, rig, run_id, artifact, "?from_ms=0", alice_headers)
    no_key = await _trfr_get(client, rig, run_id, artifact, "?from_ms=0&to_ms=200", alice_headers)
    deltas = await _trfr_get(
        client, rig, run_id, artifact, "?from_ms=1350&to_ms=1400", alice_headers
    )

    assert _trfr_seen(_trfr_body(first)[1], start) == list(plan[:4])
    assert _trfr_body(alone) == (False, ())
    assert _trfr_body(no_key) == (False, ())
    assert _trfr_seen(_trfr_body(deltas)[1], start) == [(1300, True), (1400, False)]


async def test_an_unknown_artifact_and_an_unknown_run_are_404(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, tmp_path: Path,
    alice_headers: dict[str, str],
) -> None:  # fmt: skip
    run_id, _, artifact = await _trfr_recorded(rig, db, tmp_path)

    unknown = await _trfr_get(client, rig, run_id, uuid.uuid4(), "?from_ms=0", alice_headers)
    no_run = await _trfr_get(client, rig, uuid.uuid4(), artifact, "?from_ms=0", alice_headers)

    assert (unknown.status_code, no_run.status_code) == (404, 404)


async def test_a_running_run_serves_each_closed_segment_once_a_checkpoint_lists_it(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, tmp_path: Path,
    alice_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """While the run records, a filed video segment is read once a checkpoint lists it (at most
    `CHECKPOINT_SECONDS` after its filing; the test drives the checkpoints), and is 404 until
    then."""
    monkeypatch.setattr(run_video_recorder, "SEGMENT_MAX_BYTES", 1)  # each key unit cuts
    manager, capture, session_id = await _trv2_run(rig, db, tmp_path / "spool")
    recorder, run_id, start = _trv2_recorder(capture), capture.info.id, capture.info.started_at
    sink = _trv2_sink(manager, session_id)

    _trfr_put(sink, start, ((0, True), (100, True)))  # segment 0 closes before the second key
    await _tcv_until(lambda: len(recorder.sensors()) == 1)
    (first,) = recorder.sensors()
    unlisted = await _trfr_get(client, rig, run_id, first.artifact_id, "?from_ms=0", alice_headers)
    await manager.persist(capture, final=False)
    listed = await _trfr_get(client, rig, run_id, first.artifact_id, "?from_ms=0", alice_headers)

    _trfr_put(sink, start, ((200, True),))  # segment 1 closes
    await _tcv_until(lambda: len(recorder.sensors()) == 2)
    second = recorder.sensors()[1]
    late = await _trfr_get(client, rig, run_id, second.artifact_id, "?from_ms=150", alice_headers)
    await manager.persist(capture, final=False)
    shown = await _trfr_get(client, rig, run_id, second.artifact_id, "?from_ms=150", alice_headers)

    assert unlisted.status_code == 404 and late.status_code == 404
    assert _trfr_seen(_trfr_body(listed)[1], start) == [(0, True)]
    assert _trfr_seen(_trfr_body(shown)[1], start) == [(100, True)]
    await manager.stop(run_id)
