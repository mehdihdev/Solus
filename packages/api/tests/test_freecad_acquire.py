"""SOLUSDEV-331 T7a: the FreeCAD live acquirer (`connectors/freecad_acquire.py`).

`freecad.export_document` takes `{document, format}` and returns a binary `.FCStd` (or bare
`Document.xml`) as the call's one artifact. The acquirer hands the connector what it accepts:
base64 text for a zip, XML text for XML, and declines (never raises) on everything else.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import uuid
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from solus_api.agent.tools.shapes import ToolDescriptor, ToolResult
from solus_api.bridge.allowlist import BridgeToolSpec
from solus_api.bridge.registry import BridgeSession, InMemoryBridgeSessionRegistry
from solus_api.bridge.service import ingest_result
from solus_api.connectors.contracts import Credentials, SyncContext
from solus_api.connectors.freecad import document_xml_from_export
from solus_api.connectors.freecad_acquire import FreecadExportAcquirer, freecad_document_name
from solus_api.connectors.mcp_acquire import BridgeExportAcquirer
from solus_api.models import Artifact, Membership, Project, Role, Team, User
from solus_api.services.artifacts import create_artifact
from solus_api.storage import LocalArtifactStore
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

TOOL = "freecad.export_document"
XML = '<?xml version="1.0"?><Document SchemaVersion="4"><Objects Count="0"/></Document>'


def _fcstd() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("Document.xml", XML)
    return buffer.getvalue()


@dataclass
class World:
    maker: async_sessionmaker[AsyncSession]
    store: LocalArtifactStore
    user_id: uuid.UUID
    team_id: uuid.UUID
    project_id: uuid.UUID
    sessions: InMemoryBridgeSessionRegistry
    sent: list[str]
    live: BridgeSession


def _spec() -> BridgeToolSpec:
    return BridgeToolSpec(
        server="freecad",
        remote_name="export_document",
        descriptor=ToolDescriptor(
            name=TOOL, description="export", params={"type": "object"}, returns={}
        ),
    )


async def _world(engine: AsyncEngine, tmp_path: Path) -> World:
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as db:
        user = User(supabase_user_id=f"fc-{uuid.uuid4().hex}", email="fc@example.com")
        team = Team(name="fc")
        db.add_all([user, team])
        await db.flush()
        db.add(Membership(team_id=team.id, user_id=user.id, role=Role.OWNER))
        project = Project(team_id=team.id, name="fc", created_by=user.id)
        db.add(project)
        await db.commit()
    sent: list[str] = []

    async def send(frame: str) -> None:
        sent.append(frame)

    async def close(code: int) -> None:
        return None

    live = BridgeSession(
        session_id=uuid.uuid4().hex,
        user_id=user.id,
        team_id=team.id,
        project_id=project.id,
        companion_instance_id="i-1",
        companion_version="0.1.0",
        protocol_version=1,
        connected_at=datetime.now(UTC),
        token_exp=datetime.now(UTC),
        inventory=(_spec(),),
        send=send,
        close=close,
        max_inflight=8,
    )
    sessions = InMemoryBridgeSessionRegistry()
    sessions.bind(live)
    return World(
        maker,
        LocalArtifactStore(str(tmp_path / "store")),
        user.id,
        team.id,
        project.id,
        sessions,
        sent,
        live,
    )


def _acquirer(world: World, **overrides: Any) -> FreecadExportAcquirer:
    kwargs: dict[str, Any] = {
        "sessions": world.sessions,
        "sessionmaker": world.maker,
        "store": world.store,
        "project_id": world.project_id,
        "team_id": world.team_id,
        "acting_user_id": world.user_id,
        "tool_name": TOOL,
        "call_cap_bytes": 262_144,
        "artifact_ttl_seconds": 3600,
        "inline_max_bytes": 512,
        **overrides,
    }
    return FreecadExportAcquirer(**kwargs)


def _ctx(**config: Any) -> SyncContext:
    cfg = {"project_path": "/home/e/cad/WristMount.FCStd", **config}
    return SyncContext(credentials=Credentials(token=""), config=cfg)


async def _answer(world: World, data: bytes | None, **value: Any) -> None:
    """The fork and the companion: upload `data` as this call's artifact, rewrite the path."""
    while not world.sent:
        await asyncio.sleep(0.005)
    call = json.loads(world.sent[-1])["data"]
    envelope: dict[str, Any] = {
        "document": "WristMount",
        "format": "fcstd",
        "path": None,
        "size_bytes": len(data or b""),
        "sha256": "f" * 64,
    }
    if data is not None:
        async with world.maker() as db:
            artifact = await create_artifact(
                db,
                world.store,
                project_id=world.project_id,
                created_by=world.live.user_id,
                data=data,
                media_type="application/octet-stream",
                source_tool=call["tool"],
                tool_call_id=call["call_id"],
            )
            await db.commit()
        envelope["artifact_ref"] = {
            "artifact_id": str(artifact.id),
            "uri": artifact.uri,
            "media_type": "application/octet-stream",
            "storage": "local",
            "size_bytes": len(data),
        }
    ingest_result(world.live, ToolResult.success(call["call_id"], {**envelope, **value}))


async def _acquire(world: World, ctx: SyncContext, data: bytes | None, **value: Any) -> Any:
    answer = asyncio.create_task(_answer(world, data, **value))
    try:
        return await _acquirer(world).acquire(ctx)
    finally:
        answer.cancel()


# ----------------------------------------------------------------- the document name


@pytest.mark.parametrize(
    ("config", "name"),
    [
        ({"project_path": "/home/e/cad/WristMount.FCStd"}, "WristMount"),
        ({"project_path": "C:\\Users\\e\\cad\\Wrist Mount-v2.FCStd"}, "Wrist_Mount_v2"),
        ({"project_path": "/x/a.fcstd", "document": "Chosen"}, "Chosen"),
        ({"project_path": "/x/2fast.FCStd"}, None),  # FreeCAD names cannot start with a digit
        ({"project_path": "/x/.FCStd"}, None),
        ({"project_path": "/x/" + "a" * 65 + ".FCStd"}, None),
        ({"document": "bad name!", "project_path": "/x/ok.FCStd"}, None),
        ({"project_path": 7}, None),
        ({}, None),
    ],
)
def test_the_document_name_is_a_valid_docname_or_nothing(
    config: dict[str, Any], name: str | None
) -> None:
    assert freecad_document_name(config) == name


# ---------------------------------------------------------------------------- acquire


async def test_dispatches_document_and_format_never_a_project_path(
    engine: AsyncEngine, tmp_path: Path
) -> None:
    world = await _world(engine, tmp_path)

    await _acquire(world, _ctx(), _fcstd())

    (frame,) = world.sent
    call = json.loads(frame)["data"]
    assert call["tool"] == TOOL
    assert call["args"] == {"document": "WristMount", "format": "fcstd"}  # no `path`: an artifact


async def test_an_fcstd_artifact_becomes_base64_text_the_connector_reads(
    engine: AsyncEngine, tmp_path: Path
) -> None:
    world = await _world(engine, tmp_path)
    data = _fcstd()

    text = await _acquire(world, _ctx(), data)

    assert isinstance(text, str) and base64.b64decode(text, validate=True) == data
    assert document_xml_from_export(text) == XML


async def test_a_bare_document_xml_artifact_becomes_xml_text(
    engine: AsyncEngine, tmp_path: Path
) -> None:
    world = await _world(engine, tmp_path)

    text = await _acquire(world, _ctx(), XML.encode(), format="xml")

    assert text == XML and document_xml_from_export(text) == XML


async def test_the_artifact_is_read_once(engine: AsyncEngine, tmp_path: Path) -> None:
    world = await _world(engine, tmp_path)

    assert await _acquire(world, _ctx(), _fcstd()) is not None

    async with world.maker() as db:
        rows = list(await db.scalars(select(Artifact).where(Artifact.source_tool == TOOL)))
    assert len(rows) == 1 and rows[0].deleted_at is not None  # consumed, never replayable


@pytest.mark.parametrize(
    "data",
    [b"", b"not a zip and not xml", b"\x89PNG\r\n", b"   "],
)
async def test_undecodable_artifact_bytes_decline(
    engine: AsyncEngine, tmp_path: Path, data: bytes
) -> None:
    world = await _world(engine, tmp_path)

    assert await _acquire(world, _ctx(), data) is None


@pytest.mark.parametrize(
    "value",
    [
        {"artifact_path": "/home/e/.solus/art/x.FCStd"},  # the companion never rewrote it
        {"path": "cad/WristMount.FCStd"},  # a workspace file, not an artifact
        {"artifact_ref": "not-a-ref"},
        {"artifact_ref": None},
    ],
)
async def test_a_malformed_or_unrewritten_result_declines(
    engine: AsyncEngine, tmp_path: Path, value: dict[str, Any]
) -> None:
    world = await _world(engine, tmp_path)

    assert await _acquire(world, _ctx(), None, **value) is None


async def test_no_usable_document_name_declines_without_dispatching(
    engine: AsyncEngine, tmp_path: Path
) -> None:
    world = await _world(engine, tmp_path)

    assert await _acquirer(world).acquire(_ctx(project_path="/x/9lives.FCStd")) is None
    assert (
        await _acquirer(world).acquire(SyncContext(credentials=Credentials(token=""), config={}))
        is None
    )
    assert world.sent == []


async def test_companion_without_the_tool_or_without_an_acting_user_declines(
    engine: AsyncEngine, tmp_path: Path
) -> None:
    world = await _world(engine, tmp_path)
    bare = InMemoryBridgeSessionRegistry()

    assert await _acquirer(world, sessions=bare).acquire(_ctx()) is None
    assert await _acquirer(world, acting_user_id=None).acquire(_ctx()) is None
    assert await _acquirer(world, tool_name="freecad.measure").acquire(_ctx()) is None
    assert world.sent == []


async def test_a_dispatch_timeout_declines(engine: AsyncEngine, tmp_path: Path) -> None:
    world = await _world(engine, tmp_path)

    result = await _acquirer(world, dispatch_timeout_seconds=0.05).acquire(_ctx())

    assert result is None and len(world.sent) == 1


async def test_a_bridge_acquirer_can_be_rebound_to_the_freecad_protocol(
    engine: AsyncEngine, tmp_path: Path
) -> None:
    """The registry's factory hands out a plain `BridgeExportAcquirer`; same scope, FreeCAD
    protocol."""
    world = await _world(engine, tmp_path)
    plain = BridgeExportAcquirer(
        sessions=world.sessions,
        sessionmaker=world.maker,
        store=world.store,
        project_id=world.project_id,
        team_id=world.team_id,
        acting_user_id=world.user_id,
        tool_name=TOOL,
        call_cap_bytes=262_144,
        artifact_ttl_seconds=3600,
        inline_max_bytes=512,
    )

    rebound = FreecadExportAcquirer.rebind(plain)

    assert isinstance(rebound, FreecadExportAcquirer)
    answer = asyncio.create_task(_answer(world, _fcstd()))
    try:
        assert await rebound.acquire(_ctx()) is not None
    finally:
        answer.cancel()
    assert json.loads(world.sent[0])["data"]["args"]["format"] == "fcstd"
