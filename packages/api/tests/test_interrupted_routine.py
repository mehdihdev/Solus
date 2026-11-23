"""SOLUSDEV-326 follow-up C (5a): a routine that never ended because the API stopped leaves one
notice for the person who started it (hardware/interrupted.py), read and dismissed through
`/hardware/interrupted`. Per user and per project; a teammate and another team never see it.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import BOB, add_member, create_project, create_team, me
from httpx import AsyncClient
from routine_rig import FakeRoutineHandle
from solus_api.agent.tools.hardware_routine_running import expire_orphaned_routine_rows
from solus_api.hardware.interrupted import clear_interrupted
from solus_api.hardware.routines import ROUTINES
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from test_hardware_routine_running import PLAN, Callbacks
from test_sol import _create_conversation

ROBOT = uuid.uuid4()


@pytest.fixture(autouse=True)
def _no_routines_left() -> Iterator[None]:
    ROUTINES._ops.clear()  # noqa: SLF001
    yield
    ROUTINES._ops.clear()  # noqa: SLF001


@pytest.fixture
async def world(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    engine: AsyncEngine,
) -> AsyncIterator[Any]:
    await me(client, bob_headers)
    team = await create_team(client, alice_headers)
    project = await create_project(client, alice_headers, team["id"])
    await add_member(client, alice_headers, bob_headers, BOB, team["id"], role="viewer")
    conversation = await _create_conversation(client, alice_headers, project["id"])
    yield SimpleNamespace(
        sessions=async_sessionmaker(engine, expire_on_commit=False),
        project=uuid.UUID(project["id"]),
        user=uuid.UUID((await me(client, alice_headers))["id"]),
        conversation=conversation["id"],
        url=f"/api/v1/projects/{project['id']}/hardware/interrupted",
    )


async def _running(w: Any) -> Any:
    return await ROUTINES.start(
        FakeRoutineHandle(),
        PLAN,
        project_id=w.project,
        user_id=w.user,
        conversation_id=w.conversation,
        robot_id=ROBOT,
        device_ref="usb:A",
        run_id="run-1",
        callbacks=Callbacks(w.sessions),
    )


async def _restart(w: Any) -> int:
    ROUTINES._ops.clear()  # noqa: SLF001 — the API restarted
    return await expire_orphaned_routine_rows(w.sessions)


async def test_a_restart_leaves_one_notice_for_the_person_who_started_it(
    client: AsyncClient, alice_headers: dict[str, str], world: Any
) -> None:
    await _running(world)
    assert await _restart(world) == 1

    got = await client.get(world.url, headers=alice_headers)

    assert got.status_code == 200
    [row] = got.json()["data"]
    assert set(row) == {"robot_id", "robot_name", "at"}
    assert (row["robot_id"], row["robot_name"]) == (str(ROBOT), "Arm")


async def test_a_routine_that_ended_leaves_no_notice(
    client: AsyncClient, alice_headers: dict[str, str], world: Any
) -> None:
    op = await _running(world)
    await ROUTINES.stop(op.id, "done")
    await _restart(world)

    assert (await client.get(world.url, headers=alice_headers)).json() == {"data": []}


async def test_a_second_sweep_adds_nothing(
    client: AsyncClient, alice_headers: dict[str, str], world: Any
) -> None:
    await _running(world)
    await _restart(world)
    assert await _restart(world) == 0

    assert len((await client.get(world.url, headers=alice_headers)).json()["data"]) == 1


async def test_a_teammate_sees_nothing_and_cannot_dismiss_it(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    world: Any,
) -> None:
    await _running(world)
    await _restart(world)

    assert (await client.get(world.url, headers=bob_headers)).json() == {"data": []}
    assert (await client.delete(f"{world.url}/{ROBOT}", headers=bob_headers)).status_code == 204
    assert len((await client.get(world.url, headers=alice_headers)).json()["data"]) == 1


async def test_needs_a_token_and_a_project_of_the_callers_team(
    client: AsyncClient, bob_headers: dict[str, str], world: Any
) -> None:
    assert (await client.get(world.url)).status_code == 401
    assert (await client.delete(f"{world.url}/{ROBOT}")).status_code == 401
    other = await create_team(client, bob_headers)
    mine = await create_project(client, bob_headers, other["id"])
    # Her notice is under her project: his own project says nothing of it.
    own = world.url.replace(str(world.project), mine["id"])
    assert (await client.get(own, headers=bob_headers)).json() == {"data": []}
    missing = world.url.replace(str(world.project), str(uuid.uuid4()))
    assert (await client.get(missing, headers=bob_headers)).status_code == 404


async def test_dismiss_clears_that_robot_only_and_is_repeatable(
    client: AsyncClient, alice_headers: dict[str, str], world: Any
) -> None:
    await _running(world)
    await _restart(world)

    other = await client.delete(f"{world.url}/{uuid.uuid4()}", headers=alice_headers)
    assert other.status_code == 204
    assert len((await client.get(world.url, headers=alice_headers)).json()["data"]) == 1
    for _ in range(2):
        gone = await client.delete(f"{world.url}/{ROBOT}", headers=alice_headers)
        assert gone.status_code == 204
    assert (await client.get(world.url, headers=alice_headers)).json() == {"data": []}


async def test_clear_interrupted_is_what_a_torque_off_calls(
    client: AsyncClient, alice_headers: dict[str, str], world: Any
) -> None:
    await _running(world)
    await _restart(world)

    async with world.sessions() as session:
        await clear_interrupted(session, world.project, world.user, ROBOT)
        await session.commit()

    assert (await client.get(world.url, headers=alice_headers)).json() == {"data": []}
