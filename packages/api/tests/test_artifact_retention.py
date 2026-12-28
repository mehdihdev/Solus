"""Retention semantics — one-shot consumption (including the concurrent-race
guarantee), the TTL sweep, and post-expiry/post-consume 404s
(docs/api/artifacts.md §4.2/§4.3)."""

import asyncio
import io
import uuid
from datetime import timedelta
from typing import Any

from conftest import create_project, create_team, me
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.models import Artifact, utcnow
from solus_api.services.artifacts import sweep_expired_artifacts
from solus_api.storage import LocalArtifactStore
from sqlalchemy.ext.asyncio import AsyncSession


async def _project(client: AsyncClient, headers: dict[str, str]) -> str:
    await me(client, headers)
    team = await create_team(client, headers)
    project = await create_project(client, headers, team["id"])
    project_id: str = project["id"]
    return project_id


async def _upload(client: AsyncClient, headers: dict[str, str], project_id: str) -> dict[str, Any]:
    resp = await client.post(
        f"/api/v1/projects/{project_id}/artifacts",
        data={"media_type": "application/zip"},
        files={"file": ("export.zip", io.BytesIO(b"cad bytes"), "application/octet-stream")},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    data: dict[str, Any] = resp.json()["data"]
    return data


async def test_content_fetch_is_non_destructive_and_repeatable(
    client: AsyncClient, alice_headers: dict[str, str]
) -> None:
    """Phase 4 H1/M3 fix: a plain member GET of the content route must NEVER
    destroy the artifact — one-shot consumption is exclusive to
    `consume_tool_artifact` (the bridge acquirer's internal path), never the
    generic HTTP route. A member can read the same artifact repeatedly."""
    project_id = await _project(client, alice_headers)
    ref = await _upload(client, alice_headers, project_id)
    artifact_id = ref["artifact_id"]

    first = await client.get(
        f"/api/v1/projects/{project_id}/artifacts/{artifact_id}/content", headers=alice_headers
    )
    assert first.status_code == 200
    assert first.content == b"cad bytes"
    assert first.headers["content-type"] == "application/zip"

    second = await client.get(
        f"/api/v1/projects/{project_id}/artifacts/{artifact_id}/content", headers=alice_headers
    )
    assert second.status_code == 200  # still live: reads never consume
    assert second.content == b"cad bytes"

    metadata = await client.get(
        f"/api/v1/projects/{project_id}/artifacts/{artifact_id}", headers=alice_headers
    )
    assert metadata.status_code == 200


async def test_concurrent_reads_both_succeed(
    client: AsyncClient, alice_headers: dict[str, str]
) -> None:
    """Companion to the non-destructive-read test: concurrent member reads of
    the SAME artifact must both succeed (no row-lock contention/soft-delete
    race exists anymore on this route — that guarantee lives exclusively in
    `consume_tool_artifact`, covered by `test_mcp_acquire_artifact.py`'s
    `test_replayed_artifact_is_consumed_exactly_once` /
    `test_consume_tool_artifact_is_one_shot`)."""
    project_id = await _project(client, alice_headers)
    ref = await _upload(client, alice_headers, project_id)
    artifact_id = ref["artifact_id"]
    url = f"/api/v1/projects/{project_id}/artifacts/{artifact_id}/content"

    results = await asyncio.gather(
        client.get(url, headers=alice_headers),
        client.get(url, headers=alice_headers),
    )
    assert [r.status_code for r in results] == [200, 200]
    assert all(r.content == b"cad bytes" for r in results)


async def test_expired_artifact_is_404_on_metadata_and_content(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession, app: FastAPI
) -> None:
    project_id = await _project(client, alice_headers)
    ref = await _upload(client, alice_headers, project_id)
    artifact_id = uuid.UUID(ref["artifact_id"])

    # Force expiry without waiting out the real TTL: push created_at into the past.
    app.state.settings.artifact_ttl_seconds = 1
    artifact = await db.get(Artifact, artifact_id)
    assert artifact is not None
    artifact.created_at = utcnow() - timedelta(seconds=10)
    await db.commit()

    metadata = await client.get(
        f"/api/v1/projects/{project_id}/artifacts/{artifact_id}", headers=alice_headers
    )
    assert metadata.status_code == 404

    content = await client.get(
        f"/api/v1/projects/{project_id}/artifacts/{artifact_id}/content", headers=alice_headers
    )
    assert content.status_code == 404


async def test_sweep_removes_expired_bytes_and_marks_row_deleted(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession, app: FastAPI
) -> None:
    project_id = await _project(client, alice_headers)
    ref = await _upload(client, alice_headers, project_id)
    artifact_id = uuid.UUID(ref["artifact_id"])

    artifact = await db.get(Artifact, artifact_id)
    assert artifact is not None
    artifact.created_at = utcnow() - timedelta(hours=2)
    await db.commit()

    store: LocalArtifactStore = app.state.artifact_store
    assert (store.root / str(artifact_id)).exists()

    processed = await sweep_expired_artifacts(db, store, ttl_seconds=3600)
    assert processed == 1
    assert not (store.root / str(artifact_id)).exists()

    refreshed = await db.get(Artifact, artifact_id)
    assert refreshed is not None
    assert refreshed.deleted_at is not None


async def test_sweep_ignores_live_artifacts(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession, app: FastAPI
) -> None:
    project_id = await _project(client, alice_headers)
    await _upload(client, alice_headers, project_id)
    store: LocalArtifactStore = app.state.artifact_store
    processed = await sweep_expired_artifacts(db, store, ttl_seconds=3600)
    assert processed == 0


async def test_a_sol_chat_picture_lives_sixty_days_and_a_handoff_still_one_hour(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession, app: FastAPI
) -> None:
    """SOLUSDEV-330: a picture SOL shows in the chat (`render_view`, `make_diagram`) stays
    readable for `CHAT_PICTURE_TTL_SECONDS` (60 days), so a reopened chat still shows it; any
    other artifact keeps the one-hour hand-off TTL, in the read check and the sweep alike."""
    from solus_api.services.artifacts import CHAT_PICTURE_TTL_SECONDS, create_artifact

    assert CHAT_PICTURE_TTL_SECONDS == 60 * 24 * 3600
    project_id = await _project(client, alice_headers)
    user = (await me(client, alice_headers))["id"]
    store: LocalArtifactStore = app.state.artifact_store

    async def made(source_tool: str, media_type: str, age: timedelta) -> uuid.UUID:
        row = await create_artifact(
            db,
            store,
            project_id=uuid.UUID(project_id),
            created_by=uuid.UUID(user),
            data=b"\x89PNG\r\n\x1a\n",
            media_type=media_type,
            source_tool=source_tool,
            tool_call_id=None,
        )
        row.created_at = utcnow() - age
        await db.commit()
        return row.id

    render = await made("render_view", "image/png", timedelta(days=59))
    diagram = await made("make_diagram", "image/svg+xml", timedelta(days=30))
    report = await made("design_report", "application/pdf", timedelta(days=59))
    old_report = await made("design_report", "application/pdf", timedelta(days=61))
    stale = await made("render_view", "image/png", timedelta(days=61))
    handoff = await made("kicad.export_project", "application/zip", timedelta(hours=2))
    untagged = await made("", "image/png", timedelta(hours=2))
    row = await db.get(Artifact, untagged)
    assert row is not None
    row.source_tool = None  # a NULL tool is never mistaken for a chat picture
    await db.commit()

    async def status(artifact_id: uuid.UUID) -> int:
        url = f"/api/v1/projects/{project_id}/artifacts/{artifact_id}/content"
        return (await client.get(url, headers=alice_headers)).status_code

    assert [await status(a) for a in (render, diagram, report)] == [200, 200, 200]
    assert [await status(a) for a in (stale, old_report, handoff)] == [404, 404, 404]
    assert await sweep_expired_artifacts(db, store, ttl_seconds=3600) == 4
    assert [await status(a) for a in (render, diagram, report)] == [200, 200, 200]


async def test_an_upload_cannot_claim_a_chat_picture_tool_to_outlive_the_handoff_ttl(
    client: AsyncClient, alice_headers: dict[str, str]
) -> None:
    """Review (SOLUSDEV-330): `source_tool` is client text on the upload route; the chat-picture
    names are reserved for the server's own tools, so no upload earns the 60-day lifetime."""
    project_id = await _project(client, alice_headers)
    for name in ("render_view", "make_diagram"):
        resp = await client.post(
            f"/api/v1/projects/{project_id}/artifacts",
            data={"media_type": "image/png", "source_tool": name},
            files={"file": ("x.png", io.BytesIO(b"\x89PNG\r\n\x1a\n"), "image/png")},
            headers=alice_headers,
        )
        assert resp.status_code == 422, resp.text
