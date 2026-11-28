"""SOLUSDEV-330 P4 review round 1 (S4.5): a sensor artifact belongs to one run, also when two
imports naming it race (docs/api/bench-runs.md, "Imports").

`POST /bench/runs/import` takes the project's lock before it checks that no run lists the
sensor, so two imports of one project naming one sensor run one after the other: the first
lists it, the second is the 404 `not_found` an import naming a listed sensor always gets.
"""

from __future__ import annotations

import asyncio
import uuid
from contextlib import suppress
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.hardware.presence import PreparePresence
from solus_api.livebench.runs import store
from solus_api.livebench.runs.models import RunManifest
from solus_api.models import Artifact, GraphEntity
from solus_api.services.artifacts import PRESENCE_TOOL, RUN_SENSOR_TOOL, fetch_artifact_bytes
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_firmware_presence import fixture_service
from test_hardware_router import _hw_project, _robot
from test_run_analysis import manifest as _tri_fixture
from test_runs_import_v3 import _tri_base, _tri_file

#: How long a save waits for the other import to reach its own save: both get there before the
#: fix (the race), only one with it (the other waits on the project's lock).
_RSC_MEET_SECONDS = 1.0


def _rsc_manifest(robot: uuid.UUID, sensor: uuid.UUID) -> bytes:
    started = _tri_fixture().started_at
    listed = {"artifact_id": str(sensor), "timestamp": started.isoformat(), "kind": "camera"}
    data: dict[str, Any] = {**_tri_base(robot, 3), "sensors": [{**listed, "device_id": "cam/0"}]}
    return RunManifest.model_validate(data).model_dump_json().encode()


def _rsc_meeting(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each save waits (bounded) for a second save to arrive, so two imports that both passed
    the listing check save together."""
    original, arrived, both = store.save, [0], asyncio.Event()

    async def save(*args: Any, **kwargs: Any) -> Any:
        arrived[0] += 1
        if arrived[0] >= 2:
            both.set()
        with suppress(TimeoutError):
            await asyncio.wait_for(both.wait(), _RSC_MEET_SECONDS)
        return await original(*args, **kwargs)

    monkeypatch.setattr(store, "save", save)


async def test_two_imports_racing_for_one_sensor_list_it_once(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, _ = await _hw_project(client, alice_headers)
    robot = await _robot(client, alice_headers, project)
    project_id, robot_id = uuid.UUID(project), uuid.UUID(robot["id"])
    sensor = await _tri_file(db, app, project_id, b"one camera frame")
    manifests = [
        await _tri_file(db, app, project_id, _rsc_manifest(robot_id, sensor)) for _ in "ab"
    ]
    url = f"/api/v1/projects/{project}/bench/runs/import"
    bodies = [
        {"robot_id": robot["id"], "artifact_id": str(m), "name": "In", "origin": "recorded"}
        for m in manifests
    ]
    _rsc_meeting(monkeypatch)

    answers = await asyncio.gather(
        *(client.post(url, headers=alice_headers, json=body) for body in bodies)
    )

    codes = sorted(answer.status_code for answer in answers)
    assert codes == [201, 404], [answer.text for answer in answers]
    refused = next(answer for answer in answers if answer.status_code == 404)
    assert refused.json()["error"]["code"] == "not_found"
    listing = select(GraphEntity.id).where(
        GraphEntity.project_id == project_id,
        GraphEntity.kind == store.RUN_KIND,
        GraphEntity.attrs[store.SENSOR_IDS].contains([str(sensor)]),
    )
    assert len(list(await db.scalars(listing))) == 1


async def test_an_import_does_not_claim_a_presence_plans_source_as_its_sensor(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    tmp_path: Path,
) -> None:
    """Merge review M1 (ruling G1.4): an import claims only a plain upload. Alice's own presence
    plan's source is an artifact with an owner, so an import naming it as a sensor is the 404
    `not_found` of an unknown sensor: it keeps its `source_tool` and retention, and the plan
    still reads it for her."""
    service, robot, brain = await fixture_service(client, alice_headers, db, tmp_path)
    body = PreparePresence(profile_id="uno_avr", kind="heartbeat", channel="uno.alive")
    plan = await db.get(
        GraphEntity, uuid.UUID((await service.prepare(robot, brain, body))["plan_id"])
    )
    await db.commit()
    assert plan is not None
    source = uuid.UUID(plan.attrs["source_artifact_id"])
    held = await db.get(Artifact, source)
    assert held is not None
    retained = held.retained
    project = service.project_id
    manifest = await _tri_file(db, app, project, _rsc_manifest(robot, source))
    imported = await client.post(
        f"/api/v1/projects/{project}/bench/runs/import",
        headers=alice_headers,
        json={
            "robot_id": str(robot),
            "artifact_id": str(manifest),
            "name": "In",
            "origin": "recorded",
        },
    )

    assert imported.status_code == 404, imported.text
    assert imported.json()["error"]["code"] == "not_found"
    kept = await db.get(Artifact, source, populate_existing=True)
    assert kept is not None
    assert (kept.source_tool, kept.retained) == (PRESENCE_TOOL, retained)
    with bind_scope(GraphReadScope(project, viewer_id=service.user_id)):
        _, data = await fetch_artifact_bytes(
            db,
            service.store,
            project_id=project,
            artifact_id=source,
            requester_id=service.user_id,
            ttl_seconds=3600,
            max_bytes=1024,
        )
    assert data == b"// status only"


async def test_an_import_does_not_claim_an_upload_filed_in_solus_as_its_sensor(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
) -> None:
    """P5b review round 1 (#3, ruling R3.2): an import claims only an unfiled upload. Alice files
    her upload into `.solus`, then imports a run naming it as a sensor: the 404 `not_found` of an
    unknown sensor, and the upload stays hers, unmarked, with an entry she can still edit and
    delete. An unfiled upload imports, and a later save of that run (its sensor marked by now)
    still passes."""
    project, _ = await _hw_project(client, alice_headers)
    robot = await _robot(client, alice_headers, project)
    project_id, robot_id = uuid.UUID(project), uuid.UUID(robot["id"])
    base = f"/api/v1/projects/{project}"
    filed_upload = await _tri_file(db, app, project_id, b"a filed camera frame")
    filed = await client.post(
        f"{base}/solus/documentation/entries",
        headers=alice_headers,
        json={"kind": "artifact", "artifact_id": str(filed_upload), "name": "frame"},
    )
    assert filed.status_code == 201, filed.text
    entry_url = f"{base}/solus/entries/{filed.json()['data']['id']}"

    async def imported(sensor: uuid.UUID) -> Any:
        manifest = await _tri_file(db, app, project_id, _rsc_manifest(robot_id, sensor))
        body = {"robot_id": robot["id"], "artifact_id": str(manifest), "name": "In"}
        return await client.post(
            f"{base}/bench/runs/import", headers=alice_headers, json=body | {"origin": "recorded"}
        )

    refused = await imported(filed_upload)

    assert refused.status_code == 404, refused.text
    assert refused.json()["error"]["code"] == "not_found"
    kept = await db.get(Artifact, filed_upload, populate_existing=True)
    assert kept is not None
    assert (kept.source_tool, kept.retained, kept.deleted_at) == (None, True, None)
    edited = await client.patch(entry_url, headers=alice_headers, json={"text": "x"})
    assert edited.status_code == 409, edited.text  # reachable: an artifact entry is not edited
    assert (await client.delete(entry_url, headers=alice_headers)).status_code == 204

    fresh = await _tri_file(db, app, project_id, b"an unfiled camera frame")
    accepted = await imported(fresh)
    assert accepted.status_code == 201, accepted.text
    entity = await db.get(GraphEntity, uuid.UUID(accepted.json()["data"]["id"]))
    assert entity is not None
    owner = uuid.UUID(entity.attrs["created_by"])
    manifest = RunManifest.model_validate_json(_rsc_manifest(robot_id, fresh))
    await store.save(
        db, app.state.artifact_store, entity, store.summary(entity), manifest, owner, final=True
    )
    marked = await db.get(Artifact, fresh, populate_existing=True)
    assert marked is not None and marked.source_tool == RUN_SENSOR_TOOL
