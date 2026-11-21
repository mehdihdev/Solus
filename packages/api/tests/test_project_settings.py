"""SOLUSDEV-326 P5 (user decision 2026-11-18): the ROS settings are per project
(docs/api/API.md §2.3). `PATCH /projects/{id}` carries `settings`: provided keys replace, an
explicit null clears, unknown keys and loose types are a 422, and another team sees none of it."""

from __future__ import annotations

from typing import Any

import pytest
from conftest import BOB, add_member, create_project, create_team, me
from httpx import AsyncClient
from solus_api.models import Activity
from solus_api.schemas import ProjectRead, ProjectSettings, ProjectUpdate
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

UNSET = {"ros_domain_id": None, "ros_middleware": None}


async def _project(client: AsyncClient, headers: dict[str, str]) -> str:
    team = await create_team(client, headers)
    return str((await create_project(client, headers, team["id"]))["id"])


async def _patch(client: AsyncClient, headers: dict[str, str], pid: str, settings: Any) -> Any:
    return await client.patch(
        f"/api/v1/projects/{pid}", json={"settings": settings}, headers=headers
    )


def test_the_schemas_carry_the_settings() -> None:
    assert set(ProjectSettings.model_fields) == {"ros_domain_id", "ros_middleware"}
    assert ProjectSettings().model_dump() == UNSET
    assert ProjectRead.model_fields["settings"].annotation is ProjectSettings
    assert ProjectUpdate().settings is None


async def test_a_new_project_reads_the_defaults_in_detail_and_list(
    client: AsyncClient, alice_headers: dict[str, str]
) -> None:
    team = await create_team(client, alice_headers)
    project = await create_project(client, alice_headers, team["id"])
    assert project["settings"] == UNSET
    detail = await client.get(f"/api/v1/projects/{project['id']}", headers=alice_headers)
    assert detail.json()["data"]["settings"] == UNSET
    listed = await client.get(f"/api/v1/teams/{team['id']}/projects", headers=alice_headers)
    assert listed.json()["data"][0]["settings"] == UNSET


async def test_patch_replaces_the_provided_keys_and_an_explicit_null_clears(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    pid = await _project(client, alice_headers)

    both = await _patch(
        client, alice_headers, pid, {"ros_domain_id": 231, "ros_middleware": "rmw_cyclonedds_cpp"}
    )
    assert both.status_code == 200
    assert both.json()["data"]["settings"] == {
        "ros_domain_id": 231,
        "ros_middleware": "rmw_cyclonedds_cpp",
    }

    one = await _patch(client, alice_headers, pid, {"ros_domain_id": 0})  # the other key stays
    assert one.json()["data"]["settings"] == {
        "ros_domain_id": 0,
        "ros_middleware": "rmw_cyclonedds_cpp",
    }

    cleared = await _patch(client, alice_headers, pid, {"ros_middleware": None})
    assert cleared.json()["data"]["settings"] == {"ros_domain_id": 0, "ros_middleware": None}

    untouched = await client.patch(
        f"/api/v1/projects/{pid}", json={"name": "Renamed"}, headers=alice_headers
    )
    assert untouched.json()["data"]["settings"] == {"ros_domain_id": 0, "ros_middleware": None}
    detail = await client.get(f"/api/v1/projects/{pid}", headers=alice_headers)
    assert detail.json()["data"]["settings"] == {"ros_domain_id": 0, "ros_middleware": None}

    # The route's activity names the keys that changed, never a value.
    payloads = [
        a.payload
        for a in await db.scalars(
            select(Activity).where(Activity.type == "project.updated").order_by(Activity.created_at)
        )
    ]
    assert payloads == [
        {"fields": ["settings"], "settings": ["ros_domain_id", "ros_middleware"]},
        {"fields": ["settings"], "settings": ["ros_domain_id"]},
        {"fields": ["settings"], "settings": ["ros_middleware"]},
        {"fields": ["name"]},
    ]


@pytest.mark.parametrize(
    "bad",
    [
        {"ros_domain_id": -1},
        {"ros_domain_id": 233},
        {"ros_domain_id": "7"},
        {"ros_domain_id": 7.0},
        {"ros_domain_id": True},
        {"ros_middleware": "rmw_evil_cpp"},
        {"ros_middleware": 3},
        {"ros_domain": 7},
        {"ros_domain_id": 7, "extra": 1},
        [],
    ],
    ids=[
        "below",
        "above",
        "string",
        "float",
        "bool",
        "unknown-middleware",
        "middleware-type",
        "unknown-key",
        "extra-key",
        "not-an-object",
    ],
)
async def test_an_invalid_setting_is_a_422_and_stores_nothing(
    client: AsyncClient, alice_headers: dict[str, str], bad: Any
) -> None:
    pid = await _project(client, alice_headers)
    resp = await _patch(client, alice_headers, pid, bad)
    assert resp.status_code == 422, resp.text
    detail = await client.get(f"/api/v1/projects/{pid}", headers=alice_headers)
    assert detail.json()["data"]["settings"] == UNSET


@pytest.mark.parametrize("domain", [0, 232])
@pytest.mark.parametrize(
    "middleware", ["rmw_fastrtps_cpp", "rmw_cyclonedds_cpp", "rmw_connextdds", "rmw_zenoh_cpp"]
)
async def test_the_whole_range_and_every_middleware_are_accepted(
    client: AsyncClient, alice_headers: dict[str, str], domain: int, middleware: str
) -> None:
    pid = await _project(client, alice_headers)
    resp = await _patch(
        client, alice_headers, pid, {"ros_domain_id": domain, "ros_middleware": middleware}
    )
    assert resp.status_code == 200
    assert resp.json()["data"]["settings"] == {
        "ros_domain_id": domain,
        "ros_middleware": middleware,
    }


async def test_another_team_can_neither_read_nor_patch_the_settings(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> None:
    pid = await _project(client, alice_headers)
    assert (await _patch(client, alice_headers, pid, {"ros_domain_id": 42})).status_code == 200
    await me(client, bob_headers)
    bob_team = await create_team(client, bob_headers, "Bob's")

    assert (await client.get(f"/api/v1/projects/{pid}", headers=bob_headers)).status_code == 404
    assert (await _patch(client, bob_headers, pid, {"ros_domain_id": 7})).status_code == 404
    listed = await client.get(f"/api/v1/teams/{bob_team['id']}/projects", headers=bob_headers)
    assert listed.json()["data"] == []

    detail = await client.get(f"/api/v1/projects/{pid}", headers=alice_headers)
    assert detail.json()["data"]["settings"] == {"ros_domain_id": 42, "ros_middleware": None}


async def test_a_viewer_cannot_patch_the_settings(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> None:
    team = await create_team(client, alice_headers)
    pid = (await create_project(client, alice_headers, team["id"]))["id"]
    await me(client, bob_headers)
    await add_member(client, alice_headers, bob_headers, BOB, team["id"], role="viewer")

    assert (await _patch(client, bob_headers, pid, {"ros_domain_id": 7})).status_code == 403
    detail = await client.get(f"/api/v1/projects/{pid}", headers=bob_headers)
    assert detail.json()["data"]["settings"] == UNSET
