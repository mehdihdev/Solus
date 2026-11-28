"""SOLUSDEV-330 P1: `POST /bench/runs/import` needs a robot subject until P6
(docs/api/bench-runs.md): a manifest of a part or of some parts is 422 `validation_error`, and a
robot manifest of another robot stays 404."""

import uuid
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.livebench.runs.models import RunManifest
from sqlalchemy.ext.asyncio import AsyncSession
from test_hardware_router import _hw_project, _robot
from test_run_analysis import manifest as _ri_fixture_manifest


def _ri_part_manifest() -> RunManifest:
    """The fixture run restated as a lone part's run: no `robot_id`."""
    data: dict[str, Any] = _ri_fixture_manifest().model_dump(mode="json")
    part = data["parts"][0]["entity_id"]
    data["robot_id"] = None
    data["subject"] = {"kind": "part", "root_id": part, "part_ids": [part], "source": "live"}
    return RunManifest.model_validate(data)


async def _ri_import(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    headers: dict[str, str],
    run: RunManifest,
    robot_id: str | None = None,
) -> tuple[str, Any]:
    """Upload `run` as an artifact of a fresh project and import it for that project's robot
    (or `robot_id`); answers the runs URL and the import's response."""
    from solus_api.livebench.runs.router import router
    from solus_api.models import User
    from solus_api.services.artifacts import create_artifact
    from sqlalchemy import select

    if not any(getattr(route, "path", "").endswith("/runs/import") for route in app.routes):
        app.include_router(router)
    project, _ = await _hw_project(client, headers)
    robot = await _robot(client, headers, project)
    user = await db.scalar(select(User).where(User.email == "alice@example.com"))
    assert user
    artifact = await create_artifact(
        db,
        app.state.artifact_store,
        project_id=uuid.UUID(project),
        created_by=user.id,
        data=run.model_dump_json().encode(),
        media_type="application/json",
        source_tool=None,
        tool_call_id=None,
    )
    await db.commit()
    url = f"/api/v1/projects/{project}/bench/runs"
    body = {
        "robot_id": robot_id or robot["id"],
        "artifact_id": str(artifact.id),
        "name": "Imported",
        "origin": "recorded",
    }
    return url, await client.post(url + "/import", headers=headers, json=body)


@pytest.mark.asyncio
async def test_importing_a_part_manifest_is_a_validation_error_and_files_nothing(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    run = _ri_part_manifest()
    run.parts = []

    url, result = await _ri_import(client, app, db, alice_headers, run)

    assert result.status_code == 422, result.text
    assert result.json()["error"]["code"] == "validation_error"
    listing = await client.get(url, headers=alice_headers)
    assert listing.json()["data"]["runs"] == []


@pytest.mark.asyncio
async def test_importing_a_robot_manifest_for_another_robot_is_still_not_found(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    run = _ri_fixture_manifest()
    run.parts = []

    _, result = await _ri_import(client, app, db, alice_headers, run)

    assert result.status_code == 404, result.text
    assert result.json()["error"]["code"] == "not_found"
