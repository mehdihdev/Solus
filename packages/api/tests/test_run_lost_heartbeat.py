"""SOLUSDEV-330 P4 review round 2, T1.2: "lost" is the heartbeat rule, the same on every path.

A record that reads `running` is lost only when no capture of this process holds it AND its last
checkpoint (the record's last save: a capture saves it every 2 s) is older than
`LOST_AFTER_SECONDS`. So a recording another API process holds, checkpointed a moment ago, is
never closed by a pin, a baseline or a regenerate here, never reads `interrupted` in the list or
the detail, and its spool files survive this process's restart sweep; once its checkpoints stop
(the process crashed) it is lost: the routes close it and the sweep deletes its leftovers.

"Another process" is a record saved as a capture saves it that this app's capture manager does
not hold.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.livebench.runs.capture import LOST_AFTER_SECONDS, RUN_STOPPED
from solus_api.models import DataEvent, GraphEntity, User, utcnow
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from test_in_graph import _team
from test_run_capture_v3 import _tcv_manager
from test_run_file_routes import _trf_code, _trf_recorded
from test_run_recording_service import _lost_run, _RrsRig
from test_run_recording_service import rig as rig
from test_run_spool_at_record import _trsr_file, _trsr_start
from test_run_subject import _lone_part


async def stale_checkpoint(db: AsyncSession, run_id: uuid.UUID) -> None:
    """The run's last checkpoint older than `LOST_AFTER_SECONDS`: its capture's process is gone."""
    then = utcnow() - timedelta(seconds=LOST_AFTER_SECONDS + 5)
    await db.execute(update(GraphEntity).where(GraphEntity.id == run_id).values(updated_at=then))
    await db.commit()


async def _tlh_status(client: AsyncClient, url: str, headers: dict[str, str]) -> Any:
    response = await client.get(url, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["data"]["summary"]["status"]


async def _tlh_listed(client: AsyncClient, url: str, headers: dict[str, str]) -> dict[str, str]:
    response = await client.get(url, headers=headers)
    assert response.status_code == 200, response.text
    return {row["id"]: row["status"] for row in response.json()["data"]["runs"]}


async def _tlh_stops(db: AsyncSession, run_id: uuid.UUID) -> list[dict[str, Any]]:
    events = await db.scalars(select(DataEvent).where(DataEvent.event_type == RUN_STOPPED))
    return [event.payload for event in events if event.payload["run_id"] == str(run_id)]


async def test_a_record_another_process_checkpointed_a_moment_ago_is_not_lost(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    await db.execute(update(User).values(data_collection_consent=True))
    live = await _trf_recorded(db, app, team, segments=1, running=True)

    detail = await _tlh_status(client, live.url(), alice_headers)
    listed = await _tlh_listed(client, team.url("bench", "runs"), alice_headers)
    pinned = await client.post(live.url("pin"), headers=alice_headers)
    marked = await client.post(live.url("baseline"), headers=alice_headers)
    narrated = await client.post(live.url("narrate"), headers=bob_headers)

    assert (detail, listed[str(live.run)]) == ("running", "running")
    assert _trf_code(pinned) == (409, "run_active")
    assert _trf_code(marked) == (409, "run_active")
    assert _trf_code(narrated) == (409, "run_active")
    stored = await db.get(GraphEntity, live.run, populate_existing=True)
    assert stored is not None and stored.attrs["summary"]["status"] == "running"
    assert "pinned" not in stored.attrs and "baseline" not in stored.attrs
    assert "write_up" not in stored.attrs
    assert await _tlh_stops(db, live.run) == []


async def test_a_record_whose_last_checkpoint_is_stale_is_lost_and_a_pin_closes_it(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    await db.execute(update(User).values(data_collection_consent=True))
    lost = await _trf_recorded(db, app, team, segments=1, running=True)
    await stale_checkpoint(db, lost.run)

    detail = await _tlh_status(client, lost.url(), alice_headers)
    listed = await _tlh_listed(client, team.url("bench", "runs"), alice_headers)
    pinned = await client.post(lost.url("pin"), headers=alice_headers)

    assert (detail, listed[str(lost.run)]) == ("interrupted", "interrupted")
    assert pinned.status_code == 200, pinned.text
    assert (pinned.json()["data"]["status"], pinned.json()["data"]["pinned"]) == (
        "interrupted",
        True,
    )
    assert await _tlh_stops(db, lost.run) == [{"run_id": str(lost.run), "status": "interrupted"}]


async def test_the_sweep_keeps_a_live_records_files_and_deletes_a_stale_ones(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path
) -> None:
    """A crash's run still reads `running`; once its last checkpoint is stale it is lost, and
    the first Record's sweep deletes its leftover file. A run another process checkpointed a
    moment ago keeps its (aged) file."""
    spool = tmp_path / "shared-spool"
    spool.mkdir(mode=0o700)
    part = await _lone_part(db, rig.project, "sweep board", "usb:HEARTBEAT-SWEEP")
    live, crashed = await _lost_run(db, rig, part.id), await _lost_run(db, rig, part.id)
    await db.commit()
    await stale_checkpoint(db, crashed.id)
    live_file = _trsr_file(spool, live.id, aged=True)
    crashed_file = _trsr_file(spool, crashed.id, aged=True)
    ours = _tcv_manager(rig, spool)

    run, _, _ = await _trsr_start(rig, db, ours, "usb:HEARTBEAT-SWEEP-OURS")

    assert run.recording_mode == "full"
    assert live_file.exists()
    assert not crashed_file.exists()
    await ours.aclose()
