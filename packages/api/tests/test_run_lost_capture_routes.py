"""SOLUSDEV-330 P4 review round 1 (S3.3, S5.1): "running" in the routes that refuse a running run
means "a capture holds it". A lost run (its record still `running`, no capture holding it: a
failed checkpoint or an API restart) reads `interrupted` in the detail, and the routes treat it as
the detail does: its recording is exported, and a pin or a baseline first closes it as a Stop
does (one `bench.run_stopped`, its one write-up), then marks it. A save carries both marks over.
A run a capture still holds is refused with 409 `run_active` as before. From review round 2
(T1.2) a lost run's last checkpoint is also stale (`test_run_lost_heartbeat.py`), so these runs
are aged first.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.livebench.runs.capture import RUN_STOPPED
from solus_api.models import DataEvent, GraphEntity, User
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from test_in_graph import _Team, _team
from test_run_file_routes import (
    _TRF_DEVICES,
    _TRF_PER_SEGMENT,
    _trf_code,
    _trf_read,
    _trf_recorded,
    _TrfRun,
)
from test_run_lost_heartbeat import stale_checkpoint

_TLC_WAIT = 10.0


async def _tlc_lost(db: AsyncSession, app: FastAPI, team: _Team, segments: int) -> _TrfRun:
    """A running record no capture holds whose last checkpoint is stale (review round 2, T1.2):
    its process is gone."""
    lost = await _trf_recorded(db, app, team, segments=segments, running=True)
    await stale_checkpoint(db, lost.run)
    return lost


def _tlc_held(app: FastAPI, monkeypatch: pytest.MonkeyPatch, run_id: uuid.UUID) -> None:
    """The run held by a capture of this process, as while it records."""
    monkeypatch.setitem(app.state.bench_runs.active, run_id, object())


async def _tlc_status(client: AsyncClient, url: str, headers: dict[str, str]) -> Any:
    response = await client.get(url, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["data"]["summary"]["status"]


async def test_a_lost_run_reads_interrupted_and_its_recording_is_exported(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    lost = await _tlc_lost(db, app, team, 2)

    assert await _tlc_status(client, lost.url(), alice_headers) == "interrupted"
    response = await client.get(lost.url("recording"), headers=alice_headers)

    assert response.status_code == 200, response.text
    expected = 2 * _TRF_PER_SEGMENT
    assert _trf_read(response.content) == {device: expected for device in _TRF_DEVICES}


async def test_a_run_a_capture_holds_is_not_exported(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    live = await _trf_recorded(db, app, team, segments=1, running=True)
    _tlc_held(app, monkeypatch, live.run)

    assert await _tlc_status(client, live.url(), alice_headers) == "running"
    response = await client.get(live.url("recording"), headers=alice_headers)

    assert _trf_code(response) == (409, "run_active")


async def test_a_lost_run_is_pinned_and_a_held_one_is_refused(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    lost = await _tlc_lost(db, app, team, 1)
    live = await _trf_recorded(db, app, team, segments=1, running=True)
    _tlc_held(app, monkeypatch, live.run)

    pinned = await client.post(lost.url("pin"), headers=alice_headers)
    refused = await client.post(live.url("pin"), headers=alice_headers)

    assert pinned.status_code == 200, pinned.text
    assert pinned.json()["data"]["pinned"] is True
    assert _trf_code(refused) == (409, "run_active")
    stored = await db.get(GraphEntity, live.run, populate_existing=True)
    assert stored is not None and "pinned" not in stored.attrs


async def _tlc_detail(client: AsyncClient, url: str, headers: dict[str, str]) -> Any:
    response = await client.get(url, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["data"]["summary"]


async def test_a_lost_runs_pin_survives_its_stop(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """The pin closes the lost run as a Stop would, so no later save drops the mark."""
    team = await _team(client, alice_headers, bob_headers)
    lost = await _tlc_lost(db, app, team, 1)

    pinned = await client.post(lost.url("pin"), headers=alice_headers)
    stopped = await client.post(lost.url("stop"), headers=alice_headers)

    assert pinned.status_code == 200, pinned.text
    assert pinned.json()["data"]["status"] == "interrupted"
    assert stopped.status_code == 200, stopped.text
    detail = await _tlc_detail(client, lost.url(), alice_headers)
    assert (detail["status"], detail["pinned"]) == ("interrupted", True)


async def test_a_lost_run_is_made_the_baseline_and_a_held_one_is_refused(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    lost = await _tlc_lost(db, app, team, 1)
    live = await _trf_recorded(db, app, team, segments=1, running=True)
    _tlc_held(app, monkeypatch, live.run)

    marked = await client.post(lost.url("baseline"), headers=alice_headers)
    refused = await client.post(live.url("baseline"), headers=alice_headers)
    stopped = await client.post(lost.url("stop"), headers=alice_headers)

    assert marked.status_code == 200, marked.text
    assert (marked.json()["data"]["status"], marked.json()["data"]["baseline"]) == (
        "interrupted",
        True,
    )
    assert _trf_code(refused) == (409, "run_active")
    assert stopped.status_code == 200, stopped.text
    assert (await _tlc_detail(client, lost.url(), alice_headers))["baseline"] is True
    stored = await db.get(GraphEntity, live.run, populate_existing=True)
    assert stored is not None and "baseline" not in stored.attrs
    assert stored.attrs["summary"]["status"] == "running"


async def test_closing_a_lost_run_to_mark_it_stops_it_once_and_writes_it_up(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """The pin closes the lost run as a Stop does: one `bench.run_stopped` and the run's one
    write-up. The baseline after it finds the run closed and stops nothing again."""
    team = await _team(client, alice_headers, bob_headers)
    await db.execute(update(User).values(data_collection_consent=True))
    await db.commit()
    lost = await _tlc_lost(db, app, team, 1)

    pinned = await client.post(lost.url("pin"), headers=alice_headers)
    marked = await client.post(lost.url("baseline"), headers=alice_headers)
    await app.state.write_ups.settled(lost.run, _TLC_WAIT)

    assert (pinned.status_code, marked.status_code) == (200, 200), marked.text
    events = await db.scalars(select(DataEvent).where(DataEvent.event_type == RUN_STOPPED))
    stops = [event.payload for event in events if event.payload["run_id"] == str(lost.run)]
    assert stops == [{"run_id": str(lost.run), "status": "interrupted"}]
    stored = await db.get(GraphEntity, lost.run, populate_existing=True)
    assert stored is not None and stored.attrs["write_up"]["state"] == "written"
    assert (stored.attrs["pinned"], stored.attrs["baseline"]) == (True, True)


async def test_a_save_carries_the_records_pin_and_baseline_over(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """The safety net: a lost run marked before the routes closed it first (an older API) keeps
    both marks through the save of the stop that closes it."""
    team = await _team(client, alice_headers, bob_headers)
    lost = await _trf_recorded(db, app, team, segments=1, running=True)
    row = await db.get(GraphEntity, lost.run, populate_existing=True)
    assert row is not None
    row.attrs = {**row.attrs, "pinned": True, "baseline": True}
    await db.commit()

    stopped = await client.post(lost.url("stop"), headers=alice_headers)

    assert stopped.status_code == 200, stopped.text
    detail = await _tlc_detail(client, lost.url(), alice_headers)
    assert (detail["status"], detail["pinned"], detail["baseline"]) == ("interrupted", True, True)
