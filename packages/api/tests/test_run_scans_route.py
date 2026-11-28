"""SOLUSDEV-330 P6-16: a recorded lidar's scans, read one span at a time (P6 spec 1.15, "The
scans route"; decision 17).

The committed plain fixture is converted and filed by Alice with a `/scan` part in the graph, so
its lidar row is a mapped part's and her teammate Bob reads it too, until the part leaves the
graph. The route is authenticated, member-only and team-scoped; a camera row, a row the record
does not hold and another team's ids are one 404, decided before a byte of the segment is read.
P4's sensor file route serves no row with a segment, camera or lidar.
"""

from __future__ import annotations

import math
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from solus_api.core.ratelimit import RateLimitMiddleware
from solus_api.graph import kinds
from solus_api.livebench.runs import run_scans_route
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import SensorReference
from solus_api.livebench.runs.sensor_frames import ScanRecord, read_scans_body
from solus_api.models import Domain, GraphEntity, Membership, Role
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from test_import_filing_visibility import _tifv_filed, _tifv_visible
from test_in_graph import _Team, _team
from test_run_file_routes import _TRF_SENSOR, _trf_recorded
from test_run_file_routes_access import _tra_own_team
from test_run_frames_route_access import _TRFRA_CAROL
from test_run_subject import _hide

_TRSR_MEDIA = "application/vnd.solus.scans"
_TRSR_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_TRSR_RANGES = 360  # the fixture's scans (tests/fixtures/recordings/README.md)


class _TrsrRun:
    """Alice's filed recording: its id, its start in µs, its lidar row and a camera row."""

    def __init__(
        self, team: _Team, run_id: uuid.UUID, origin_us: int, rows: list[SensorReference]
    ) -> None:
        self.team, self.run_id, self.origin_us = team, run_id, origin_us
        self.lidar = next(row for row in rows if row.kind == "lidar")
        self.camera = next(row for row in rows if row.kind == "camera")

    def url(self, artifact_id: uuid.UUID, query: str = "?from_ms=0&to_ms=30000") -> str:
        path = ("bench", "runs", str(self.run_id), "sensors", str(artifact_id), "scans")
        return self.team.url(*path) + query

    def ms(self, capture_us: int, rounding: Any = math.floor) -> int:
        return int(rounding((capture_us - self.origin_us) / 1000))


@pytest.fixture
async def team(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> _Team:
    return await _team(client, alice_headers, bob_headers)


async def _trsr_lidar_part(db: AsyncSession, team: _Team) -> GraphEntity:
    part = GraphEntity(
        project_id=team.project_id, kind=kinds.PART, domain=Domain.PROJECT, origin="manual",
        name="Lidar", external_ref="/scan",
    )  # fmt: skip
    db.add(part)
    await db.commit()
    return part


@pytest.fixture
async def filed(
    app: FastAPI, engine: AsyncEngine, db: AsyncSession, team: _Team, tmp_path: Path
) -> _TrsrRun:
    await _trsr_lidar_part(db, team)
    run_id = await _tifv_filed(app, engine, team, tmp_path)
    manifest = await _tifv_visible(db, app, team, team.alice_id, run_id)
    entity = await db.get(GraphEntity, run_id, populate_existing=True)
    assert entity is not None
    started = run_store.summary(entity).started_at
    origin_us = (started - _TRSR_EPOCH) // timedelta(microseconds=1)
    rows = [row for row in manifest.sensors if row.segment is not None]
    return _TrsrRun(team, run_id, origin_us, rows)


def _trsr_scans(answer: Response) -> tuple[bool, tuple[ScanRecord, ...]]:
    assert answer.status_code == 200, answer.text
    assert answer.headers["content-type"] == _TRSR_MEDIA
    kind, truncated, scans = read_scans_body(answer.content)
    assert kind == 1
    return truncated, scans


async def _trsr_all(client: AsyncClient, run: _TrsrRun, headers: dict[str, str]) -> list[int]:
    truncated, scans = _trsr_scans(
        await client.get(run.url(run.lidar.artifact_id), headers=headers)
    )
    assert not truncated and run.lidar.segment is not None
    assert len(scans) == run.lidar.segment.frame_count
    return [scan.capture_us for scan in scans]


def _trsr_stored_keys(monkeypatch: pytest.MonkeyPatch, app: FastAPI) -> list[str]:
    """Every key the artifact store is asked for (each still read)."""
    store, asked = app.state.artifact_store, []
    read = store.get

    async def spy(key: str) -> bytes:
        asked.append(key)
        data: bytes = await read(key)
        return data

    monkeypatch.setattr(store, "get", spy)
    return asked


# ── what the route answers ──────────────────────────────────────────────────────────────────


async def test_from_ms_alone_answers_the_one_scan_at_or_before_it(
    filed: _TrsrRun, client: AsyncClient, alice_headers: dict[str, str]
) -> None:
    times = await _trsr_all(client, filed, alice_headers)
    query = f"?from_ms={filed.ms(times[5], math.ceil)}"
    answer = await client.get(filed.url(filed.lidar.artifact_id, query), headers=alice_headers)
    truncated, scans = _trsr_scans(answer)
    assert not truncated and [scan.capture_us for scan in scans] == [times[5]]
    (scan,) = scans
    assert int.from_bytes(scan.message[8:12], "little") == _TRSR_RANGES
    before = f"?from_ms={max(0, filed.ms(times[0]) - 1)}"
    answer = await client.get(filed.url(filed.lidar.artifact_id, before), headers=alice_headers)
    assert _trsr_scans(answer) == (False, ())


async def test_a_span_answers_every_scan_from_from_ms_through_to_ms(
    filed: _TrsrRun, client: AsyncClient, alice_headers: dict[str, str]
) -> None:
    times = await _trsr_all(client, filed, alice_headers)
    query = f"?from_ms={filed.ms(times[2])}&to_ms={filed.ms(times[6], math.ceil)}"
    answer = await client.get(filed.url(filed.lidar.artifact_id, query), headers=alice_headers)
    _, scans = _trsr_scans(answer)
    assert [scan.capture_us for scan in scans] == times[2:7]


@pytest.mark.parametrize(
    ("query", "code"),
    [("?from_ms=5&to_ms=30006", 422), ("?from_ms=5&to_ms=30005", 200), ("?from_ms=9&to_ms=8", 422)],
)
async def test_a_span_past_30_s_or_backwards_is_422(
    filed: _TrsrRun, client: AsyncClient, alice_headers: dict[str, str], query: str, code: int
) -> None:
    answer = await client.get(filed.url(filed.lidar.artifact_id, query), headers=alice_headers)
    assert answer.status_code == code, answer.text


async def test_a_segment_the_guard_refuses_is_500_recording_unreadable(
    filed: _TrsrRun, client: AsyncClient, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    def refused(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("video segment unreadable: a compressed chunk")

    monkeypatch.setattr(run_scans_route, "iter_scans", refused)
    answer = await client.get(filed.url(filed.lidar.artifact_id), headers=alice_headers)
    assert (answer.status_code, answer.json()["error"]["code"]) == (500, "recording_unreadable")


# ── what may be read ────────────────────────────────────────────────────────────────────────


async def test_a_camera_row_s_id_is_404_before_a_byte_is_read(
    filed: _TrsrRun, app: FastAPI, client: AsyncClient, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    asked = _trsr_stored_keys(monkeypatch, app)
    answer = await client.get(filed.url(filed.camera.artifact_id), headers=alice_headers)
    assert answer.status_code == 404, answer.text
    assert str(filed.camera.artifact_id) not in asked


async def test_a_lidar_row_the_record_does_not_hold_is_404_before_a_byte_is_read(
    filed: _TrsrRun, app: FastAPI, db: AsyncSession, client: AsyncClient,
    alice_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    entity = await db.get(GraphEntity, filed.run_id, populate_existing=True)
    assert entity is not None and str(filed.lidar.artifact_id) in entity.attrs["sensor_ids"]
    held = [one for one in entity.attrs["sensor_ids"] if one != str(filed.lidar.artifact_id)]
    attrs = {**entity.attrs, "sensor_ids": held}
    await db.execute(update(GraphEntity).where(GraphEntity.id == filed.run_id).values(attrs=attrs))
    await db.commit()
    asked = _trsr_stored_keys(monkeypatch, app)
    answer = await client.get(filed.url(filed.lidar.artifact_id), headers=alice_headers)
    assert answer.status_code == 404, answer.text
    assert str(filed.lidar.artifact_id) not in asked


async def test_the_scans_route_needs_a_session(filed: _TrsrRun, client: AsyncClient) -> None:
    assert (await client.get(filed.url(filed.lidar.artifact_id))).status_code == 401


async def test_a_viewer_role_is_403_and_a_member_reads_the_mapped_lidar(
    filed: _TrsrRun, db: AsyncSession, client: AsyncClient, bob_headers: dict[str, str]
) -> None:
    url = filed.url(filed.lidar.artifact_id)
    assert (await client.get(url, headers=bob_headers)).status_code == 200
    bob = uuid.UUID(filed.team.bob["id"])
    await db.execute(update(Membership).where(Membership.user_id == bob).values(role=Role.VIEWER))
    await db.commit()
    assert (await client.get(url, headers=bob_headers)).status_code == 403


async def test_a_teammate_who_cannot_see_the_lidar_part_gets_404(
    filed: _TrsrRun, db: AsyncSession, client: AsyncClient,
    alice_headers: dict[str, str], bob_headers: dict[str, str],
) -> None:  # fmt: skip
    url = filed.url(filed.lidar.artifact_id)
    seen = await client.get(url, headers=bob_headers)
    part = filed.lidar.device_id
    entity = await db.scalar(
        select(GraphEntity).where(
            GraphEntity.project_id == filed.team.project_id, GraphEntity.external_ref == part
        )
    )
    assert entity is not None
    await _hide(db, filed.team.alice_id, entity.id)
    hidden = await client.get(url, headers=bob_headers)
    hers = await client.get(url, headers=alice_headers)
    assert (seen.status_code, hidden.status_code, hers.status_code) == (200, 404, 200)
    assert hidden.json() == (await client.get(filed.url(uuid.uuid4()), headers=bob_headers)).json()


async def test_another_team_gets_404_for_the_run_and_for_its_lidar_id(
    filed: _TrsrRun, db: AsyncSession, app: FastAPI, client: AsyncClient
) -> None:
    team_b = await _tra_own_team(client, _TRFRA_CAROL, "Team B")
    run_b = await _trf_recorded(db, app, team_b)
    lidar = filed.lidar.artifact_id
    theirs = _TrsrRun(team_b, filed.run_id, filed.origin_us, [filed.lidar, filed.camera])
    own_run = _TrsrRun(team_b, run_b.run, filed.origin_us, [filed.lidar, filed.camera])
    urls = (theirs.url(lidar), filed.url(lidar), own_run.url(lidar))
    codes = [(await client.get(url, headers=_TRFRA_CAROL)).status_code for url in urls]
    assert codes == [404, 404, 404]


async def test_a_429_from_the_middleware_reaches_the_caller_as_rate_limited(
    filed: _TrsrRun, client: AsyncClient, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setattr(RateLimitMiddleware, "_bump", lambda self, key, window: self._limit + 1)
    answer = await client.get(filed.url(filed.lidar.artifact_id), headers=alice_headers)
    assert (answer.status_code, answer.json()["error"]["code"]) == (429, "rate_limited")


# ── P4's sensor file route serves no segment ────────────────────────────────────────────────


async def test_the_sensor_file_route_refuses_every_segment_and_serves_a_plain_sensor_file(
    filed: _TrsrRun, db: AsyncSession, app: FastAPI, client: AsyncClient,
    alice_headers: dict[str, str],
) -> None:  # fmt: skip
    sensors = ("bench", "runs", str(filed.run_id), "sensors")
    for row in (filed.lidar, filed.camera):
        whole = await client.get(
            filed.team.url(*sensors, str(row.artifact_id)), headers=alice_headers
        )
        assert whole.status_code == 404, (row.kind, whole.text)
    plain = await _trf_recorded(db, app, filed.team)
    served = await client.get(plain.url("sensors", str(plain.sensor)), headers=alice_headers)
    assert served.status_code == 200 and served.content == _TRF_SENSOR
