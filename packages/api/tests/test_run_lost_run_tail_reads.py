"""SOLUSDEV-330 P4 review round 2 (T2.2): a run whose record still reads `running` is read from
the record's own `recording.segments`, not its checkpoint manifest's. A failed checkpoint (K4)
or a crash files a segment into the record that no checkpoint manifest names: the export and
the window still hold it, and the read never closes the run. Devices, and so who sees what,
still come from the visible manifest.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.graph import kinds
from solus_api.livebench.runs.recording_types import RunRecording
from solus_api.livebench.runs.run_signal_types import SignalWindow
from solus_api.models import GraphEntity
from sqlalchemy.ext.asyncio import AsyncSession
from test_in_graph import _Team, _team
from test_recorded_run_reader import _TRD_SERVO_A, _TRD_SERVO_B, _trd_entity
from test_run_file_routes import (
    _TRF_DEVICES,
    _TRF_PER_SEGMENT,
    _trf_manifest,
    _trf_read,
    _trf_save,
    _trf_segments,
    _trf_sensor,
)


async def _tlt_lost(
    db: AsyncSession, app: FastAPI, team: _Team
) -> tuple[uuid.UUID, uuid.UUID, str]:
    """Alice's running run no capture holds: its record lists two segments (0 to 20 s), its
    last checkpoint's manifest only the first. Answers the run, the elbow's part and the run's
    url."""
    robot = await _trd_entity(db, team.project_id, "arm", kinds.PHYSICAL_ROBOT)
    elbow = await _trd_entity(db, team.project_id, "elbow", kinds.PART)
    wrist = await _trd_entity(db, team.project_id, "wrist", kinds.PART)
    rows = await _trf_segments(db, app, team, 2, _TRF_DEVICES)
    sensor = await _trf_sensor(db, app, team)
    parts = [(elbow, "elbow", _TRD_SERVO_A), (wrist, "wrist", _TRD_SERVO_B)]
    manifest = _trf_manifest(robot, parts, rows[:1], [sensor])
    recording = RunRecording(mode="full", segments=list(rows))  # the abort filed segment 1
    run = await _trf_save(db, app, team, manifest, running=True, recording=recording)
    await db.commit()
    return run, elbow, team.url("bench", "runs", str(run))


async def test_a_lost_runs_export_holds_the_segment_no_checkpoint_names(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    run, _, url = await _tlt_lost(db, app, team)

    alice = await client.get(f"{url}/recording", headers=alice_headers)
    bob = await client.get(f"{url}/recording", headers=bob_headers)

    assert (alice.status_code, bob.status_code) == (200, 200), alice.text
    every = 2 * _TRF_PER_SEGMENT
    assert _trf_read(alice.content) == {device: every for device in _TRF_DEVICES}
    # the loose board is Alice's alone: the tail segment gives Bob nothing more of it
    assert _trf_read(bob.content) == {_TRD_SERVO_A: every, _TRD_SERVO_B: every}
    stored = await db.get(GraphEntity, run, populate_existing=True)
    assert stored is not None and stored.attrs["summary"]["status"] == "running"


async def _tlt_window(
    client: AsyncClient, url: str, headers: dict[str, str], part: uuid.UUID, **asked: Any
) -> SignalWindow:
    params = {"part_ids": [str(part)], "points": 16, **asked}
    response = await client.get(f"{url}/window", params=params, headers=headers)
    assert response.status_code == 200, response.text
    return SignalWindow.model_validate(response.json()["data"])


async def test_a_lost_runs_window_reads_the_segment_no_checkpoint_names(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    run, elbow, url = await _tlt_lost(db, app, team)

    tail = await _tlt_window(client, url, alice_headers, elbow, from_ms=12_000, to_ms=19_000)
    open_ended = await _tlt_window(client, url, bob_headers, elbow, from_ms=1000)

    (series,) = tail.series
    assert (tail.source, tail.truncated) == ("recording", False)
    assert series.lo[0] == 120.0 and series.hi[-1] == 190.0
    assert open_ended.to_ms == 19_900 and open_ended.series[0].hi[-1] == 199.0
    stored = await db.get(GraphEntity, run, populate_existing=True)
    assert stored is not None and stored.attrs["summary"]["status"] == "running"
