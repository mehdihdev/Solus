"""SOLUSDEV-326 P7-T12 — `hardware.calibration_file`: the calibration file a robot's tool reads,
composed from the calibrations Solus saved (read, no card).

It writes nothing. It returns `{path, content, sha256, next}`, pins the text for the turn and
routes the turn's `machine.write_file` onto its card (`routed_writes`, `note_routed`), so the
person approves a write of exactly the composed text. The file's format and path belong to the
robot's config parser (its calibration codec, reached through the local facade); this module
names no tool.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.agent import routed_writes
from solus_api.agent.firmware_recipe import note_routed
from solus_api.agent.tools.hardware_bus_gate import bound_repo_config
from solus_api.agent.tools.hardware_bus_names import CALIBRATION_FILE
from solus_api.agent.tools.hardware_card_words import _refusal_of
from solus_api.agent.tools.shapes import ToolDescriptor, ToolErrorCode
from solus_api.agent.tools.tool import InProcessTool
from solus_api.agent.turn_context import current_turn_id
from solus_api.graph.read_scope import resolve_scope
from solus_api.hardware.store import read_entity_config
from solus_api.models import GraphEntity

NO_CALIBRATION: Final = "Save a calibration first."
NO_CODEC: Final = "Solus knows no calibration file for this robot's config."
_VALUE_KEYS: Final = ("homing_offset", "range_min", "range_max", "drive_mode")
# ponytail: the reader's env var is named here until the codec can supply its own hint.
_NEXT: Final = (
    "Write it with machine.write_file at exactly this path with exactly this content, then tell "
    "the person to set HF_LEROBOT_CALIBRATION to <workspace>/{root} so the robot's code reads it."
)

DESCRIPTOR: Final = ToolDescriptor(
    name=CALIBRATION_FILE,
    description=(
        "Compose the calibration file a robot's code reads, from the calibrations Solus saved "
        "for its joints. It writes nothing: call machine.write_file with exactly the returned "
        "path and content, and the person approves it on its card."
    ),
    params={
        "type": "object",
        "properties": {"robot_id": {"type": "string"}},
        "required": ["robot_id"],
        "additionalProperties": False,
    },
    returns={"type": "object"},
)


class CalibrationFileArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    robot_id: str


class CalibrationFileTool:
    """The tool bound to ONE project, the requesting person and their local facade."""

    def __init__(
        self,
        *,
        sessions: async_sessionmaker[AsyncSession],
        project_id: uuid.UUID,
        user_id: uuid.UUID,
        local: Any,
    ) -> None:
        self._sessions, self._project_id, self._user_id, self._local = (
            sessions,
            project_id,
            user_id,
            local,
        )

    async def read(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            robot_id = uuid.UUID(CalibrationFileArgs.model_validate(args).robot_id)
        except (ValidationError, ValueError):
            raise _refusal_of("Invalid robot_id.", ToolErrorCode.INVALID_ARGS) from None
        turn = current_turn_id()
        if turn is None:
            raise _refusal_of(
                "hardware.calibration_file runs only inside a SOL turn.", ToolErrorCode.UNAVAILABLE
            )
        async with self._sessions() as session:
            found = await bound_repo_config(
                session, self._project_id, self._user_id, self._local, robot_id
            )
            robot = await session.get(GraphEntity, robot_id)
            motors, values = await self._saved(session, robot_id, found)
        try:
            composed = await asyncio.to_thread(
                self._local.compose_calibration_file,
                found["parser_id"],
                found.get("params") or {},
                motors,
                values,
                robot.name if robot else "robot",
            )
        except ValueError:
            composed = None
        if composed is None:
            raise _refusal_of(NO_CODEC, ToolErrorCode.TOOL_ERROR)
        routed_writes.pin_content(turn, composed["path"], composed["sha256"])
        note_routed(turn)
        root = composed["path"].split("/", 1)[0]
        return {**composed, "next": _NEXT.format(root=root)}

    async def _part_calibration(self, session: AsyncSession, part_id: uuid.UUID | None) -> Any:
        """The calibration saved on a part the caller may see, else None."""
        entity = await session.get(GraphEntity, part_id) if part_id else None
        scope = await resolve_scope(session, self._project_id, self._user_id)
        if entity is None or entity.project_id != self._project_id or scope.hides(entity.attrs):
            return None
        _, own = await read_entity_config(session, self._project_id, entity.id)
        return own.component.calibration if own and own.component else None

    async def _saved(
        self, session: AsyncSession, robot_id: uuid.UUID, found: dict[str, Any]
    ) -> tuple[list[dict[str, Any]], dict[int, dict[str, Any]]]:
        """The repo config's motors and, per servo id, the calibration Solus saved on its part."""
        _, config = await read_entity_config(session, self._project_id, robot_id)
        part_of = {row.address: row.part_entity_id for row in (config.bus_map if config else ())}
        motors: list[dict[str, Any]] = []
        values: dict[int, dict[str, Any]] = {}
        for part in found["parts"]:
            address = str(part["address"])
            saved = await self._part_calibration(session, part_of.get(address))
            if (
                saved is None
                or saved.owner != "solus"
                or "range_min" not in saved.values
                or "range_max" not in saved.values
                or not address.isascii()
                or not address.isdigit()
            ):
                raise _refusal_of(NO_CALIBRATION, ToolErrorCode.TOOL_ERROR)
            motors.append({"name": part["name"], "id": int(address)})
            values[int(address)] = {k: saved.values[k] for k in _VALUE_KEYS if k in saved.values}
        if not motors:
            raise _refusal_of(NO_CALIBRATION, ToolErrorCode.TOOL_ERROR)
        return motors, values


def build_calibration_file_tool(
    *,
    sessions: async_sessionmaker[AsyncSession],
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    local: Any,
) -> InProcessTool:
    """The tool, not registered: T13 registers it."""
    tool = CalibrationFileTool(
        sessions=sessions, project_id=project_id, user_id=user_id, local=local
    )
    return InProcessTool(DESCRIPTOR, tool.read)
