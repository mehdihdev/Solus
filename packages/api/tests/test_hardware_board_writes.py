"""SOLUSDEV-326 P9-T5 — `board_writes.add_board`: the board part, its one unbound brain, the planned
parts hung off it and their limits, in one transaction over the motor_driver fixture."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.read_scope import bind_scope, resolve_scope
from solus_api.hardware.board_writes import ALREADY, BoardAdded, add_board
from solus_api.hardware.detect import ProposalOut
from solus_api.hardware.store import read_entity_config
from solus_api.models import GraphEdge, GraphEntity
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_hardware_boards import Seeded, seed_board
from test_hardware_detect import DEVICE_REF, _wire_proposal
from test_in_graph import _Team, _team

ROLES = {"motor", "encoder", "current_sense", "temperature", "can_bus"}


async def run(
    db: AsyncSession,
    team: _Team,
    user: uuid.UUID,
    component: uuid.UUID,
    *,
    device: ProposalOut | None = None,
    key: uuid.UUID | None = None,
) -> BoardAdded:
    scope = await resolve_scope(db, team.project_id, user)
    with bind_scope(scope):
        added = await add_board(
            db,
            project_id=team.project_id,
            user_id=user,
            visible=(scope.entity_predicate(), GraphEntity.deleted_at.is_(None)),
            component_id=component,
            device=device,
            key=key or uuid.uuid4(),
        )
        await db.commit()
    return added


async def seeded_team(
    client: AsyncClient,
    alice: dict[str, str],
    bob: dict[str, str],
    db: AsyncSession,
    **kw: Any,
) -> tuple[_Team, Seeded]:
    team = await _team(client, alice, bob)
    return team, await seed_board(db, team, **kw)


async def parts(db: AsyncSession) -> list[GraphEntity]:
    rows = await db.scalars(
        select(GraphEntity).where(GraphEntity.kind == kinds.PART).order_by(GraphEntity.name)
    )
    return list(rows)


def attached() -> ProposalOut:
    return ProposalOut.model_validate(_wire_proposal())


async def test_the_board_is_one_part_with_one_unbound_brain_and_planned_parts_hang_off_it(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db)

    added = await run(db, team, team.alice_id, seeded.mcu)

    board = await db.get(GraphEntity, uuid.UUID(added.value["part_id"]))
    assert board is not None and board.name == "motor_driver" and board.kind == kinds.PART
    assert board.attrs["design"]["source_id"] == str(seeded.source.id)
    assert board.attrs["design"]["component_id"] == str(seeded.mcu)
    assert board.attrs["design"]["refdes"] == "U1"
    assert board.attrs["in_graph"] is False and board.attrs["onboarded_by"] == str(team.alice_id)
    _, config = await read_entity_config(db, team.project_id, board.id)
    assert config is not None and config.component is not None
    assert [(b.kind, b.binding) for b in config.identity] == [("mcu", None)]
    assert config.component.lifecycle == "planned"
    assert config.provenance_of("component").by == "sol"
    assert config.provenance_of("component").source == "kicad:U1"
    planned = [p for p in await parts(db) if p.id != board.id]
    assert {p.attrs["role"] for p in planned} == ROLES
    assert all(p.attrs["expected_from"].startswith("kicad:") for p in planned)
    assert all(p.attrs["onboarded_by"] == str(team.alice_id) for p in planned)
    edges = list(await db.scalars(select(GraphEdge).where(GraphEdge.src_id == board.id)))
    assert {e.dst_id for e in edges} == {p.id for p in planned}
    assert {(e.relation_type, e.origin, e.deleted_at) for e in edges} == {
        ("contains", "manual", None)
    }
    assert (added.entities_created, added.relations_created) == (6, 5)
    assert added.events == (
        ("hardware.board_added", {"expected_count": 5, "limit_count": 3, "bound": False}),
    )


async def test_current_a_is_the_planned_motors_limit_and_the_rest_are_design_notes(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db)

    added = await run(db, team, team.alice_id, seeded.mcu)

    (motor,) = [p for p in await parts(db) if p.attrs.get("role") == "motor"]
    _, config = await read_entity_config(db, team.project_id, motor.id)
    assert config is not None and config.component is not None
    assert config.component.limits is not None
    assert config.component.limits.values == {"current_a": 60.0}
    record = config.provenance_of("component.limits.values.current_a")
    assert (record.by, record.source) == ("sol", "kicad:Q1")
    assert config.component.lifecycle == "planned"
    board = await db.get(GraphEntity, uuid.UUID(added.value["part_id"]))
    assert board is not None
    notes = {n["quantity"]: (n["value"], n["source"]) for n in board.attrs["design"]["notes"]}
    assert notes == {"current_scale": (0.2, "kicad:R12"), "sense_gain": (20.0, "kicad:U2")}


async def test_no_planned_part_is_ever_the_same_physical_thing_as_a_component(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db)

    await run(db, team, team.alice_id, seeded.mcu)

    same = await db.scalars(select(GraphEdge).where(GraphEdge.relation_type == "same_as"))
    assert list(same) == []


async def test_a_device_is_bound_to_the_brain_with_detected_provenance(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db)

    added = await run(db, team, team.alice_id, seeded.mcu, device=attached())

    assert added.value["bound"] is True and added.value["device_ref"] == DEVICE_REF
    _, config = await read_entity_config(db, team.project_id, uuid.UUID(added.value["part_id"]))
    assert config is not None
    assert [b.device_ref for b in config.identity] == [DEVICE_REF]
    assert config.identity[0].kind == "mcu"
    assert config.provenance_of("identity.0.binding").by == "detected"
    assert added.events[0][1]["bound"] is True


async def test_a_replayed_key_writes_nothing_more_and_answers_the_same(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db)
    key = uuid.uuid4()
    first = await run(db, team, team.alice_id, seeded.mcu, key=key)
    before = len(await parts(db))

    again = await run(db, team, team.alice_id, seeded.mcu, key=key)

    assert again.replayed is True and again.value == first.value
    assert (again.entities_created, again.events) == (0, ())
    assert len(await parts(db)) == before


async def test_a_second_board_for_the_same_design_is_refused_in_the_routes_words(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db)
    await run(db, team, team.alice_id, seeded.mcu)
    before = len(await parts(db))

    with pytest.raises(APIError) as refused:
        await run(db, team, team.alice_id, seeded.mcu)

    assert refused.value.message == ALREADY.format("motor_driver")
    assert refused.value.message == "motor_driver is already a board in this workspace."
    assert len(await parts(db)) == before


async def test_an_existing_unbound_board_is_reused_and_only_bound(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db)
    first = await run(db, team, team.alice_id, seeded.mcu)
    before = len(await parts(db))

    bound = await run(db, team, team.alice_id, seeded.mcu, device=attached())

    assert bound.value["part_id"] == first.value["part_id"] and bound.value["bound"] is True
    assert len(await parts(db)) == before
    assert (bound.entities_created, bound.relations_created) == (0, 0)
    _, config = await read_entity_config(db, team.project_id, uuid.UUID(first.value["part_id"]))
    assert config is not None and [b.device_ref for b in config.identity] == [DEVICE_REF]
    with pytest.raises(APIError) as twice:  # a bound board is a board already
        await run(db, team, team.alice_id, seeded.mcu, device=attached())
    assert twice.value.message == ALREADY.format("motor_driver")


async def test_another_teams_component_is_not_found_and_a_non_chip_is_refused(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db)
    other, _ = await seeded_team(client, alice_headers, bob_headers, db)

    with pytest.raises(APIError) as foreign:
        await run(db, other, other.alice_id, seeded.mcu)
    with pytest.raises(APIError) as not_chip:
        await run(db, team, team.alice_id, seeded.ids["U2"])

    assert (foreign.value.status_code, foreign.value.message) == (404, "No such component.")
    assert (
        not_chip.value.message == "U2 is not a programmable chip, so it cannot be a board's brain."
    )
    assert await parts(db) == []


async def test_a_teammate_cannot_add_a_board_for_a_design_kept_out_of_the_graph(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db, hidden=True)

    with pytest.raises(APIError) as refused:
        await run(db, team, uuid.UUID(team.bob["id"]), seeded.mcu)

    assert (refused.value.status_code, refused.value.message) == (404, "No such component.")
    assert await parts(db) == []


async def test_the_board_is_hidden_from_a_teammate_whose_own_is_their_own(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db)
    await run(db, team, team.alice_id, seeded.mcu)
    bob = uuid.UUID(team.bob["id"])
    scope = await resolve_scope(db, team.project_id, bob)

    seen = await db.scalars(
        select(GraphEntity.name).where(scope.entity_predicate(), GraphEntity.kind == kinds.PART)
    )

    assert list(seen) == []
    theirs = await run(db, team, bob, seeded.mcu)  # no refusal: Alice's board is not Bob's to see
    assert theirs.value["part_id"]


async def test_the_kicad_resync_leaves_the_board_and_its_edges_alone(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db)
    added = await run(db, team, team.alice_id, seeded.mcu)
    # A re-sync rewrites the schematic's rows; the board and its edges are Solus's own.
    mcu = await db.get(GraphEntity, seeded.mcu)
    assert mcu is not None
    mcu.attrs = {**mcu.attrs, "value": "changed"}
    await db.commit()

    part_id = uuid.UUID(added.value["part_id"])
    board = await db.get(GraphEntity, part_id)
    edges = list(await db.scalars(select(GraphEdge).where(GraphEdge.src_id == part_id)))
    assert board is not None and board.attrs["design"]["component_id"] == str(seeded.mcu)
    assert len(edges) == 5 and all(e.source_id is None and e.deleted_at is None for e in edges)
