"""SOLUSDEV-326 P6 phase review (lane C): a robot computer stays connected only while a robot holds
it, and the generic config writer never adds a computer (the card's connect does).

Real `ssh-keygen` keys, the P6-T6 fixtures, and two real members over HTTP for the tenant cases.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
import test_ssh_hosts as base
from conftest import BOB, add_member, bearer, create_project, create_team, me
from httpx import AsyncClient
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.hardware.config import (
    BrainIdentity,
    EntityHardwareConfig,
    FieldProvenance,
    PortableTransportBinding,
    ProvenanceRecord,
    TransportKind,
)
from solus_api.hardware.in_graph import set_in_graph
from solus_api.hardware.ssh_host_facts import HostCode, SshFacts
from solus_api.hardware.ssh_host_release import release_unheld
from solus_api.hardware.ssh_host_survey import MANAGED_BY, ParsedSurvey, SurveyNode, SurveyTopic
from solus_api.hardware.ssh_host_survey import record_survey as survey
from solus_api.hardware.ssh_hosts import _PER_MEMBER as PER_MEMBER  # noqa: PLC2701
from solus_api.hardware.ssh_hosts import add_folder, connect_brain, device_ref, host_alias
from solus_api.hardware.store import put_entity_config, read_entity_config, robot_root
from solus_api.hardware.topology import BrainFacts, upsert_onboard_brain
from solus_api.models import DataEvent, GraphEdge, GraphEntity, Project, User
from solus_api.services.machines import MachineIn, upsert_machine
from solus_api.services.physical_robots import PhysicalRobotService
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_ssh_hosts import LOCAL, World, _connect, _robot_of

world, keys, _identity = base.world, base.keys, base._identity  # noqa: SLF001
pytestmark = pytest.mark.usefixtures("_identity")

REFUSAL = (
    "A robot computer is connected with SOL's Trust and pin card, not by editing the configuration."
)
Keys = dict[str, tuple[str, str, str]]


def _survey_of() -> ParsedSurvey:
    return ParsedSurvey(
        os="Ubuntu 22.04",
        ros_distro="humble",
        python="3.10.12",
        nodes=[SurveyNode(name="/drive", publishes=["/odom"], subscribes=["/cmd_vel"])],
        topics=[SurveyTopic(name="/odom", type="nav_msgs/msg/Odometry")],
    )


async def _filled(w: World, keys: Keys) -> uuid.UUID:
    """A connected computer with an approved folder, recorded code and a survey."""
    brain_id = await _connect(w, keys)
    await add_folder(w.db, w.project.id, w.owner.id, LOCAL, brain_id, "/home/pi/ws")
    code = HostCode(path="/home/pi/ws", kind="repo", remote="https://github.com/acme/arm.git")
    brain = await w.db.get(GraphEntity, brain_id)
    assert brain is not None
    brain.attrs = {**brain.attrs, "code": [code.model_dump(mode="json")]}
    await survey(w.db, w.project.id, w.owner, brain_id, _survey_of())
    await w.db.commit()
    return brain_id


async def _fresh(w: World, entity_id: uuid.UUID) -> GraphEntity:
    row = await w.db.get(GraphEntity, entity_id, populate_existing=True)
    assert row is not None
    return row


async def _survey_rows(w: World, brain_id: uuid.UUID) -> tuple[list[GraphEntity], list[GraphEdge]]:
    rows = await w.db.scalars(
        select(GraphEntity)
        .where(
            GraphEntity.project_id == w.project.id,
            GraphEntity.attrs["managed_by"].astext == MANAGED_BY,
            GraphEntity.attrs["brain_id"].astext == str(brain_id),
        )
        .execution_options(populate_existing=True)
    )
    edges = await w.db.scalars(
        select(GraphEdge)
        .where(
            GraphEdge.project_id == w.project.id,
            GraphEdge.attrs["managed_by"].astext == MANAGED_BY,
            GraphEdge.attrs["brain_id"].astext == str(brain_id),
        )
        .execution_options(populate_existing=True)
    )
    return list(rows), list(edges)


async def _released_events(w: World) -> list[dict[str, Any]]:
    rows = await w.db.scalars(
        select(DataEvent).where(DataEvent.event_type == "hardware.host_released")
    )
    return [dict(row.payload) for row in rows]


async def _consent(w: World) -> None:
    user = await w.db.get(User, w.owner.id)
    assert user is not None
    user.data_collection_consent = True
    await w.db.commit()


def _bare(brain: GraphEntity | None) -> None:
    assert brain is not None
    left = set(brain.attrs) & set(PER_MEMBER)
    assert not left, f"the orphaned computer still holds {left}"


# --- release when the robot is deleted or the computer leaves its config ---


async def test_deleting_the_robot_leaves_its_computer_with_no_login_key_folder_code_or_survey(
    world: World, keys: Keys
) -> None:
    await _consent(world)
    brain_id = await _filled(world, keys)
    robot_id = uuid.UUID(await _robot_of(world, brain_id))
    rows, edges = await _survey_rows(world, brain_id)
    assert rows and edges and all(r.deleted_at is None for r in rows)
    robot = await _fresh(world, robot_id)

    await PhysicalRobotService(world.db).delete(world.project.id, robot_id, robot.version)
    await world.db.commit()

    _bare(await _fresh(world, brain_id))
    rows, edges = await _survey_rows(world, brain_id)
    assert rows and all(r.deleted_at is not None for r in rows)
    assert edges and all(e.deleted_at is not None for e in edges)
    assert await _released_events(world) == [{"brain_id": str(brain_id), "reason": "robot_deleted"}]


async def test_the_release_event_is_the_deleting_members_not_the_one_who_connected(
    world: World, keys: Keys
) -> None:
    await _consent(world)  # the owner consented; the mate, who deletes, did not
    brain_id = await _filled(world, keys)
    robot_id = uuid.UUID(await _robot_of(world, brain_id))
    robot = await _fresh(world, robot_id)

    await PhysicalRobotService(world.db).delete(
        world.project.id, robot_id, robot.version, actor_id=world.mate.id
    )
    await world.db.commit()

    _bare(await _fresh(world, brain_id))
    assert await _released_events(world) == []  # the mate's consent decides, not the owner's
    assert (
        await release_unheld(world.db, world.project.id, [brain_id], reason="robot_deleted") == []
    )


async def test_taking_the_computer_off_the_config_releases_it_as_identity_removed(
    world: World, keys: Keys
) -> None:
    await _consent(world)
    brain_id = await _filled(world, keys)
    robot_id = uuid.UUID(await _robot_of(world, brain_id))
    await base._drop_brains(world, robot_id)  # noqa: SLF001

    _bare(await _fresh(world, brain_id))
    rows, edges = await _survey_rows(world, brain_id)
    assert rows and all(r.deleted_at is not None for r in rows)
    assert edges and all(e.deleted_at is not None for e in edges)
    assert await _released_events(world) == [
        {"brain_id": str(brain_id), "reason": "identity_removed"}
    ]


async def test_a_computer_a_live_robot_still_holds_is_left_untouched(
    world: World, keys: Keys
) -> None:
    brain_id = await _filled(world, keys)
    before = dict((await _fresh(world, brain_id)).attrs)
    released = await release_unheld(
        world.db, world.project.id, [brain_id], reason="identity_removed", actor_id=world.owner.id
    )
    await world.db.commit()
    assert released == []
    assert dict((await _fresh(world, brain_id)).attrs) == before
    rows, _ = await _survey_rows(world, brain_id)
    assert rows and all(r.deleted_at is None for r in rows)


async def test_releasing_in_one_project_never_touches_the_same_key_in_another(
    world: World, keys: Keys, db: AsyncSession
) -> None:
    mine = await _filled(world, keys)
    tag = uuid.uuid4().hex[:8]
    stranger = User(supabase_user_id=f"sub-s-{tag}", email=f"s-{tag}@example.com")
    db.add(stranger)
    await db.flush()
    other = await base._team_project(db, tag, stranger)  # noqa: SLF001
    await upsert_machine(
        db, other.id, stranger.id, base.HOST_ID, MachineIn(hostname="b", os="linux", arch="arm64")
    )
    await db.commit()
    key_type, blob, _ = keys["ed25519"]
    await connect_brain(
        db,
        other.id,
        stranger.id,
        local=LOCAL,
        target_spec={"name": "Theirs"},
        key_type=key_type,
        key=blob,
        ssh=base._facts()[0],  # noqa: SLF001
    )
    await db.commit()
    theirs = host_alias(other.id, blob)
    assert theirs != mine

    await base._drop_brains(world, uuid.UUID(await _robot_of(world, mine)))  # noqa: SLF001
    _bare(await _fresh(world, mine))
    other_brain = await db.get(GraphEntity, theirs, populate_existing=True)
    assert other_brain is not None and other_brain.attrs["ssh"]["user"] == "pi"


# --- the config writer gate ---


def _ssh_config(robot_id: uuid.UUID, fp: str) -> EntityHardwareConfig:
    return EntityHardwareConfig(
        entity_id=robot_id,
        identity=[
            BrainIdentity(
                kind="onboard",
                binding=PortableTransportBinding(kind=TransportKind.SSH, binding=fp),
            )
        ],
        provenance={"identity": ProvenanceRecord(by=FieldProvenance.USER)},
    )


def _fp_of(blob: str) -> str:
    return device_ref(blob).removeprefix("ssh:")


async def test_the_generic_writer_refuses_to_add_an_ssh_identity_and_writes_nothing(
    world: World, keys: Keys
) -> None:
    created = await PhysicalRobotService(world.db).create(
        world.project.id, "Plain", onboarded_by=world.owner.id
    )
    await world.db.commit()
    robot_id, project_id = created.id, world.project.id
    with pytest.raises(APIError) as refused:
        await put_entity_config(
            world.db,
            world.project.id,
            created,
            _ssh_config(created.id, _fp_of(keys["second"][1])),
            expected_version=0,
            created_by=world.owner.id,
        )
    assert (refused.value.status_code, refused.value.code) == (422, "validation_error")
    assert refused.value.message == REFUSAL
    await world.db.rollback()
    assert (await read_entity_config(world.db, project_id, robot_id))[1] is None
    assert await world.db.get(GraphEntity, host_alias(project_id, keys["second"][1])) is None


async def test_keeping_an_existing_ssh_identity_is_allowed(world: World, keys: Keys) -> None:
    brain_id = await _filled(world, keys)
    robot_id = uuid.UUID(await _robot_of(world, brain_id))
    robot = await robot_root(world.db, world.project.id, robot_id)
    entry, current = await read_entity_config(world.db, world.project.id, robot_id)
    assert entry is not None and current is not None
    await put_entity_config(  # the config panel sends the whole config back
        world.db,
        world.project.id,
        robot,
        current,
        expected_version=entry.config_version,
        created_by=world.owner.id,
    )
    await world.db.commit()
    assert (await _fresh(world, brain_id)).attrs["ssh"]["user"] == "pi"


async def test_the_card_path_adds_an_ssh_identity_through_its_permission(
    world: World, keys: Keys
) -> None:
    brain_id = await _connect(world, keys)
    assert (await _fresh(world, brain_id)).attrs["ssh"]["by"] == str(world.owner.id)


# --- the review's scenarios, end to end over HTTP ---


class Duo:
    """Alice (who owns this API's machine) and Bob, members of one project."""

    def __init__(self, project: uuid.UUID, alice: uuid.UUID) -> None:
        self.project, self.alice = project, alice

    def url(self, *parts: str) -> str:
        return "/".join((f"/api/v1/projects/{self.project}", *parts))


async def _duo(
    client: AsyncClient, db: AsyncSession, alice_h: dict[str, str], bob_h: dict[str, str]
) -> Duo:
    alice = await me(client, alice_h)
    await me(client, bob_h)
    team = await create_team(client, alice_h)
    project = await create_project(client, alice_h, team["id"])
    await add_member(client, alice_h, bob_h, BOB, team["id"])
    duo = Duo(uuid.UUID(project["id"]), uuid.UUID(alice["id"]))
    await upsert_machine(
        db, duo.project, duo.alice, base.HOST_ID, MachineIn(hostname="b", os="linux", arch="arm64")
    )
    await db.commit()
    return duo


async def _alices_computer(db: AsyncSession, duo: Duo, blob: str, key_type: str) -> uuid.UUID:
    brain_id = await connect_brain(
        db,
        duo.project,
        duo.alice,
        local=LOCAL,
        target_spec={"name": "Alice's rover"},
        key_type=key_type,
        key=blob,
        ssh=SshFacts(host="pi.local", address="10.0.0.5", user="alice-login", port=22),
    )
    await add_folder(db, duo.project, duo.alice, LOCAL, brain_id, "/home/alice-login/secret_ws")
    await db.commit()
    return brain_id


async def test_after_alice_deletes_her_robot_bob_cannot_adopt_her_computer_or_read_her_facts(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    keys: Keys,
) -> None:
    duo = await _duo(client, db, alice_headers, bob_headers)
    key_type, blob, _ = keys["ed25519"]
    brain_id = await _alices_computer(db, duo, blob, key_type)
    alice_robot = await db.scalar(
        select(GraphEntity).where(
            GraphEntity.project_id == duo.project, GraphEntity.kind == "physical_robot"
        )
    )
    assert alice_robot is not None
    made = await client.post(
        duo.url("entities"), headers=bob_headers, json={"type": "physical_robot", "name": "Bob"}
    )
    bobs_robot = made.json()["data"]["id"]
    body = {"config": _ssh_config(uuid.UUID(bobs_robot), _fp_of(blob)).model_dump(mode="json")}
    put = duo.url("hardware", "entities", bobs_robot, "config")

    # while Alice's robot holds it: the refusal alone, never the hidden-hardware 409
    held = await client.put(put, headers={**bob_headers, "If-Match": "0"}, json=body)
    assert held.status_code == 422 and REFUSAL in held.text

    gone = await client.delete(
        duo.url("entities", str(alice_robot.id)),
        headers={**alice_headers, "If-Match": str(alice_robot.version)},
    )
    assert gone.status_code == 200, gone.text
    adopted = await client.put(put, headers={**bob_headers, "If-Match": "0"}, json=body)
    assert adopted.status_code == 422 and REFUSAL in adopted.text

    for route in (f"entities/{brain_id}", f"entities/{bobs_robot}", "entities"):
        seen = await client.get(duo.url(route), headers=bob_headers)
        for secret in ("alice-login", "10.0.0.5", "secret_ws"):
            assert secret not in seen.text
    _bare(await db.get(GraphEntity, brain_id, populate_existing=True))


class _Hub:
    async def publish(self, *_: Any) -> None:
        return None


async def test_the_delete_route_files_the_release_under_the_member_who_deleted(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    keys: Keys,
) -> None:
    """Alice connected the computer and shared her robot; Bob, who consented to usage data,
    deletes it over HTTP. The release is Bob's act: the event is his, under his consent (Alice
    gave none, so an event filed under the connecting member would not exist at all)."""
    duo = await _duo(client, db, alice_headers, bob_headers)
    bob = uuid.UUID((await me(client, bob_headers))["id"])
    key_type, blob, _ = keys["ed25519"]
    brain_id = await _alices_computer(db, duo, blob, key_type)
    robot = await db.scalar(
        select(GraphEntity).where(
            GraphEntity.project_id == duo.project, GraphEntity.kind == "physical_robot"
        )
    )
    project, alice = await db.get(Project, duo.project), await db.get(User, duo.alice)
    assert robot is not None and project is not None and alice is not None
    await set_in_graph(db, project, alice, robot.id, True, hub=_Hub())  # type: ignore[arg-type]
    bob_row = await db.get(User, bob)
    assert bob_row is not None
    bob_row.data_collection_consent = True
    await db.commit()
    await db.refresh(robot)

    gone = await client.delete(
        duo.url("entities", str(robot.id)),
        headers={**bob_headers, "If-Match": str(robot.version)},
    )

    assert gone.status_code == 200, gone.text
    events = (
        await db.scalars(select(DataEvent).where(DataEvent.event_type == "hardware.host_released"))
    ).all()
    assert [(e.user_id, e.payload) for e in events] == [
        (bob, {"brain_id": str(brain_id), "reason": "robot_deleted"})
    ]


async def test_a_member_of_another_team_gets_nothing_of_the_computer(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    keys: Keys,
) -> None:
    duo = await _duo(client, db, alice_headers, bob_headers)
    key_type, blob, _ = keys["ed25519"]
    brain_id = await _alices_computer(db, duo, blob, key_type)
    stranger = bearer("00000000-0000-0000-0000-0000000000c1", "carol@example.com")
    await me(client, stranger)
    reply = await client.get(duo.url(f"entities/{brain_id}"), headers=stranger)
    assert reply.status_code in (403, 404) and "alice-login" not in reply.text


# --- defence in depth in the node writer ---


async def test_a_missed_release_never_hands_the_previous_members_facts_to_the_adopter(
    world: World, keys: Keys
) -> None:
    brain_id = await _filled(world, keys)
    robot_id = uuid.UUID(await _robot_of(world, brain_id))
    robot = await _fresh(world, robot_id)
    await PhysicalRobotService(world.db).delete(world.project.id, robot_id, robot.version)
    orphan = await _fresh(world, brain_id)
    # simulate a release that never ran: the owner's facts are still on the node
    orphan.attrs = {
        **orphan.attrs,
        "ssh": {
            "host": "pi.local",
            "address": "10.0.0.5",
            "user": "pi",
            "port": 22,
            "by": str(world.owner.id),
        },
        "approved_folders": ["/home/pi/ws"],
    }
    await world.db.commit()
    mine = await PhysicalRobotService(world.db).create(
        world.project.id, "Mate's", onboarded_by=world.mate.id
    )
    await world.db.commit()
    binding = PortableTransportBinding(kind=TransportKind.SSH, binding=_fp_of(keys["ed25519"][1]))
    with bind_scope(GraphReadScope(world.project.id, viewer_id=world.mate.id)):
        await upsert_onboard_brain(
            world.db,
            world.project.id,
            mine.id,
            binding,
            record=ProvenanceRecord(by=FieldProvenance.USER),
            facts=BrainFacts(),
            created_by=world.mate.id,
            allow_ssh_identity=True,
        )
    await world.db.commit()
    _bare(await _fresh(world, brain_id))


# --- deleting the robot's config entry is the same removal as a config write that drops it ---


async def _delete_config_entry(w: World, robot_id: uuid.UUID, actor: User) -> None:
    from unittest.mock import AsyncMock

    from solus_api.services.solus_config import delete_entry

    entry, _ = await read_entity_config(w.db, w.project.id, robot_id)
    assert entry is not None
    await delete_entry(w.db, AsyncMock(), entry, actor_id=actor.id)
    await w.db.commit()


async def test_deleting_the_config_entry_releases_the_computer_as_the_deleting_member(
    world: World, keys: Keys
) -> None:
    from solus_api.hardware.ssh_hosts import target

    user = await world.db.get(User, world.mate.id)
    assert user is not None
    user.data_collection_consent = True
    await world.db.commit()
    brain_id = await _filled(world, keys)
    robot_id = uuid.UUID(await _robot_of(world, brain_id))

    await _delete_config_entry(world, robot_id, world.mate)

    _bare(await _fresh(world, brain_id))
    rows, edges = await _survey_rows(world, brain_id)
    assert rows and all(r.deleted_at is not None for r in rows)
    assert edges and all(e.deleted_at is not None for e in edges)
    events = (
        await world.db.scalars(
            select(DataEvent).where(DataEvent.event_type == "hardware.host_released")
        )
    ).all()
    assert [(e.user_id, e.payload) for e in events] == [
        (world.mate.id, {"brain_id": str(brain_id), "reason": "identity_removed"})
    ]
    with pytest.raises(APIError) as refused:
        await target(world.db, world.project.id, world.owner.id, LOCAL, brain_id)
    assert refused.value.status_code == 404


async def test_a_later_robot_write_after_the_entry_delete_orphans_nothing_with_facts(
    world: World, keys: Keys
) -> None:
    brain_id = await _filled(world, keys)
    robot_id = uuid.UUID(await _robot_of(world, brain_id))
    await _delete_config_entry(world, robot_id, world.owner)

    robot = await robot_root(world.db, world.project.id, robot_id)
    await put_entity_config(
        world.db,
        world.project.id,
        robot,
        EntityHardwareConfig(entity_id=robot_id),
        expected_version=0,
        created_by=world.owner.id,
    )
    await world.db.commit()

    _bare(await _fresh(world, brain_id))


async def test_deleting_the_entry_over_http_releases_it_and_a_stranger_gains_nothing(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    keys: Keys,
) -> None:
    duo = await _duo(client, db, alice_headers, bob_headers)
    key_type, blob, _ = keys["ed25519"]
    brain_id = await _alices_computer(db, duo, blob, key_type)
    robot = await db.scalar(
        select(GraphEntity).where(
            GraphEntity.project_id == duo.project, GraphEntity.kind == "physical_robot"
        )
    )
    assert robot is not None
    entry, _ = await read_entity_config(db, duo.project, robot.id)
    assert entry is not None
    alice = await db.get(User, duo.alice)
    assert alice is not None
    alice.data_collection_consent = True
    await db.commit()
    stranger = bearer("00000000-0000-0000-0000-0000000000c2", "dave@example.com")
    await me(client, stranger)
    assert (
        await client.delete(duo.url("solus", "entries", str(entry.id)), headers=stranger)
    ).status_code in (403, 404)
    await db.refresh(entry)
    assert entry.deleted_at is None

    gone = await client.delete(duo.url("solus", "entries", str(entry.id)), headers=alice_headers)

    assert gone.status_code == 204, gone.text
    brain = await db.get(GraphEntity, brain_id, populate_existing=True)
    _bare(brain)
    events = (
        await db.scalars(select(DataEvent).where(DataEvent.event_type == "hardware.host_released"))
    ).all()
    assert [(e.user_id, e.payload) for e in events] == [
        (duo.alice, {"brain_id": str(brain_id), "reason": "identity_removed"})
    ]


async def test_reconnecting_an_unheld_computer_starts_from_a_clean_record_for_the_same_member(
    world: World, keys: Keys
) -> None:
    from solus_api.hardware.topology import MEMBERSHIP
    from solus_api.models import utcnow

    brain_id = await _filled(world, keys)
    edges = await world.db.scalars(
        select(GraphEdge).where(
            GraphEdge.project_id == world.project.id,
            GraphEdge.dst_id == brain_id,
            GraphEdge.relation_type == MEMBERSHIP,
            GraphEdge.deleted_at.is_(None),
        )
    )
    for edge in edges:  # only the membership edge goes: the facts stay on the node
        edge.deleted_at = utcnow()
    await world.db.commit()
    assert {"approved_folders", "code"} <= set((await _fresh(world, brain_id)).attrs)

    robot_id = await _robot_of(world, brain_id)
    again = await _connect(world, keys, target_spec={"robot_id": robot_id})

    assert again == brain_id
    brain = await _fresh(world, brain_id)
    assert "approved_folders" not in brain.attrs and "code" not in brain.attrs
    rows, edges_after = await _survey_rows(world, brain_id)
    assert rows and all(r.deleted_at is not None for r in rows)


# --- the entry delete in the cases the review named ---


async def _shared_robot_and_entry(db: AsyncSession, duo: Duo) -> tuple[GraphEntity, Any]:
    """Alice's robot, shared with the team, and its config entry."""
    robot = await db.scalar(
        select(GraphEntity).where(
            GraphEntity.project_id == duo.project, GraphEntity.kind == "physical_robot"
        )
    )
    project, alice = await db.get(Project, duo.project), await db.get(User, duo.alice)
    assert robot is not None and project is not None and alice is not None
    await set_in_graph(db, project, alice, robot.id, True, hub=_Hub())  # type: ignore[arg-type]
    await db.commit()
    entry, _ = await read_entity_config(db, duo.project, robot.id)
    assert entry is not None
    return robot, entry


async def test_the_entry_of_a_deleted_robot_can_still_be_deleted_and_releases_nothing_more(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    keys: Keys,
) -> None:
    duo = await _duo(client, db, alice_headers, bob_headers)
    key_type, blob, _ = keys["ed25519"]
    brain_id = await _alices_computer(db, duo, blob, key_type)
    robot, entry = await _shared_robot_and_entry(db, duo)
    await db.refresh(robot)
    gone = await client.delete(
        duo.url("entities", str(robot.id)),
        headers={**alice_headers, "If-Match": str(robot.version)},
    )
    assert gone.status_code == 200, gone.text

    reply = await client.delete(duo.url("solus", "entries", str(entry.id)), headers=alice_headers)

    assert reply.status_code == 204, reply.text
    _bare(await db.get(GraphEntity, brain_id, populate_existing=True))
    await db.refresh(entry)
    assert entry.deleted_at is not None


async def test_a_teammate_deleting_the_entry_files_the_release_as_the_teammate(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    keys: Keys,
) -> None:
    from solus_api.hardware.ssh_hosts import target

    duo = await _duo(client, db, alice_headers, bob_headers)
    bob = uuid.UUID((await me(client, bob_headers))["id"])
    key_type, blob, _ = keys["ed25519"]
    brain_id = await _alices_computer(db, duo, blob, key_type)
    _, entry = await _shared_robot_and_entry(db, duo)
    bob_row = await db.get(User, bob)
    assert bob_row is not None
    bob_row.data_collection_consent = True
    await db.commit()

    gone = await client.delete(duo.url("solus", "entries", str(entry.id)), headers=bob_headers)

    assert gone.status_code == 204, gone.text
    _bare(await db.get(GraphEntity, brain_id, populate_existing=True))
    events = (
        await db.scalars(select(DataEvent).where(DataEvent.event_type == "hardware.host_released"))
    ).all()
    assert [(e.user_id, e.payload) for e in events] == [
        (bob, {"brain_id": str(brain_id), "reason": "identity_removed"})
    ]
    with pytest.raises(APIError) as refused:
        await target(db, duo.project, duo.alice, LOCAL, brain_id)
    assert refused.value.status_code == 404
    for who in (alice_headers, bob_headers):
        for route in ("solus", f"entities/{brain_id}"):
            seen = await client.get(duo.url(route), headers=who)
            for secret in ("alice-login", "10.0.0.5", "secret_ws"):
                assert secret not in seen.text


async def test_a_member_of_another_team_cannot_delete_the_entry(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    keys: Keys,
) -> None:
    duo = await _duo(client, db, alice_headers, bob_headers)
    key_type, blob, _ = keys["ed25519"]
    brain_id = await _alices_computer(db, duo, blob, key_type)
    _, entry = await _shared_robot_and_entry(db, duo)
    carol = bearer("00000000-0000-0000-0000-0000000000c3", "carol3@example.com")
    await me(client, carol)
    await create_project(client, carol, (await create_team(client, carol))["id"])

    reply = await client.delete(duo.url("solus", "entries", str(entry.id)), headers=carol)

    assert reply.status_code in (403, 404)
    await db.refresh(entry)
    assert entry.deleted_at is None
    assert "approved_folders" in (await db.get(GraphEntity, brain_id, populate_existing=True)).attrs  # type: ignore[union-attr]


async def test_sols_entry_delete_releases_the_computer_as_the_member_and_find_hosts_drops_it(
    world: World, keys: Keys
) -> None:
    from unittest.mock import AsyncMock

    from solus_api.agent.tools.hardware_hosts import FindHosts
    from solus_api.agent.tools.solus_tools import _SolusWriter  # noqa: PLC2701
    from solus_api.graph.read_scope import resolve_scope
    from sqlalchemy.ext.asyncio import async_sessionmaker

    user = await world.db.get(User, world.mate.id)
    assert user is not None
    user.data_collection_consent = True
    await world.db.commit()
    brain_id = await _filled(world, keys)
    robot_id = uuid.UUID(await _robot_of(world, brain_id))
    await set_in_graph(world.db, world.project, world.owner, robot_id, True, hub=_Hub())  # type: ignore[arg-type]
    await world.db.commit()
    entry, _ = await read_entity_config(world.db, world.project.id, robot_id)
    assert entry is not None
    sessions = async_sessionmaker(world.db.bind, expire_on_commit=False)
    finder = FindHosts(sessions, world.project.id, world.owner.id, LOCAL)
    scope = await resolve_scope(world.db, world.project.id, world.mate.id)
    with bind_scope(await resolve_scope(world.db, world.project.id, world.owner.id)):
        assert [r["brain_id"] for r in await finder._pinned_rows(world.db)] == [str(brain_id)]  # noqa: SLF001
    writer = _SolusWriter(sessions, AsyncMock(), world.project.id, world.mate.id)

    with bind_scope(scope):
        assert await writer.delete({"entry_id": str(entry.id)}) == {"ok": True}

    _bare(await _fresh(world, brain_id))
    assert [(e["brain_id"], e["reason"]) for e in await _released_events(world)] == [
        (str(brain_id), "identity_removed")
    ]
    events = (
        await world.db.scalars(
            select(DataEvent).where(DataEvent.event_type == "hardware.host_released")
        )
    ).all()
    assert [e.user_id for e in events] == [world.mate.id]
    with bind_scope(await resolve_scope(world.db, world.project.id, world.owner.id)):
        assert await finder._pinned_rows(world.db) == []  # noqa: SLF001
