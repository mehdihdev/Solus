"""SOLUSDEV-330 P8-10b: a pinned twin's groups follow its bodies' sight rule (decision 17;
docs/api/bench-runs.md "What a viewer reads of a pin").

A group whose sub-assembly node was hard-deleted since the pin is answered with no name (its
bodies keep `group_id`); a group whose node the reader may not read is not answered and its
bodies name no group; a readable group keeps its pinned name.
"""

from __future__ import annotations

from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.models import GraphEntity
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession
from test_twin_pins import _ttp_run, _ttp_url
from test_twin_pins_access import _ttpa_hidden, _ttpa_pinned
from test_twin_routes import _ttr_world, _TtrWorld
from test_twin_routes_access import _ttra_teammate
from test_twin_service import _tts_leaf
from test_twin_walk import _ttw_hardware, _ttw_node


async def _tpg_grouped(
    db: AsyncSession, world: _TtrWorld
) -> tuple[GraphEntity, GraphEntity, GraphEntity]:
    """A plate under the root and a lid under the sub-assembly "Lid group"."""
    plate = await _tts_leaf(db, world.source, world.root, "plate", "el", "k1")
    group = await _ttw_node(db, world.source, "Lid group", "G", parent=world.root, assembly=True)
    lid = await _tts_leaf(db, world.source, group, "lid", "el2", "k2")
    return plate, group, lid


def _tpg_groups_of(data: dict[str, object]) -> dict[str, str | None]:
    bodies = data["bodies"]
    assert isinstance(bodies, list)
    return {body["name"]: body["group_id"] for body in bodies}


async def test_a_group_whose_node_was_hard_deleted_is_answered_with_no_name(
    app: FastAPI, client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    _, group, lid = await _tpg_grouped(db, world)
    part = await _ttw_hardware(db, world.source, "servo")
    run_id = await _ttpa_pinned(
        app, client, db, world, alice_headers, roots=[world.root], parts=[], manifest=[part]
    )
    await db.execute(delete(GraphEntity).where(GraphEntity.id == group.id))
    await db.commit()

    read = await client.get(_ttp_url(world, run_id), headers=alice_headers)

    assert read.status_code == 200, read.text
    data = read.json()["data"]
    assert data["groups"] == [{"id": str(group.id), "name": ""}]
    assert _tpg_groups_of(data)["lid"] == str(group.id)
    assert str(lid.id) in read.text and "Lid group" not in read.text


async def test_a_group_whose_node_the_teammate_may_not_read_is_not_answered(
    app: FastAPI,
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    await _ttra_teammate(client, alice_headers, bob_headers, world, "member")
    _, group, lid = await _tpg_grouped(db, world)
    group.attrs = {**group.attrs, **_ttpa_hidden(world)}
    part = await _ttw_hardware(db, world.source, "servo")
    run_id = await _ttpa_pinned(
        app, client, db, world, alice_headers, roots=[world.root], parts=[], manifest=[part]
    )

    hers = (await client.get(_ttp_url(world, run_id), headers=alice_headers)).json()["data"]
    his = await client.get(_ttp_url(world, run_id), headers=bob_headers)

    assert hers["groups"] == [{"id": str(group.id), "name": "Lid group"}]
    assert his.status_code == 200, his.text
    data = his.json()["data"]
    assert data["groups"] == []
    assert _tpg_groups_of(data) == {"plate": None, "lid": None}
    assert str(lid.id) in his.text
    for secret in (str(group.id), "Lid group"):
        assert secret not in his.text


async def test_a_readable_group_keeps_its_pinned_name(
    app: FastAPI,
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    world = await _ttr_world(client, alice_headers, db)
    await _ttra_teammate(client, alice_headers, bob_headers, world, "member")
    _, group, _ = await _tpg_grouped(db, world)
    part = await _ttw_hardware(db, world.source, "servo")
    await db.commit()
    run_id = await _ttp_run(app, db, world, [part])
    pinned = await client.put(
        _ttp_url(world, run_id), json={"roots": [str(world.root.id)]}, headers=alice_headers
    )
    assert pinned.status_code == 200, pinned.text

    for headers in (alice_headers, bob_headers):
        read = await client.get(_ttp_url(world, run_id), headers=headers)
        data = read.json()["data"]
        assert data["groups"] == [{"id": str(group.id), "name": "Lid group"}]
        assert _tpg_groups_of(data) == {"plate": None, "lid": str(group.id)}
