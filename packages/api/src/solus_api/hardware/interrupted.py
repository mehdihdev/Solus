"""SOLUSDEV-326 follow-up C (5a): the notice that Solus stopped while a robot was moving.

No table: the notice is a key on the person's own expired `hardware.routine_running` row (that
row is already per user and per project, and carries `robot_id` / `robot_name` from when it
parked). The start-up sweep stamps it; a read lists the caller's; a dismiss, or a torque-off
card that ran for the robot (`clear_interrupted`), removes the stamp.
"""

from __future__ import annotations

import uuid
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.tools.hardware_bus_names import ROUTINE_RUNNING
from solus_api.models import ConfirmationStatus, ToolConfirmation, utcnow

AT_KEY: Final = "interrupted_at"
_MAX_NOTICES: Final = 20


async def expire_and_note(session: AsyncSession) -> int:
    """Expire every pending running row; each one that names its robot becomes a notice."""
    rows = await session.scalars(
        select(ToolConfirmation).where(
            ToolConfirmation.tool == ROUTINE_RUNNING,
            ToolConfirmation.status == ConfirmationStatus.PENDING,
        )
    )
    now = utcnow().isoformat()
    count = 0
    for row in rows:
        row.status = ConfirmationStatus.EXPIRED
        if row.args.get("robot_id"):
            row.args = {**row.args, AT_KEY: now}
        count += 1
    return count


def _notices_of(project_id: uuid.UUID, user_id: uuid.UUID) -> Any:
    return (
        ToolConfirmation.tool == ROUTINE_RUNNING,
        ToolConfirmation.project_id == project_id,
        ToolConfirmation.user_id == user_id,
        ToolConfirmation.args[AT_KEY].as_string().is_not(None),
    )


async def list_interrupted(
    session: AsyncSession, project_id: uuid.UUID, user_id: uuid.UUID
) -> list[dict[str, str]]:
    """The caller's notices, newest first, one per robot."""
    rows = await session.scalars(
        select(ToolConfirmation)
        .where(*_notices_of(project_id, user_id))
        .order_by(ToolConfirmation.created_at.desc())
        .limit(_MAX_NOTICES * 5)
    )
    seen: dict[str, dict[str, str]] = {}
    for row in rows:
        robot = str(row.args["robot_id"])
        seen.setdefault(
            robot,
            {
                "robot_id": robot,
                "robot_name": str(row.args.get("robot_name") or "the robot")[:80],
                "at": str(row.args[AT_KEY]),
            },
        )
    return list(seen.values())[:_MAX_NOTICES]


async def clear_interrupted(
    session: AsyncSession, project_id: uuid.UUID, user_id: uuid.UUID, robot_id: uuid.UUID | str
) -> None:
    """Drop the caller's notices for one robot (the caller commits). Safe when there are none."""
    rows = await session.scalars(select(ToolConfirmation).where(*_notices_of(project_id, user_id)))
    for row in rows:
        if str(row.args.get("robot_id")) == str(robot_id):
            row.args = {k: v for k, v in row.args.items() if k != AT_KEY}
