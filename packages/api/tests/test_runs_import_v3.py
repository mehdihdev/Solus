"""SOLUSDEV-330 P4-20: what `POST /bench/runs/import` keeps of a version-3 manifest
(docs/api/bench-runs.md, "Imports"; P4 spec 6.A13).

An imported manifest names no segment and no revision: a version-3 manifest imports with
`segments` and `revisions` emptied and keeps its overview and its sample, so a manifest naming
another project's segment imports without it. A finding's headline and a cause's texts that hold
a local path import scrubbed, as a part's `code_site` is (`snapshot._text`). Versions 1 and 2
import as before."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.graph import kinds
from solus_api.livebench.runs.models import RunManifest
from solus_api.livebench.runs.snapshot import portable_manifest
from solus_api.models import Artifact, Domain, GraphEntity, User
from solus_api.services.artifacts import RECORDING_TOOL, create_artifact
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_hardware_router import _hw_project, _robot
from test_run_analysis import manifest as _tri_fixture

_TRI_PATH = "/home/x/robot/arm.py"
Build = Callable[[uuid.UUID, uuid.UUID], Awaitable[dict[str, Any]]]


def _tri_base(robot: uuid.UUID, version: int) -> dict[str, Any]:
    """The fixture run (three packets of one joint) as a manifest of `robot` at `version`, with
    no part (an import cannot invent graph parts) and its subject derived again."""
    data: dict[str, Any] = _tri_fixture().model_dump(mode="json", exclude={"subject"})
    return {**data, "schema_version": version, "robot_id": str(robot), "parts": []}


def _tri_overview_row(start: Any) -> dict[str, Any]:
    return {
        "device_id": "fixture/joint",
        "signal": "position",
        "unit": "deg",
        "count": 3,
        "first_at": start.isoformat(),
        "last_at": (start + timedelta(seconds=2)).isoformat(),
        "min": 0.0,
        "max": 0.0,
        "lo": [0.0, 0.0, 0.0],
        "hi": [0.0, 0.0, 0.0],
    }


def _tri_finding_row(finding: uuid.UUID, start: Any) -> dict[str, Any]:
    """A finding whose headline and cause texts name a local path beside plain text."""
    return {
        "finding_id": str(finding),
        "rule_id": "tracking_error_stall",
        "subjects": [],
        "severity": "warning",
        "count": 1,
        "first_seen": start.isoformat(),
        "last_seen": start.isoformat(),
        "headline": f"stalled in {_TRI_PATH}",
        "causes": [
            {
                "kind": "software_command",
                "evidence_for": [f"see {_TRI_PATH}", "the command kept rising"],
                "evidence_against": ["C:\\robot\\log.txt", "no reset"],
            }
        ],
    }


def _tri_v3(
    robot: uuid.UUID, *, segment: uuid.UUID, finding: uuid.UUID | None = None
) -> dict[str, Any]:
    """The fixture run as a version-3 manifest: its overview, one segment naming `segment`, one
    revision row and, with `finding`, the finding of `_tri_finding_row`."""
    start = _tri_fixture().started_at
    segment_row = {
        "artifact_id": str(segment),
        "index": 0,
        "from_at": start.isoformat(),
        "to_at": (start + timedelta(seconds=2)).isoformat(),
        "message_count": 3,
        "bytes": 64,
    }
    return {
        **_tri_base(robot, 3),
        "devices": ["fixture/joint"],
        "overview_bucket_ms": 1000,
        "overview": [_tri_overview_row(start)],
        "segments": [segment_row],
        "revisions": [{"what": "code_commit", "state": "unknown", "reason": "not synced"}],
        "findings": [_tri_finding_row(finding, start)] if finding is not None else [],
    }


async def _tri_alice(db: AsyncSession) -> uuid.UUID:
    user = await db.scalar(select(User).where(User.email == "alice@example.com"))
    assert user
    return user.id


async def _tri_file(
    db: AsyncSession,
    app: FastAPI,
    project: uuid.UUID,
    data: bytes,
    tool: str | None = None,
) -> uuid.UUID:
    """Alice's artifact of `data` in `project`."""
    artifact = await create_artifact(
        db,
        app.state.artifact_store,
        project_id=project,
        created_by=await _tri_alice(db),
        data=data,
        media_type="application/json",
        source_tool=tool,
        tool_call_id=None,
    )
    await db.commit()
    return artifact.id


async def _tri_import(
    client: AsyncClient, app: FastAPI, db: AsyncSession, headers: dict[str, str], build: Build
) -> Any:
    """A fresh project's robot, `build(project, robot)` uploaded as Alice's artifact, imported
    for that robot; answers the stored manifest as the run's detail reads it."""
    from solus_api.livebench.runs.router import router

    if not any(getattr(route, "path", "").endswith("/runs/import") for route in app.routes):
        app.include_router(router)
    project, _ = await _hw_project(client, headers)
    robot = await _robot(client, headers, project)
    run = RunManifest.model_validate(await build(uuid.UUID(project), uuid.UUID(robot["id"])))
    artifact = await _tri_file(db, app, uuid.UUID(project), run.model_dump_json().encode())
    url = f"/api/v1/projects/{project}/bench/runs"
    body = {
        "robot_id": robot["id"],
        "artifact_id": str(artifact),
        "name": "Imported",
        "origin": "recorded",
    }
    response = await client.post(url + "/import", headers=headers, json=body)
    assert response.status_code == 201, response.text
    detail = await client.get(f"{url}/{response.json()['data']['id']}", headers=headers)
    assert detail.status_code == 200, detail.text
    return detail.json()["data"]["manifest"]


async def test_a_version_3_manifest_imports_without_segments_and_revisions(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    """Its overview, devices and sample are kept; the segment it names (another project's) and
    its revision rows are not, and that segment's artifact is left as it was."""
    other, _ = await _hw_project(client, alice_headers)
    foreign = await _tri_file(db, app, uuid.UUID(other), b"mcap", RECORDING_TOOL)

    async def build(project: uuid.UUID, robot: uuid.UUID) -> dict[str, Any]:
        return _tri_v3(robot, segment=foreign)

    stored = await _tri_import(client, app, db, alice_headers, build)

    assert (stored["segments"], stored["revisions"]) == ([], [])
    assert stored["schema_version"] == 3
    assert stored["overview_bucket_ms"] == 1000
    assert [row["device_id"] for row in stored["overview"]] == ["fixture/joint"]
    assert stored["devices"] == ["fixture/joint"]
    assert len(stored["packets"]) == 3
    left = await db.get(Artifact, foreign, populate_existing=True)
    assert left is not None and left.deleted_at is None and left.retained is False


async def test_a_headline_and_cause_texts_holding_a_local_path_import_scrubbed(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    async def build(project: uuid.UUID, robot: uuid.UUID) -> dict[str, Any]:
        finding = GraphEntity(
            project_id=project, kind=kinds.FINDING, domain=Domain.PROJECT, origin="system"
        )
        finding.name, finding.attrs = "Stall", {}
        db.add(finding)
        await db.commit()
        return _tri_v3(robot, segment=uuid.uuid4(), finding=finding.id)

    stored = await _tri_import(client, app, db, alice_headers, build)

    (finding,) = stored["findings"]
    assert finding["headline"] is None
    (cause,) = finding["causes"]
    assert cause["kind"] == "software_command"
    assert cause["evidence_for"] == ["the command kept rising"]
    assert cause["evidence_against"] == ["no reset"]
    assert _TRI_PATH not in str(stored)


def test_portable_manifest_scrubs_findings_as_it_scrubs_a_parts_code_site() -> None:
    """The pure step: the part's `code_site` and the finding's texts go through one `_text`; a
    plain headline is kept whole, and the manifest it was given is not changed."""
    data = _tri_v3(uuid.uuid4(), segment=uuid.uuid4(), finding=uuid.uuid4())
    part = {**_tri_fixture().parts[0].model_dump(mode="json"), "code_site": _TRI_PATH}
    run = RunManifest.model_validate({**data, "parts": [part]})
    plain = run.findings[0].model_copy(update={"headline": "the elbow stalled"})
    given = run.model_copy(update={"findings": [*run.findings, plain]})

    result = portable_manifest(given)

    assert result.parts[0].code_site is None
    assert [finding.headline for finding in result.findings] == [None, "the elbow stalled"]
    assert (result.segments, result.revisions) == ([], [])
    assert (result.overview, result.packets, result.devices) == (
        run.overview,
        run.packets,
        run.devices,
    )
    assert given.findings[0].headline == f"stalled in {_TRI_PATH}"
    assert (len(given.segments), len(given.revisions)) == (1, 1)


async def test_versions_1_and_2_import_as_before(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    for version in (1, 2):

        async def build(
            project: uuid.UUID, robot: uuid.UUID, version: int = version
        ) -> dict[str, Any]:
            return _tri_base(robot, version)

        stored = await _tri_import(client, app, db, alice_headers, build)

        assert stored["schema_version"] == version
        assert len(stored["packets"]) == 3
        assert (stored["segments"], stored["revisions"], stored["overview"]) == ([], [], [])
