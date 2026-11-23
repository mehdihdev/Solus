"""SOLUSDEV-326 P7-T17: cameras on this computer as parts with a video channel.

A camera is found in the system's device list (`local.list_cameras`), never opened: no /dev node,
no session, no frame. `hardware.list_devices` lists each as `uvc:<binding>`; inspecting the group
`uvc:this-computer` answers one inspection whose rows are every camera; `hardware.add_parts` on it
writes one part per kept row with the five channels Live Bench reads, lone or under a robot.
"""

from __future__ import annotations

import builtins
import os
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from conftest import create_project, create_team
from httpx import AsyncClient
from livebench.hardware.cameras import CameraDevice
from solus_api.agent.tools.hardware_cards import ADD_PARTS
from solus_api.agent.tools.hardware_onboarding import INSPECT_DEVICE, LIST_DEVICES, LIST_PARTS
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.hardware.camera_parts import CAMERA_CHANNELS, GROUP_REF
from solus_api.hardware.config import EntityHardwareConfig, TransportKind
from solus_api.hardware.local_runtime import _unopenable
from solus_api.models import GraphEntity, SolusEntry
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from test_hardware_cards import _approve, _cards, _offer, _park, _ran, _refused, _value
from test_in_graph import _onboard, _team

SERIAL_CAM = CameraDevice(
    "SN123", "OV9281 USB Camera", ("video0", "video1"), "1-2", "SN123", "serial"
)
PORT_CAM = CameraDevice("port-1-3", "Arducam", ("video2",), "1-3", None, "port")


class _Cameras:
    """This computer with cameras and nothing else: anything that would listen or open fails."""

    def __init__(self, *cameras: CameraDevice) -> None:
        self.cameras = list(cameras)
        self.calls: list[str] = []

    def detect_devices(self) -> list[dict[str, Any]]:
        return []

    def list_cameras(self) -> list[CameraDevice]:
        self.calls.append("list_cameras")
        return list(self.cameras)

    def listen_restarts(self, device_ref: str) -> bool:
        raise AssertionError("a camera is never listened to")

    def propose_device(self, device_ref: str, **_: Any) -> dict[str, Any] | None:
        raise AssertionError("a camera is never proposed by the runner")

    def open_robot(self, *_: Any, **__: Any) -> Any:
        raise AssertionError("a camera never starts a session")


@pytest.fixture(autouse=True)
def no_device_node(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Opening anything under /dev fails the test: no camera node is ever opened."""
    real_open, real_os_open = builtins.open, os.open

    def guard(path: Any) -> None:
        if str(path).startswith("/dev/"):
            raise AssertionError(f"a device node was opened: {path}")

    def guarded_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        guard(file)
        return real_open(file, *args, **kwargs)

    def guarded_os_open(path: Any, *args: Any, **kwargs: Any) -> Any:
        guard(path)
        return real_os_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(os, "open", guarded_os_open)
    yield


async def _inspect(registry: Any) -> dict[str, Any]:
    return await _value(registry, INSPECT_DEVICE, {"device_ref": GROUP_REF})


async def _entry(db: AsyncSession, part_id: str) -> SolusEntry:
    entry = await db.scalar(
        select(SolusEntry)
        .where(SolusEntry.configured_entity_id == uuid.UUID(part_id))
        .execution_options(populate_existing=True)
    )
    assert entry is not None and entry.payload is not None
    return entry


async def test_two_cameras_are_listed_by_their_identity(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    engine: AsyncEngine,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    runner = _Cameras(SERIAL_CAM, PORT_CAM)
    listed = await _value(_cards(engine, team.project_id, team.alice_id, runner), LIST_DEVICES, {})

    cameras = {row["device_ref"]: row for row in listed["devices"]}
    assert set(cameras) == {"uvc:SN123", "uvc:port-1-3"}
    assert cameras["uvc:SN123"]["headline"] == "OV9281 USB Camera"
    assert cameras["uvc:SN123"]["identity_basis"] == "serial"
    # no serial: the port position is the identity, and it says so
    assert cameras["uvc:port-1-3"]["identity_basis"] == "port_position"
    assert {row["state"] for row in cameras.values()} == {"new"}


async def test_inspecting_this_computers_cameras_is_one_inspection_of_every_camera(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    engine: AsyncEngine,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    runner = _Cameras(SERIAL_CAM, PORT_CAM)
    summary = await _inspect(_cards(engine, team.project_id, team.alice_id, runner))

    assert summary["device_ref"] == GROUP_REF
    assert [(row["address"], row["model"]) for row in summary["rows"]] == [
        ("SN123", "OV9281 USB Camera"),
        ("port-1-3", "Arducam"),
    ]
    assert summary["identity_basis"] == "port_position"


async def test_one_card_names_both_cameras_and_add_writes_two_lone_parts(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    engine: AsyncEngine,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    runner = _Cameras(SERIAL_CAM, PORT_CAM)
    alice = _cards(engine, team.project_id, team.alice_id, runner)
    inspection = await _inspect(alice)
    args = {"inspection_id": inspection["inspection_id"], "target": {"kind": "none"}}

    parked = await _park(engine, alice, team.team, team.project_id, team.alice_id, ADD_PARTS, args)

    card = _offer(parked)
    assert card["title"] == "Found 2 cameras on this computer"
    assert card["body"].startswith("Name them so recordings and the bench use the same names.")
    assert card["field"] == {"label": "Names", "value": "OV9281 USB Camera, Arducam"}
    assert (card["primary"], card["secondary"]) == ("Add", "Not now")
    assert "no serial number" in str(parked.preview).lower()  # the port-position note

    value = _ran(await _approve(engine, alice, parked, team.project_id, team.alice_id))

    assert len(value["part_ids"]) == 2
    for part_id, binding in zip(value["part_ids"], ["SN123", "port-1-3"], strict=True):
        part = await db.get(GraphEntity, uuid.UUID(part_id))
        assert part is not None and part.kind == "part"
        assert part.external_ref == f"uvc:{binding}"
        assert (part.attrs["in_graph"], part.attrs["onboarded_by"]) == (False, str(team.alice_id))
        config = EntityHardwareConfig.model_validate((await _entry(db, part_id)).payload)
        assert config.component is not None
        assert [(c.name, c.unit, c.display) for c in config.component.telemetry] == [
            (name, unit, display) for name, unit, display in CAMERA_CHANNELS
        ]
        assert [c.name for c in config.component.telemetry] == [
            "frame",
            "frame_rate",
            "brightness",
            "frame_signature",
            "scene_change",
        ]
        assert config.component.telemetry[0].display == "video"
        [brain] = config.identity
        assert brain.binding is not None and brain.binding.kind is TransportKind.USB_VIDEO
        assert brain.device_ref == f"uvc:{binding}" and brain.protocol is None
    assert runner.calls.count("list_cameras") >= 1  # enumerated; nothing else of the runner ran


async def test_a_camera_can_join_an_existing_robot_with_its_own_brain_identity(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    engine: AsyncEngine,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    robot = (await _onboard(db, team)).robot
    runner = _Cameras(SERIAL_CAM, PORT_CAM)
    alice = _cards(engine, team.project_id, team.alice_id, runner)
    inspection = await _inspect(alice)
    args = {
        "inspection_id": inspection["inspection_id"],
        "target": {"kind": "existing", "robot_id": str(robot.id)},
        "rows": [{"row_id": "uvc:SN123", "name": "Wrist cam"}],
    }

    parked = await _park(engine, alice, team.team, team.project_id, team.alice_id, ADD_PARTS, args)
    assert _offer(parked)["title"] == "Found 1 camera on this computer"
    value = _ran(await _approve(engine, alice, parked, team.project_id, team.alice_id))

    [part_id] = value["part_ids"]
    listed = await _value(alice, LIST_PARTS, {"robot_id": str(robot.id)})
    mine = next(part for part in listed["parts"] if part["id"] == part_id)
    assert (mine["name"], mine["robot_id"], mine["device_ref"]) == (
        "Wrist cam",
        str(robot.id),
        "uvc:SN123",
    )


async def test_a_camera_already_added_is_not_added_twice(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    engine: AsyncEngine,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    alice = _cards(engine, team.project_id, team.alice_id, _Cameras(SERIAL_CAM))
    args = {"inspection_id": (await _inspect(alice))["inspection_id"], "target": {"kind": "none"}}
    first = await _park(engine, alice, team.team, team.project_id, team.alice_id, ADD_PARTS, args)
    _ran(await _approve(engine, alice, first, team.project_id, team.alice_id))

    again = await _park(engine, alice, team.team, team.project_id, team.alice_id, ADD_PARTS, args)

    assert "already" in _refused(again, ToolErrorCode.UNAVAILABLE).lower()


async def test_a_new_robot_target_and_unknown_rows_are_refused(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    engine: AsyncEngine,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    alice = _cards(engine, team.project_id, team.alice_id, _Cameras(SERIAL_CAM))
    found = (await _inspect(alice))["inspection_id"]
    for call in (
        {"inspection_id": found, "target": {"kind": "new", "name": "Rover"}},
        {"inspection_id": found, "target": {"kind": "none"}, "rows": [{"row_id": "uvc:nope"}]},
    ):
        parked = await _park(
            engine, alice, team.team, team.project_id, team.alice_id, ADD_PARTS, call
        )
        _refused(parked, ToolErrorCode.INVALID_ARGS)


async def test_no_cameras_is_an_empty_inspection_not_an_error(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    engine: AsyncEngine,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    summary = await _inspect(_cards(engine, team.project_id, team.alice_id, _Cameras()))
    assert summary["rows"] == []


async def test_a_camera_called_this_computer_never_collides_with_the_group(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    engine: AsyncEngine,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    sneaky = CameraDevice("this-computer", "Sneaky", ("video0",), "1-4", "this-computer", "serial")
    runner = _Cameras(sneaky, SERIAL_CAM)
    listed = await _value(_cards(engine, team.project_id, team.alice_id, runner), LIST_DEVICES, {})
    assert [row["device_ref"] for row in listed["devices"]] == ["uvc:SN123"]


def test_the_session_opener_never_opens_a_video_identity() -> None:
    from solus_api.hardware.config import HardwareConfig

    brain = HardwareConfig.model_validate(
        {
            "robot_entity_id": str(uuid.uuid4()),
            "identity": {"kind": "usb_video", "binding": "SN123"},
            "provenance": {"identity": {"by": "detected"}},
        }
    )
    reason = _unopenable(brain, None)
    assert reason is not None and "camera" in reason.lower()


async def test_cameras_are_never_visible_to_a_teammate_or_another_team(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    engine: AsyncEngine,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    runner = _Cameras(SERIAL_CAM)
    alice = _cards(engine, team.project_id, team.alice_id, runner)
    inspection = (await _inspect(alice))["inspection_id"]
    args = {"inspection_id": inspection, "target": {"kind": "none"}}
    parked = await _park(engine, alice, team.team, team.project_id, team.alice_id, ADD_PARTS, args)
    _ran(await _approve(engine, alice, parked, team.project_id, team.alice_id))

    # a teammate sees neither the un-added part nor Alice's inspection
    bob = _cards(engine, team.project_id, uuid.UUID(team.bob["id"]), runner)
    assert (await _value(bob, LIST_PARTS, {}))["parts"] == []
    refused = await _park(
        engine, bob, team.team, team.project_id, uuid.UUID(team.bob["id"]), ADD_PARTS, args
    )
    _refused(refused, ToolErrorCode.NOT_FOUND)

    # another team's project: the same inspection id is nothing there
    other_team = await create_team(client, bob_headers, "Other")
    other = await create_project(client, bob_headers, other_team["id"])
    other_id, bob_id = uuid.UUID(other["id"]), uuid.UUID(team.bob["id"])
    theirs = _cards(engine, other_id, bob_id, runner)
    refused = await _park(engine, theirs, other_team["id"], other_id, bob_id, ADD_PARTS, args)
    _refused(refused, ToolErrorCode.NOT_FOUND)
    assert (await _value(theirs, LIST_PARTS, {}))["parts"] == []


async def test_a_camera_a_teammate_added_out_of_the_graph_is_refused_unnamed(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    engine: AsyncEngine,
) -> None:
    """Security review: a hidden holder still blocks a second part; it is never named."""
    team = await _team(client, alice_headers, bob_headers)
    runner = _Cameras(SERIAL_CAM)
    alice = _cards(engine, team.project_id, team.alice_id, runner)
    args = {"inspection_id": (await _inspect(alice))["inspection_id"], "target": {"kind": "none"}}
    parked = await _park(engine, alice, team.team, team.project_id, team.alice_id, ADD_PARTS, args)
    _ran(await _approve(engine, alice, parked, team.project_id, team.alice_id))

    bob_id = uuid.UUID(team.bob["id"])
    bob = _cards(engine, team.project_id, bob_id, runner)
    mine = {"inspection_id": (await _inspect(bob))["inspection_id"], "target": {"kind": "none"}}
    again = await _park(engine, bob, team.team, team.project_id, bob_id, ADD_PARTS, mine)

    words = _refused(again, ToolErrorCode.UNAVAILABLE)
    assert "teammate's hardware" in words and "Nothing was added" in words
