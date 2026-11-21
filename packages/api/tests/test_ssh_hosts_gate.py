"""SOLUSDEV-326 P6 phase review (lane B1): a robot computer is reachable only while a live robot
the caller sees holds it, and a teammate's connect of a shared computer changes nothing of the
owner's."""

from __future__ import annotations

import uuid

import pytest
import test_ssh_hosts as base
from solus_api.core.errors import APIError
from solus_api.hardware.ssh_hosts import add_folder, relocate_brain, target
from solus_api.models import GraphEntity, utcnow
from test_ssh_hosts import LOCAL, World, _connect, _mate_machine, _robot_of, _share

world, keys, _identity = base.world, base.keys, base._identity  # noqa: SLF001
pytestmark = pytest.mark.usefixtures("_identity")
Keys = dict[str, tuple[str, str, str]]


async def _orphan(w: World, brain_id: uuid.UUID) -> None:
    """The computer's robot is gone, its node still carries its facts."""
    robot = await w.db.get(GraphEntity, uuid.UUID(await _robot_of(w, brain_id)))
    assert robot is not None
    robot.deleted_at = utcnow()
    await w.db.commit()


async def test_a_computer_no_live_robot_holds_is_not_found_for_every_host_operation(
    world: World, keys: Keys
) -> None:
    brain_id = await _connect(world, keys)  # a robot kept out of the graph: still the owner's
    await target(world.db, world.project.id, world.owner.id, LOCAL, brain_id)
    await _orphan(world, brain_id)
    ids = (world.project.id, world.owner.id)
    calls = (
        target(world.db, *ids, LOCAL, brain_id),
        add_folder(world.db, *ids, LOCAL, brain_id, "/home/pi/ws"),
        relocate_brain(world.db, *ids, LOCAL, brain_id, "10.0.0.8", "pi2.local"),
    )
    for call in calls:
        with pytest.raises(APIError) as refused:
            await call
        assert (refused.value.status_code, refused.value.message) == (
            404,
            "Robot computer not found",
        )


async def test_a_robot_the_member_sees_but_a_teammate_does_not_still_holds_for_the_member(
    world: World, keys: Keys
) -> None:
    brain_id = await _connect(world, keys)
    spec, _ = await target(world.db, world.project.id, world.owner.id, LOCAL, brain_id)
    assert spec["brain_id"] == str(brain_id)
    mate = await _mate_machine(world)
    with pytest.raises(APIError) as other:
        await target(world.db, world.project.id, world.mate.id, mate, brain_id)
    assert other.value.status_code == 404


async def test_a_teammates_connect_of_a_shared_computer_under_a_new_robot_leaves_the_owners_facts(
    world: World, keys: Keys
) -> None:
    brain_id = await _connect(world, keys)
    await add_folder(world.db, world.project.id, world.owner.id, LOCAL, brain_id, "/home/pi/ws")
    await _share(world, brain_id, uuid.UUID(await _robot_of(world, brain_id)))
    mate = await _mate_machine(world)
    row = await world.db.get(GraphEntity, brain_id, populate_existing=True)
    assert row is not None
    before, project_id, owner_id = dict(row.attrs), world.project.id, world.owner.id

    with pytest.raises(APIError) as refused:
        await _connect(world, keys, user=world.mate, local=mate, target_spec={"name": "Mate Rover"})

    assert refused.value.status_code == 409
    await world.db.rollback()
    kept = await world.db.get(GraphEntity, brain_id, populate_existing=True)
    assert kept is not None and kept.attrs == before
    assert kept.attrs["approved_folders"] == ["/home/pi/ws"]
    assert kept.attrs["ssh"]["by"] == str(owner_id)
    spec, _ = await target(world.db, project_id, owner_id, LOCAL, brain_id)
    assert spec["user"] == "pi"
