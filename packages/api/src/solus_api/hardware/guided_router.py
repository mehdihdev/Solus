"""docs/api/hardware.md "The step status route" (SOLUSDEV-326 P7): the live line of the guided
step a card shows. Memory only: it never touches the bus. The caller's own step row, else 404.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter
from sqlalchemy import select

from solus_api.agent.tools.hardware_bus_names import GUIDED_STEP, ROUTINE_RUNNING
from solus_api.core.errors import APIError
from solus_api.core.responses import envelope
from solus_api.deps import ProjectCtx, SessionDep, require_role
from solus_api.hardware.guided import OPERATIONS
from solus_api.hardware.routines import ROUTINES
from solus_api.models import Role, ToolConfirmation

router = APIRouter(prefix="/api/v1/projects/{project_id}/hardware/guided")


@router.get("/{confirmation_id}/status")
async def step_status(
    confirmation_id: uuid.UUID, ctx: ProjectCtx, session: SessionDep
) -> dict[str, Any]:
    require_role(ctx, Role.MEMBER)
    tool = await session.scalar(
        select(ToolConfirmation.tool).where(
            ToolConfirmation.id == confirmation_id,
            ToolConfirmation.project_id == ctx.project.id,
            ToolConfirmation.user_id == ctx.user.id,
            ToolConfirmation.tool.in_((GUIDED_STEP, ROUTINE_RUNNING)),
        )
    )
    if tool is None:
        raise APIError(404, "not_found", "No such action.")
    if tool == ROUTINE_RUNNING:
        running = ROUTINES.by_confirmation(str(confirmation_id))
        line = None if running is None else ROUTINES.status(running.id)
        if running is None or line is None:
            return envelope(None)
        # the robot id lets the Live Bench Stop match the routine to its session's robot
        return envelope({**line, "robot_id": str(running.robot_id)})
    for op in list(OPERATIONS._ops.values()):  # noqa: SLF001 — ponytail: no lookup by row yet
        if op.row is not None and op.row[1] == str(confirmation_id):
            return envelope(OPERATIONS.status(op.id, op.row[0]))
    return envelope(None)
