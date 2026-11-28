"""SOLUSDEV-330 P5-11 (P5 spec 6.A1, ruling 5): the fixture camera part.

A camera is a part whose config declares a `video` channel and the four measure channels, and
whose identity states one `usb_serial` binding, so the part's device key (`external_ref`) is
`usb:<binding>`: the key its measure packets resolve by. In the graph it is made through
`POST /hardware/entities`; out of the graph through the reviewed operation, its onboarder's alone.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fixtures.camera_part import CAMERA_CHANNELS, camera_part
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from test_in_graph import _team


async def _tcp_rows(client: AsyncClient, url: str, headers: dict[str, str]) -> dict[str, Any]:
    response = await client.get(f"{url}/bench/part-views", headers=headers)
    assert response.status_code == 200, response.text
    return {row["entity_id"]: row for row in response.json()["data"]["parts"]}


async def test_the_in_graph_camera_is_listed_with_its_device_key_and_five_channels(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> None:
    team = await _team(client, alice_headers, bob_headers)

    part_id, key = await camera_part(client, team.project_id, alice_headers)

    assert key == "usb:BENCH-FIXTURE-CAMERA-0001"
    for headers in (alice_headers, bob_headers):
        row = (await _tcp_rows(client, team.url(), headers))[str(part_id)]
        assert row["name"] == "bench_cam" and row["device_keys"] == [key]
        channels = {channel["name"]: channel for channel in row["channels"]}
        assert {name: channels[name]["unit"] for name, _, _ in CAMERA_CHANNELS} == {
            name: unit for name, unit, _ in CAMERA_CHANNELS
        }
        assert channels["frame"]["display"] == "video"


async def test_the_out_of_graph_camera_is_its_onboarders_alone(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _team(client, alice_headers, bob_headers)

    part_id, key = await camera_part(
        db, team.project_id, team.alice_id, in_graph=False, binding="BENCH-FIXTURE-CAMERA-0002"
    )

    hers = await _tcp_rows(client, team.url(), alice_headers)
    assert hers[str(part_id)]["device_keys"] == [key] == ["usb:BENCH-FIXTURE-CAMERA-0002"]
    assert hers[str(part_id)]["in_graph"] is False
    assert str(part_id) not in await _tcp_rows(client, team.url(), bob_headers)


async def test_two_cameras_with_two_bindings_have_two_device_keys(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> None:
    team = await _team(client, alice_headers, bob_headers)

    first = await camera_part(client, team.project_id, alice_headers, name="cam_a")
    second = await camera_part(
        client, team.project_id, alice_headers, name="cam_b", binding="BENCH-FIXTURE-CAMERA-0003"
    )

    assert first[0] != second[0] and isinstance(first[0], UUID)
    assert {first[1], second[1]} == {
        "usb:BENCH-FIXTURE-CAMERA-0001",
        "usb:BENCH-FIXTURE-CAMERA-0003",
    }
