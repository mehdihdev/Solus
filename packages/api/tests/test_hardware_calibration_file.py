"""SOLUSDEV-326 P7-T12: `hardware.calibration_file` composes the file a robot's tool reads from the
calibrations Solus saved, writes nothing, and pins the text for the turn's `machine.write_file`.
The graph and the config parser's codec are real; no device is touched."""
# ruff: noqa: F401, F811 — the rig's fixtures are imported into this namespace for pytest to find

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from hardware_host_rig import HcHosts, hc_fake, hc_identity, hc_room
from solus_api.agent import routed_writes
from solus_api.agent.firmware_recipe import routed_by_firmware
from solus_api.agent.tools import hardware_bus_gate as gate
from solus_api.agent.tools.hardware_calibration_file import (
    NO_CALIBRATION,
    NO_CODEC,
    build_calibration_file_tool,
)
from solus_api.agent.tools.tool import ToolException
from solus_api.agent.turn_context import bind_turn_id
from solus_api.graph import kinds
from solus_api.hardware.config import EntityHardwareConfig
from solus_api.hardware.store import put_entity_config
from solus_api.models import Domain, GraphEntity
from solus_api.services.physical_robots import PhysicalRobotService
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_ssh_hosts import World

from livebench import local as real_local

USER = {"by": "user", "source": None}
CALIBRATION = {"homing_offset": 12, "range_min": 100, "range_max": 3900, "drive_mode": 0}
PARAMS = {"lerobot_name": "so101_follower", "lerobot_kind": "robots"}


def _wire(parser: str = "lerobot", params: Any = PARAMS) -> dict[str, Any]:
    parts = [{"name": f"joint{i}", "address": str(i), "model": None} for i in (1, 2)]
    return {
        "config_id": "c1",
        "parser_id": parser,
        "label": "kit",
        "protocol_hint": "feetech-sts",
        "params": params,
        "parts": parts,
    }


class _Local:
    """The real codec behind the facade, with the repo config pinned."""

    def __init__(self, wire: dict[str, Any]) -> None:
        self.wire = wire

    def parse_repo_configs(self, sources: list[Any], *, member: str) -> list[dict[str, Any]]:
        return [self.wire]

    def compose_calibration_file(self, *args: Any) -> Any:
        return real_local.compose_calibration_file(*args)


async def _robot(world: World, saved: tuple[int, ...] = (1, 2)) -> GraphEntity:
    db, project = world.db, world.project.id
    robot = await PhysicalRobotService(db).create(project, "Arm", onboarded_by=world.owner.id)
    rows: list[dict[str, Any]] = []
    for i in (1, 2):
        part = GraphEntity(
            project_id=project,
            kind=kinds.PART,
            domain=Domain.PROJECT,
            origin="manual",
            name=f"joint{i}",
            attrs={},
            external_ref=f"p{i}-{uuid.uuid4()}",
        )
        db.add(part)
        await db.flush()
        rows.append({"protocol": "feetech-sts", "address": str(i), "part_entity_id": str(part.id)})
        if i in saved:
            doc = {
                "entity_id": str(part.id),
                "component": {
                    "calibration": {"mode": "raw", "values": CALIBRATION, "owner": "solus"}
                },
                "provenance": {"component.calibration": USER, "component.lifecycle": USER},
            }
            await put_entity_config(
                db,
                project,
                part,
                EntityHardwareConfig.model_validate(doc),
                expected_version=0,
                created_by=None,
            )
    doc = {
        "entity_id": str(robot.id),
        "identity": [],
        "bus_map": rows,
        "provenance": {"identity": {"by": "repo", "source": "c1"}, "bus_map": USER},
    }
    await put_entity_config(
        db,
        project,
        robot,
        EntityHardwareConfig.model_validate(doc),
        expected_version=0,
        created_by=None,
    )
    await db.commit()
    return robot


def _tool(world: World, local: _Local, monkeypatch: pytest.MonkeyPatch, user: Any = None) -> Any:
    monkeypatch.setattr(gate, "authorized_sources", lambda *a, **k: [{"source_ref": "s"}])
    sessions = async_sessionmaker(world.db.bind, expire_on_commit=False)
    return build_calibration_file_tool(
        sessions=sessions,
        project_id=world.project.id,
        user_id=(user or world.owner).id,
        local=local,
    )


async def test_the_saved_calibrations_compose_one_file(
    hc_room: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    robot = await _robot(hc_room)
    tool = _tool(hc_room, _Local(_wire()), monkeypatch)
    turn = uuid.uuid4()
    with bind_turn_id(turn):
        result = await tool.invoke({"robot_id": str(robot.id)})
        assert routed_by_firmware("machine.write_file")
        assert routed_writes.pinned_sha256(result["path"]) == result["sha256"]
    assert result["path"] == "calibration/robots/so101_follower/Arm.json"
    body = json.loads(result["content"])
    assert body["joint1"]["range_max"] == 3900 and body["joint2"]["id"] == 2
    assert "machine.write_file" in result["next"] and "<workspace>/calibration" in result["next"]


async def test_a_joint_without_a_saved_calibration_says_to_save_one(
    hc_room: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    robot = await _robot(hc_room, saved=(1,))
    tool = _tool(hc_room, _Local(_wire()), monkeypatch)
    with bind_turn_id(uuid.uuid4()), pytest.raises(ToolException) as refused:
        await tool.invoke({"robot_id": str(robot.id)})
    assert str(refused.value) == NO_CALIBRATION


@pytest.mark.parametrize("wire", [_wire(parser="nobody"), _wire(params={})])
async def test_a_config_without_a_codec_or_path_is_refused(
    hc_room: World, monkeypatch: pytest.MonkeyPatch, wire: dict[str, Any]
) -> None:
    robot = await _robot(hc_room)
    tool = _tool(hc_room, _Local(wire), monkeypatch)
    turn = uuid.uuid4()
    with bind_turn_id(turn), pytest.raises(ToolException) as refused:
        await tool.invoke({"robot_id": str(robot.id)})
        assert not routed_by_firmware("machine.write_file")
    assert str(refused.value) == NO_CODEC


@pytest.mark.parametrize(
    "args", [{}, {"robot_id": "nope"}, {"robot_id": 3}, {"robot_id": str(uuid.uuid4()), "x": 1}]
)
async def test_bad_arguments_are_refused(
    hc_room: World, monkeypatch: pytest.MonkeyPatch, args: dict[str, Any]
) -> None:
    tool = _tool(hc_room, _Local(_wire()), monkeypatch)
    with bind_turn_id(uuid.uuid4()), pytest.raises(ToolException):
        await tool.invoke(args)


async def test_an_unknown_robot_or_another_project_is_not_found(
    hc_room: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    robot = await _robot(hc_room)
    tool = _tool(hc_room, _Local(_wire()), monkeypatch)
    other = build_calibration_file_tool(
        sessions=async_sessionmaker(hc_room.db.bind, expire_on_commit=False),
        project_id=uuid.uuid4(),
        user_id=hc_room.owner.id,
        local=_Local(_wire()),
    )
    with bind_turn_id(uuid.uuid4()):
        with pytest.raises(ToolException):
            await tool.invoke({"robot_id": str(uuid.uuid4())})
        with pytest.raises(ToolException) as crossed:
            await other.invoke({"robot_id": str(robot.id)})
    assert "not found" in str(crossed.value).lower()


async def test_it_runs_only_inside_a_turn(hc_room: World, monkeypatch: pytest.MonkeyPatch) -> None:
    robot = await _robot(hc_room)
    tool = _tool(hc_room, _Local(_wire()), monkeypatch)
    with pytest.raises(ToolException):
        await tool.invoke({"robot_id": str(robot.id)})
