"""SOLUSDEV-330 P8-10: run pins (spec 1.14; docs/api/bench-runs.md "The run's twin").

`PUT /bench/runs/{run_id}/twin` stores the twin the server builds for the recorder's running run
(replaced by a later PUT, at most `PIN_PUTS_PER_RUN`, at most `PIN_MAX_BYTES` counted in bytes);
`GET /bench/runs/{run_id}/twin` answers it after a re-sync moved and renamed the live rows; the
mesh read with `run=` serves the pinned (older) mesh that the live rule refuses.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Final

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import PartEvidence, RunManifest, RunSubject, RunSummary
from solus_api.livebench.twin import twin_types as tt
from solus_api.models import BenchRunTwinPin, GraphEntity
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from test_run_lost_heartbeat import stale_checkpoint
from test_twin_routes import (
    _TTR_MESH,
    _TTR_NO_STORE,
    _ttr_events,
    _ttr_no_calls,
    _ttr_ready,
    _ttr_world,
)
from test_twin_routes import _TtrWorld as _TtpWorld
from test_twin_service import _tts_leaf
from test_twin_walk import _ttw_hardware, _ttw_link, _ttw_tf

_TTP_START: Final = datetime(2026, 11, 23, 9, 0, tzinfo=UTC)
_TTP_WIDE: Final = "Zahnrad üß 歯車 ✓"  # 2 to 3 bytes a character in UTF-8


async def _ttp_run(
    app: FastAPI,
    db: AsyncSession,
    world: _TtpWorld,
    parts: Sequence[GraphEntity],
    *,
    status: str = "running",
    recorder: uuid.UUID | None = None,
) -> uuid.UUID:
    """A run of `parts` recorded by `recorder` (Alice), its manifest checkpointed, in `status`."""
    who = recorder or world.alice
    ids = [part.id for part in parts]
    subject = RunSubject(kind="parts", part_ids=ids)
    info = RunSummary(
        id=uuid.uuid4(),
        subject=subject,
        name="Pinned run",
        origin="live",
        status="running",
        started_at=_TTP_START,
    )
    evidence = [
        PartEvidence(entity_id=part.id, name=part.name, device_id=f"dev/{index}")
        for index, part in enumerate(parts)
    ]
    manifest = RunManifest(subject=subject, started_at=_TTP_START, parts=evidence)
    record = run_store.new_record(world.source.project_id, info, who)
    db.add(record)
    await db.flush()
    await run_store.save(db, app.state.artifact_store, record, info, manifest, who, final=False)
    if status != "running":
        await db.refresh(record)
        record.attrs = {**record.attrs, "summary": {**record.attrs["summary"], "status": status}}
    await db.commit()
    return info.id


def _ttp_url(world: _TtpWorld, run_id: uuid.UUID) -> str:
    return world.url("runs", str(run_id), "twin")


async def _ttp_put(
    client: AsyncClient,
    world: _TtpWorld,
    run_id: uuid.UUID,
    headers: dict[str, str],
    roots: Sequence[GraphEntity] = (),
    parts: Sequence[GraphEntity] = (),
) -> Response:
    body = {"roots": [str(r.id) for r in roots], "parts": [str(p.id) for p in parts]}
    return await client.put(_ttp_url(world, run_id), json=body, headers=headers)


async def _ttp_row(db: AsyncSession, run_id: uuid.UUID) -> BenchRunTwinPin | None:
    fresh = select(BenchRunTwinPin).execution_options(populate_existing=True)
    pin: BenchRunTwinPin | None = await db.scalar(fresh.where(BenchRunTwinPin.run_id == run_id))
    return pin


async def _ttp_mesh(
    client: AsyncClient,
    world: _TtpWorld,
    mesh_id: uuid.UUID,
    node: GraphEntity,
    headers: dict[str, str],
    run_id: uuid.UUID | None = None,
) -> Response:
    params = {"node": str(node.id), **({"run": str(run_id)} if run_id is not None else {})}
    return await client.get(
        world.url("twin", "meshes", str(mesh_id)), params=params, headers=headers
    )


async def _ttp_linked(db: AsyncSession, world: _TtpWorld, node: GraphEntity) -> GraphEntity:
    part = await _ttw_hardware(db, world.source, "elbow servo")
    await _ttw_link(db, part, node)
    await db.commit()
    return part


# --------------------------------------------------------------------------- the PUT


async def test_the_recorders_put_stores_the_pin_answers_it_pinned_and_a_second_replaces_it(
    app: FastAPI, client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    leaf, mesh = await _ttr_ready(app, db, world)
    part = await _ttp_linked(db, world, leaf)
    run_id = await _ttp_run(app, db, world, [part])

    first = await _ttp_put(client, world, run_id, alice_headers, [world.root], [part])

    assert first.status_code == 200, first.text
    data = first.json()["data"]
    assert data["pinned"] is True
    assert [body["cad_node_id"] for body in data["bodies"]] == [str(leaf.id)]
    assert data["bodies"][0]["mesh"]["mesh_id"] == str(mesh.id)
    assert data["bodies"][0]["linked_part_id"] == str(part.id)
    row = await _ttp_row(db, run_id)
    assert row is not None and row.pin == data and row.puts == 1
    assert (row.pinned_by, row.project_id) == (world.alice, uuid.UUID(world.project))

    second = await _ttp_put(client, world, run_id, alice_headers)

    assert second.status_code == 200, second.text
    assert second.json()["data"]["bodies"] == [] and second.json()["data"]["pinned"] is True
    row = await _ttp_row(db, run_id)
    assert row is not None and row.puts == 2 and row.pin["bodies"] == []
    assert await _ttr_events(db, "bench.twin_pinned") == [
        {"run_id": str(run_id), "bodies": 1, "puts": 1},
        {"run_id": str(run_id), "bodies": 0, "puts": 2},
    ]


async def test_the_seventeenth_put_is_429_twin_pin_limit_with_its_rate_limit_event(
    app: FastAPI, client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    leaf = await _tts_leaf(db, world.source, world.root, "plate", "el", "k1")
    part = await _ttp_linked(db, world, leaf)
    run_id = await _ttp_run(app, db, world, [part])

    for _ in range(tt.PIN_PUTS_PER_RUN):
        done = await _ttp_put(client, world, run_id, alice_headers, [world.root])
        assert done.status_code == 200, done.text
    refused = await _ttp_put(client, world, run_id, alice_headers)

    assert refused.status_code == 429, refused.text
    assert refused.json()["error"]["code"] == "twin_pin_limit"
    assert await _ttr_events(db, "rate_limit.exceeded") == [{"budget": "twin_pin_limit"}]
    row = await _ttp_row(db, run_id)
    assert row is not None and row.puts == tt.PIN_PUTS_PER_RUN and len(row.pin["bodies"]) == 1
    assert len(await _ttr_events(db, "bench.twin_pinned")) == tt.PIN_PUTS_PER_RUN


async def test_a_stopped_or_lost_run_is_409_run_not_running_and_stores_nothing(
    app: FastAPI, client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    part = await _ttw_hardware(db, world.source, "servo")
    stopped = await _ttp_run(app, db, world, [part], status="completed")
    lost = await _ttp_run(app, db, world, [part])
    await stale_checkpoint(db, lost)  # its capture's process is gone: it reads interrupted

    for run_id in (stopped, lost):
        refused = await _ttp_put(client, world, run_id, alice_headers, [world.root])
        assert refused.status_code == 409, refused.text
        assert refused.json()["error"]["code"] == "run_not_running"
        assert await _ttp_row(db, run_id) is None
    assert await _ttr_events(db, "bench.twin_pinned") == []


async def test_the_pin_body_is_bounded_and_refuses_unknown_keys(
    app: FastAPI, client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    part = await _ttw_hardware(db, world.source, "servo")
    run_id = await _ttp_run(app, db, world, [part])
    url = _ttp_url(world, run_id)
    bodies: list[dict[str, Any]] = [
        {"roots": [str(uuid.uuid4()) for _ in range(tt.TWIN_MAX_ROOTS + 1)]},
        {"parts": [str(uuid.uuid4()) for _ in range(tt.TWIN_MAX_PARTS + 1)]},
        {"roots": ["not-a-uuid"]},
        {"roots": [], "layout": "grid"},
    ]

    for body in bodies:
        refused = await client.put(url, json=body, headers=alice_headers)
        assert refused.status_code == 422, (body, refused.text)
    unknown = await client.get(world.url("runs", str(uuid.uuid4()), "twin"), headers=alice_headers)
    assert unknown.status_code == 404 and unknown.json()["error"]["code"] == "not_found"
    unpinned = await client.get(url, headers=alice_headers)
    assert unpinned.status_code == 404 and unpinned.json()["error"]["code"] == "not_found"
    assert await _ttp_row(db, run_id) is None


async def test_a_pin_past_its_bound_in_bytes_is_413_pin_too_large(
    app: FastAPI,
    client: AsyncClient,
    alice_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    for index in range(4):
        await _tts_leaf(db, world.source, world.root, f"{_TTP_WIDE} {index}", "el", f"k{index}")
    part = await _ttw_hardware(db, world.source, "servo")
    run_id = await _ttp_run(app, db, world, [part])
    first = await _ttp_put(client, world, run_id, alice_headers, [world.root])
    assert first.status_code == 200, first.text
    text = tt.TwinOut.model_validate(first.json()["data"]).model_dump_json()
    size = len(text.encode())
    assert len(text) < size - 1  # a count of characters would let the refused pin through

    monkeypatch.setattr(tt, "PIN_MAX_BYTES", size - 1)
    refused = await _ttp_put(client, world, run_id, alice_headers, [world.root])
    monkeypatch.setattr(tt, "PIN_MAX_BYTES", size)
    fits = await _ttp_put(client, world, run_id, alice_headers, [world.root])

    assert refused.status_code == 413, refused.text
    assert refused.json()["error"]["code"] == "pin_too_large"
    assert fits.status_code == 200, fits.text
    row = await _ttp_row(db, run_id)
    assert row is not None and row.puts == 2  # the refused PUT replaced and counted nothing
    assert len(await _ttr_events(db, "bench.twin_pinned")) == 2


# --------------------------------------------------------------------- the pinned read


async def test_after_a_resync_the_run_draws_its_pinned_version_and_serves_the_old_mesh(
    app: FastAPI, client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    leaf, mesh = await _ttr_ready(app, db, world)
    part = await _ttp_linked(db, world, leaf)
    run_id = await _ttp_run(app, db, world, [part])
    other = await _ttp_run(app, db, world, [part])
    pinned = await _ttp_put(client, world, run_id, alice_headers, [world.root], [part])
    assert (await _ttp_put(client, world, other, alice_headers)).status_code == 200
    was = pinned.json()["data"]["bodies"][0]
    # the re-sync: the node moved, renamed, at the newer export revision
    leaf.name = "plate v2"
    leaf.attrs = {**leaf.attrs, "export_revision": "r2", "parent_transform": _ttw_tf(50, 0, 0)}
    await db.commit()

    read = await client.get(_ttp_url(world, run_id), headers=alice_headers)
    live = await client.get(
        world.url("twin"), params={"root": str(world.root.id)}, headers=alice_headers
    )

    assert read.status_code == 200, read.text
    body = read.json()["data"]["bodies"][0]
    assert read.json()["data"]["pinned"] is True
    assert (body["name"], body["matrix"], body["mesh"]) == ("plate", was["matrix"], was["mesh"])
    assert body["linked_part_id"] == str(part.id)
    now = live.json()["data"]["bodies"][0]
    assert now["name"] == "plate v2" and now["matrix"] != was["matrix"] and now["mesh"] is None
    served = await _ttp_mesh(client, world, mesh.id, leaf, alice_headers, run_id)
    assert served.status_code == 200, served.text
    assert served.content == _TTR_MESH
    assert served.headers["cache-control"] == _TTR_NO_STORE
    for run in (None, other, uuid.uuid4()):
        refused = await _ttp_mesh(client, world, mesh.id, leaf, alice_headers, run)
        assert refused.status_code == 404, (run, refused.text)
        assert refused.json()["error"]["code"] == "not_found"


async def test_a_body_whose_node_was_hard_deleted_reads_not_in_workspace_and_no_mesh(
    app: FastAPI, client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    leaf, mesh = await _ttr_ready(app, db, world)
    part = await _ttw_hardware(db, world.source, "servo")
    run_id = await _ttp_run(app, db, world, [part])
    pinned = await _ttp_put(client, world, run_id, alice_headers, [world.root])
    was = pinned.json()["data"]["bodies"][0]
    await db.execute(delete(GraphEntity).where(GraphEntity.id == leaf.id))
    await db.commit()

    read = await client.get(_ttp_url(world, run_id), headers=alice_headers)

    assert read.status_code == 200, read.text
    (body,) = read.json()["data"]["bodies"]
    assert body["cad_node_id"] == str(leaf.id)
    assert (body["name"], body["mesh"], body["reason"]) == ("", None, "not_in_workspace")
    assert body["matrix"] == was["matrix"]
    assert (body["bbox_min_m"], body["bbox_max_m"]) == (was["bbox_min_m"], was["bbox_max_m"])
    assert "plate" not in read.text
    refused = await _ttp_mesh(client, world, mesh.id, leaf, alice_headers, run_id)
    assert refused.status_code == 404, refused.text


async def test_no_pin_route_makes_a_connector_call(
    app: FastAPI,
    client: AsyncClient,
    alice_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    leaf, mesh = await _ttr_ready(app, db, world)
    part = await _ttp_linked(db, world, leaf)
    run_id = await _ttp_run(app, db, world, [part])

    with _ttr_no_calls(app, monkeypatch) as counts:
        answers = [
            await _ttp_put(client, world, run_id, alice_headers, [world.root], [part]),
            await client.get(_ttp_url(world, run_id), headers=alice_headers),
            await _ttp_mesh(client, world, mesh.id, leaf, alice_headers, run_id),
        ]

    assert [answer.status_code for answer in answers] == [200, 200, 200]
    assert counts["transport"].call_count == 0
    assert counts["builds"] == [] and counts["syncs"] == []
