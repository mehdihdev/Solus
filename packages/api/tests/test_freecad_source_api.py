"""SOLUSDEV-331 T7c: a `freecad` source works through the sources router the way KiCad's does."""

import uuid

import pytest
from fixtures.kicad_audit import Maker, entities_by_ref, new_project, sync
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from test_freecad_document_fixture import MOUNT, document_xml, fcstd_b64

CONNECT = "/api/v1/projects/{}/sources"


@pytest.fixture
def maker(engine: AsyncEngine) -> Maker:
    return async_sessionmaker(engine, expire_on_commit=False)


async def _connect(
    client: AsyncClient, headers: dict[str, str], project_id: uuid.UUID, config: dict[str, str]
) -> tuple[int, dict[str, object]]:
    resp = await client.post(
        CONNECT.format(project_id),
        json={"type": "freecad", "name": "wrist-mount", "config": config},
        headers=headers,
    )
    return resp.status_code, resp.json()


async def test_a_freecad_source_connects_syncs_and_lands_parts(
    client: AsyncClient, alice_headers: dict[str, str], maker: Maker
) -> None:
    project_id = await new_project(client, alice_headers)
    status, body = await _connect(
        client, alice_headers, project_id, {"export": fcstd_b64(document_xml(MOUNT))}
    )
    assert status == 201, body
    source = body["data"]
    assert isinstance(source, dict) and source["type"] == "freecad"
    assert source["status"] == "connected"
    assert "export" not in source["config"]  # bulk content is stored, never echoed

    record = await sync(client, alice_headers, project_id, source["id"])

    assert record["status"] == "succeeded", record
    rows = await entities_by_ref(maker, project_id)
    assert rows and {row.kind for row in rows.values()} == {"part"}
    assert {row.source_connector for row in rows.values()} == {"freecad"}


async def test_an_oversized_freecad_export_is_refused_at_the_boundary(
    client: AsyncClient, alice_headers: dict[str, str]
) -> None:
    project_id = await new_project(client, alice_headers)

    status, _ = await _connect(
        client, alice_headers, project_id, {"export": "A" * (8 * 1024 * 1024 + 1)}
    )

    assert status == 422


@pytest.mark.parametrize("config", [{}, {"export": "!!not base64 or xml!!"}])
async def test_a_freecad_source_with_nothing_usable_does_not_fail_the_connect_silently(
    client: AsyncClient, alice_headers: dict[str, str], config: dict[str, str]
) -> None:
    """Connect may refuse or accept, but a sync of it never reports success with no document."""
    project_id = await new_project(client, alice_headers)
    status, body = await _connect(client, alice_headers, project_id, config)
    if status != 201:
        assert status in (400, 422)
        return
    data = body["data"]
    assert isinstance(data, dict)
    record = await sync(client, alice_headers, project_id, str(data["id"]))
    assert record["status"] != "succeeded"


async def test_the_catalog_lists_freecad_with_its_provider_key(
    client: AsyncClient, alice_headers: dict[str, str]
) -> None:
    resp = await client.get("/api/v1/integrations", headers=alice_headers)

    assert resp.status_code == 200, resp.text
    by_type = {item["type"]: item for item in resp.json()["data"]}
    assert "freecad" in by_type and "kicad" in by_type


def test_an_open_in_freecad_request_validates_and_unknown_tools_do_not() -> None:
    import uuid

    from pydantic import ValidationError
    from solus_api.connectors.local_folder import PROJECT_KINDS
    from solus_api.routers.local_folder import _TOOL_FOR_KIND
    from solus_api.schemas import LocalFolderOpen

    request = LocalFolderOpen(entity_id=uuid.uuid4(), tool="freecad")  # type: ignore[arg-type]

    assert request.tool == "freecad"
    assert _TOOL_FOR_KIND[PROJECT_KINDS["freecad"]] == request.tool
    with pytest.raises(ValidationError):
        LocalFolderOpen(entity_id=uuid.uuid4(), tool="blender")  # type: ignore[arg-type]


def test_freecad_syncs_are_mechanical_and_rescan_on_companion_connect() -> None:
    """SOLUSDEV-331: sync history files a FreeCAD sync under mechanical, and a companion connect
    re-syncs a FreeCAD source like the other companion-read sources."""
    import inspect

    from solus_api.connectors import runtime as connector_runtime
    from solus_api.models import SourceType
    from solus_api.routers import bridge

    assert connector_runtime._SYNC_DOMAIN[SourceType.FREECAD] == "mechanical"
    assert "SourceType.FREECAD" in inspect.getsource(bridge)
