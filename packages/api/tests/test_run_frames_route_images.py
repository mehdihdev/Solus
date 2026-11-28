"""SOLUSDEV-330 P6-16: a converted recording's pictures through the frames route (P6 spec 1.15).

A camera row whose codec is `image/jpeg` or `image/png` is read by `sensor_frames` and answered
in the SVU1 body with its codec in the first reserved byte (1 JPEG, 2 PNG); an H.264 row of a P5
recording keeps byte 0, its body as before. The committed plain fixture is converted and filed
by Alice (`test_import_filing_visibility._tifv_filed`): its two cameras are pictures."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from solus_api.livebench.runs.models import SensorReference
from solus_api.livebench.runs.sensor_frames import read_image_frames_body
from solus_api.livebench.runs.video_frames import read_frames_body
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from test_import_filing_visibility import _tifv_filed, _tifv_visible
from test_in_graph import _Team, _team
from test_run_frames_route import _trfr_recorded
from test_run_recording_service import _RrsRig
from test_run_recording_service import rig as rig

_TRFRI_MEDIA = "application/vnd.solus.video-units"
_TRFRI_JPEG = b"\xff\xd8\xff"


@pytest.fixture
async def team(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> _Team:
    return await _team(client, alice_headers, bob_headers)


def _trfri_url(team: _Team, run_id: uuid.UUID, artifact_id: uuid.UUID, query: str) -> str:
    path = ("bench", "runs", str(run_id), "sensors", str(artifact_id), "frames")
    return team.url(*path) + query


async def _trfri_pictures(
    app: FastAPI, engine: AsyncEngine, db: AsyncSession, team: _Team, tmp_path: Path
) -> tuple[uuid.UUID, list[SensorReference]]:
    """Alice's filed recording and its camera rows of pictures, as she reads them."""
    run_id = await _tifv_filed(app, engine, team, tmp_path)
    manifest = await _tifv_visible(db, app, team, team.alice_id, run_id)
    rows = [
        row
        for row in manifest.sensors
        if row.kind == "camera" and row.segment is not None and row.segment.codec == "image/jpeg"
    ]
    assert len(rows) == 2, manifest.sensors
    return run_id, rows


def _trfri_body(answer: Response) -> tuple[int, bool, tuple[object, ...]]:
    assert answer.status_code == 200, answer.text
    assert answer.headers["content-type"] == _TRFRI_MEDIA
    return read_image_frames_body(answer.content)


async def test_a_converted_jpeg_row_answers_its_pictures_with_codec_byte_1(
    app: FastAPI, engine: AsyncEngine, db: AsyncSession, client: AsyncClient, team: _Team,
    tmp_path: Path, alice_headers: dict[str, str], bob_headers: dict[str, str],
) -> None:  # fmt: skip
    run_id, rows = await _trfri_pictures(app, engine, db, team, tmp_path)
    for row in rows:
        assert row.segment is not None
        url = _trfri_url(team, run_id, row.artifact_id, "?from_ms=0&to_ms=120000")
        answer = await client.get(url, headers=alice_headers)
        assert answer.content[4:8] == b"\x00\x01\x00\x00"
        codec, truncated, units = read_image_frames_body(answer.content)
        assert (codec, truncated, len(units)) == (1, False, row.segment.frame_count)
        assert all(unit.key and unit.nal_types == () for unit in units)
        assert all(unit.payload.startswith(_TRFRI_JPEG) for unit in units)
        times = [unit.capture_us for unit in units]
        assert times == sorted(times)
        last = _trfri_url(team, run_id, row.artifact_id, "?from_ms=120000")
        _, _, (one,) = _trfri_body(await client.get(last, headers=alice_headers))
        assert one == units[-1]
        unmapped = await client.get(url, headers=bob_headers)
        assert unmapped.status_code == 404, unmapped.text


async def test_a_picture_span_of_120_s_and_1_ms_is_422(
    app: FastAPI, engine: AsyncEngine, db: AsyncSession, client: AsyncClient, team: _Team,
    tmp_path: Path, alice_headers: dict[str, str],
) -> None:  # fmt: skip
    run_id, rows = await _trfri_pictures(app, engine, db, team, tmp_path)
    url = _trfri_url(team, run_id, rows[0].artifact_id, "?from_ms=10&to_ms=120011")
    answer = await client.get(url, headers=alice_headers)
    assert answer.status_code == 422, answer.text
    within = _trfri_url(team, run_id, rows[0].artifact_id, "?from_ms=10&to_ms=120010")
    assert (await client.get(within, headers=alice_headers)).status_code == 200


async def test_an_h264_row_of_a_p5_recording_still_answers_codec_byte_0(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, tmp_path: Path,
    alice_headers: dict[str, str],
) -> None:  # fmt: skip
    run_id, _, artifact_id = await _trfr_recorded(rig, db, tmp_path)
    path = ("bench", "runs", str(run_id), "sensors", str(artifact_id), "frames")
    answer = await client.get(rig.team.url(*path) + "?from_ms=0&to_ms=2000", headers=alice_headers)
    assert answer.status_code == 200, answer.text
    assert answer.content[4:8] == b"\x00\x00\x00\x00"
    truncated, units = read_frames_body(answer.content)
    assert not truncated and [unit.key for unit in units][:1] == [True] and len(units) == 7
    with pytest.raises(ValueError):
        read_image_frames_body(answer.content)
