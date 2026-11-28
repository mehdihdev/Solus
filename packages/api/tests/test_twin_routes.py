"""SOLUSDEV-330 P8-09: the twin routes (spec 1.13; docs/api/bench-scene.md "The routes").

`GET /bench/twin`, `POST /bench/twin/meshes`, `GET /bench/twin/meshes/{mesh_id}` and
`GET /bench/cad-nodes`: their shapes and codes, the mesh read's live rule and its
`Cache-Control`, the two 429s with their `rate_limit.exceeded`, the request's counted event, and
zero connector calls on every route.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Final

import httpx
import pytest
import respx
from conftest import create_project, create_team, me
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.connectors.onshape import OnshapeConnector
from solus_api.livebench.twin import twin_meshes
from solus_api.models import (
    CadTwinMesh,
    DataEvent,
    GraphEntity,
    Source,
    SourceStatus,
    SourceType,
    User,
)
from solus_api.routers import sources as sources_router
from solus_api.services.artifacts import TWIN_MESH_TOOL, create_artifact
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from test_twin_service import _tts_leaf, _tts_mesh
from test_twin_walk import _ttw_node

_TTR_MESH: Final = b'{"k1": {"vertices": [0, 0, 0, 1, 0, 0, 0, 1, 0]}}'
_TTR_NO_STORE: Final = "private, no-store"


@dataclass(frozen=True)
class _TtrWorld:
    """Alice's project with one connected CAD source and an assembly root."""

    project: str
    team: str
    alice: uuid.UUID
    source: Source
    root: GraphEntity

    def url(self, *parts: str) -> str:
        return "/".join((f"/api/v1/projects/{self.project}/bench", *parts))


async def _ttr_world(client: AsyncClient, headers: dict[str, str], db: AsyncSession) -> _TtrWorld:
    alice = uuid.UUID((await me(client, headers))["id"])
    team = await create_team(client, headers)
    project = await create_project(client, headers, team["id"])
    await db.execute(update(User).where(User.id == alice).values(data_collection_consent=True))
    source = Source(
        project_id=uuid.UUID(project["id"]),
        team_id=uuid.UUID(team["id"]),
        name="CAD",
        type=SourceType.ONSHAPE,
        status=SourceStatus.CONNECTED,
        secret_ref="test-reference",
        config={"documents": ["doc"]},
    )
    db.add(source)
    await db.flush()
    root = await _ttw_node(db, source, "Assembly", "R", assembly=True)
    await db.commit()
    return _TtrWorld(project["id"], team["id"], alice, source, root)


async def _ttr_ready(
    app: FastAPI, db: AsyncSession, world: _TtrWorld, element: str = "el"
) -> tuple[GraphEntity, CadTwinMesh]:
    """A leaf of `element` (key `k1`) with a ready mesh whose bytes are in the store."""
    leaf = await _tts_leaf(db, world.source, world.root, "plate", element, "k1")
    artifact = await create_artifact(
        db,
        app.state.artifact_store,
        project_id=world.source.project_id,
        created_by=world.alice,
        data=_TTR_MESH,
        media_type="application/json",
        source_tool=TWIN_MESH_TOOL,
        tool_call_id=None,
    )
    row = await _tts_mesh(db, world.source, element, ["k1"], 1, artifact_id=artifact.id)
    await db.commit()
    return leaf, row


async def _ttr_events(db: AsyncSession, kind: str) -> list[dict[str, Any]]:
    rows = await db.scalars(
        select(DataEvent).where(DataEvent.event_type == kind).order_by(DataEvent.id)
    )
    return [dict(row.payload) for row in rows]


def _ttr_dispatch(monkeypatch: pytest.MonkeyPatch, answer: bool = True) -> list[tuple[Any, ...]]:
    """`dispatch_mesh_jobs` recorded (no job runs in a route test); it answers `answer`."""
    seen: list[tuple[Any, ...]] = []

    async def dispatch(row_ids: Any, **kwargs: Any) -> bool:
        seen.append((tuple(row_ids), kwargs.get("arq_pool")))
        return answer

    monkeypatch.setattr(twin_meshes, "dispatch_mesh_jobs", dispatch)
    return seen


@contextmanager
def _ttr_no_calls(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """Every outbound path a route could take, refused or counted: a catch-all at the transport,
    the connector's client and its token request raising, the scoped factory and the sync
    enqueue recorded."""
    counts: dict[str, Any] = {"builds": [], "syncs": []}

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("a twin route reached a connector")

    registry = app.state.connector_registry
    monkeypatch.setattr(OnshapeConnector, "http", staticmethod(refuse))
    monkeypatch.setattr(OnshapeConnector, "_token_request", refuse)
    monkeypatch.setattr(registry, "create_scoped", lambda *a, **k: counts["builds"].append(a))

    async def enqueue(*args: Any, **_kwargs: Any) -> None:
        counts["syncs"].append(args)

    monkeypatch.setattr(sources_router, "enqueue_sync", enqueue)
    with respx.mock(assert_all_called=False) as router:
        counts["transport"] = router.route().mock(return_value=httpx.Response(599))
        yield counts


# ------------------------------------------------------------------------ shapes and codes


async def test_the_twin_read_answers_the_twin_and_bounds_its_inputs(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    leaf = await _tts_leaf(db, world.source, world.root, "plate", "el", "k1")
    await db.commit()

    read = await client.get(
        world.url("twin"), params={"root": str(world.root.id)}, headers=alice_headers
    )

    assert read.status_code == 200, read.text
    data = read.json()["data"]
    assert sorted(data) == sorted(
        ["roots", "bodies", "joints", "groups", "bindings", "links", "synced_at", "cut", "pinned"]
    )
    assert [body["cad_node_id"] for body in data["bodies"]] == [str(leaf.id)]
    assert data["bodies"][0]["reason"] == "no_stored_geometry"
    roots = {"root": [str(uuid.uuid4()) for _ in range(9)]}
    parts = {"part": [str(uuid.uuid4()) for _ in range(65)]}
    for params in (roots, parts, {"root": ["not-a-uuid"]}):
        refused = await client.get(world.url("twin"), params=params, headers=alice_headers)
        assert refused.status_code == 422, refused.text
        assert refused.json()["error"]["code"] == "validation_error"
    nothing = await client.get(world.url("twin"), headers=alice_headers)
    assert nothing.status_code == 200 and nothing.json()["data"]["roots"] == []


async def test_asking_for_meshes_queues_rows_dispatches_them_and_emits_counts_only(
    client: AsyncClient,
    alice_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    leaf = await _tts_leaf(db, world.source, world.root, "plate", "el", "k1")
    await db.commit()
    dispatched = _ttr_dispatch(monkeypatch)

    asked = await client.post(
        world.url("twin", "meshes"), json={"cad_node_ids": [str(leaf.id)]}, headers=alice_headers
    )

    assert asked.status_code == 202, asked.text
    assert asked.json()["data"] == {"queued": 1, "ready": 0, "refused": 0}
    rows = list(await db.scalars(select(CadTwinMesh)))
    assert [(row.status, row.element_key) for row in rows] == [("queued", "el")]
    assert dispatched == [((rows[0].id,), None)]
    assert await _ttr_events(db, "bench.twin_meshes_requested") == [
        {"queued": 1, "ready": 0, "refused": 0}
    ]
    bads: list[dict[str, Any]] = [{"cad_node_ids": []}, {"cad_node_ids": [str(leaf.id)], "x": 1}]
    for bad in bads:
        refused = await client.post(world.url("twin", "meshes"), json=bad, headers=alice_headers)
        assert refused.status_code == 422, refused.text
    many = {"cad_node_ids": [str(uuid.uuid4()) for _ in range(129)]}
    too_many = await client.post(world.url("twin", "meshes"), json=many, headers=alice_headers)
    assert too_many.status_code == 422


async def test_a_full_runner_is_429_queue_full_with_its_rate_limit_event(
    client: AsyncClient,
    alice_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    leaf = await _tts_leaf(db, world.source, world.root, "plate", "el", "k1")
    await db.commit()
    _ttr_dispatch(monkeypatch, answer=False)

    full = await client.post(
        world.url("twin", "meshes"), json={"cad_node_ids": [str(leaf.id)]}, headers=alice_headers
    )

    assert full.status_code == 429, full.text
    assert full.json()["error"]["code"] == "twin_mesh_queue_full"
    assert await _ttr_events(db, "rate_limit.exceeded") == [{"budget": "twin_mesh_queue_full"}]


async def test_a_team_past_its_queued_cap_is_429_team_busy_and_nothing_is_queued(
    client: AsyncClient,
    alice_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    for index in range(64):
        await _tts_mesh(db, world.source, f"q{index}", ["k"], None, status="queued")
    leaf = await _tts_leaf(db, world.source, world.root, "plate", "el", "k1")
    await db.commit()
    dispatched = _ttr_dispatch(monkeypatch)

    busy = await client.post(
        world.url("twin", "meshes"), json={"cad_node_ids": [str(leaf.id)]}, headers=alice_headers
    )

    assert busy.status_code == 429, busy.text
    assert busy.json()["error"]["code"] == "twin_mesh_team_busy"
    assert await _ttr_events(db, "rate_limit.exceeded") == [{"budget": "twin_mesh_team_busy"}]
    assert await _ttr_events(db, "bench.twin_meshes_requested") == []
    assert dispatched == []
    assert len(list(await db.scalars(select(CadTwinMesh)))) == 64


# ------------------------------------------------------------------------------ the mesh read


async def test_the_live_mesh_read_serves_the_bytes_privately_for_the_node_it_draws(
    app: FastAPI, client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    leaf, row = await _ttr_ready(app, db, world)
    url = world.url("twin", "meshes", str(row.id))

    served = await client.get(url, params={"node": str(leaf.id)}, headers=alice_headers)

    assert served.status_code == 200, served.text
    assert served.content == _TTR_MESH
    assert served.headers["content-type"].startswith("application/json")
    assert served.headers["cache-control"] == _TTR_NO_STORE
    missing = await client.get(url, headers=alice_headers)
    assert missing.status_code == 422


async def test_the_live_mesh_read_is_404_for_any_node_it_does_not_draw(
    app: FastAPI, client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    leaf, row = await _ttr_ready(app, db, world)
    other_element = await _tts_leaf(db, world.source, world.root, "bolt", "el2", "k1")
    # Another document holding an element of the same id, with the same occurrence key.
    other_document = await _tts_leaf(db, world.source, world.root, "nut", "el", "k8")
    other_document.attrs = {**other_document.attrs, "document_id": "doc2"}
    other_document.external_ref = "doc2:el:k1"
    queued_leaf = await _tts_leaf(db, world.source, world.root, "pin", "el3", "k1")
    queued = await _tts_mesh(db, world.source, "el3", ["k1"], None, status="queued")
    await db.commit()

    async def status(mesh_id: uuid.UUID, node_id: uuid.UUID, **extra: str) -> int:
        url = world.url("twin", "meshes", str(mesh_id))
        params = {"node": str(node_id), **extra}
        answer = await client.get(url, params=params, headers=alice_headers)
        assert answer.status_code != 404 or answer.json()["error"]["code"] == "not_found"
        return answer.status_code

    assert await status(row.id, leaf.id) == 200
    assert await status(row.id, other_element.id) == 404
    assert await status(row.id, other_document.id) == 404
    assert await status(queued.id, queued_leaf.id) == 404
    assert await status(uuid.uuid4(), leaf.id) == 404
    assert await status(row.id, leaf.id, run=str(uuid.uuid4())) == 404
    # A re-sync moved the node to a newer revision: the older mesh is not the live one.
    leaf.attrs = {**leaf.attrs, "export_revision": "r2"}
    await db.commit()
    assert await status(row.id, leaf.id) == 404


# ------------------------------------------------------------------------- the CAD rows


async def test_cad_nodes_match_percent_and_underscore_literally_assemblies_first(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    for name in ("100% bolt", "a_b", "axb", "plain"):
        await _ttw_node(db, world.source, name, name.replace(" ", "-"), parent=world.root)
    await db.commit()

    async def names(q: str) -> list[tuple[str, str, str]]:
        read = await client.get(world.url("cad-nodes"), params={"q": q}, headers=alice_headers)
        assert read.status_code == 200, read.text
        return [(n["name"], n["kind"], n["source_name"]) for n in read.json()["data"]["nodes"]]

    assert await names("%") == [("100% bolt", "part", "CAD")]
    assert await names("_") == [("a_b", "part", "CAD")]
    assert [name for name, _, _ in await names("")] == [
        "Assembly",
        "100% bolt",
        "a_b",
        "axb",
        "plain",
    ]
    assert (await names("ASSEM"))[0][1] == "assembly"
    long = await client.get(world.url("cad-nodes"), params={"q": "x" * 121}, headers=alice_headers)
    assert long.status_code == 422


async def test_cad_nodes_stop_at_64_and_say_there_are_more(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    for index in range(65):
        await _ttw_node(db, world.source, f"n{index:02d}", f"N{index}", parent=world.root)
    await db.commit()

    read = await client.get(world.url("cad-nodes"), params={"q": "n"}, headers=alice_headers)

    data = read.json()["data"]
    assert [node["name"] for node in data["nodes"]] == [f"n{index:02d}" for index in range(64)]
    assert len(data["nodes"]) == 64 and data["more"] is True


# ----------------------------------------------------------------------- zero connector calls


async def test_no_route_makes_a_connector_call(
    app: FastAPI,
    client: AsyncClient,
    alice_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    leaf, row = await _ttr_ready(app, db, world)
    other = await _tts_leaf(db, world.source, world.root, "bolt", "el2", "k2")
    await db.commit()
    _ttr_dispatch(monkeypatch)

    with _ttr_no_calls(app, monkeypatch) as counts:
        answers = [
            await client.get(
                world.url("twin"), params={"root": str(world.root.id)}, headers=alice_headers
            ),
            await client.post(
                world.url("twin", "meshes"),
                json={"cad_node_ids": [str(leaf.id), str(other.id)]},
                headers=alice_headers,
            ),
            await client.get(
                world.url("twin", "meshes", str(row.id)),
                params={"node": str(leaf.id)},
                headers=alice_headers,
            ),
            await client.get(world.url("cad-nodes"), params={"q": "b"}, headers=alice_headers),
        ]

    assert [answer.status_code for answer in answers] == [200, 202, 200, 200]
    assert counts["transport"].call_count == 0
    assert counts["builds"] == [] and counts["syncs"] == []
