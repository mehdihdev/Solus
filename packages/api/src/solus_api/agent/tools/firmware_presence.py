"""Presence flashing participates in the existing central confirmation gate. Its card also shows
what the simulation ladder proposes first for the robot it flashes (SOLUSDEV-321 P4-T5, R116).
Preparing the plan it flashes writes nothing to a board, so `hardware.prepare_presence` parks no
card (SOLUSDEV-326 P5-T17)."""

from typing import Any, Final
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.agent.confirmations import _MAX_PREVIEW_ROWS
from solus_api.agent.tools.hardware_onboarding import _tool_refusal
from solus_api.agent.tools.shapes import ToolDescriptor, ToolErrorCode
from solus_api.agent.tools.simulate import precheck_rows
from solus_api.agent.tools.tool import InProcessTool, ToolException
from solus_api.core.errors import APIError
from solus_api.hardware.presence import PreparePresence, PresenceService
from solus_api.livebench.focus_scope import focus_entity_ids
from solus_api.models import Project, User
from solus_api.services.events import emit_event

#: What the model gets back: the plan and its digests. Never the source (the flash card shows it
#: whole) and never the target's USB identity.
_PREPARED_KEYS: Final = ("plan_id", "source_sha256", "binary_sha256", "profile", "status")
_ID: Final = {"type": "string", "format": "uuid"}


class PresenceFlashTool(InProcessTool):
    """A firmware action must never fall back to plan-ID-only consent."""

    requires_complete_preview = True


def make_presence_tool(service: PresenceService) -> InProcessTool:
    async def invoke(args: dict[str, Any]) -> dict[str, Any]:
        try:
            return await service.execute(UUID(args["plan_id"]))
        except APIError as exc:
            raise ToolException(
                exc.message, code=ToolErrorCode.TOOL_ERROR, retryable=False
            ) from None

    async def preview(args: dict[str, Any]) -> list[dict[str, Any]]:
        rows = await service.preview(UUID(args["plan_id"]))
        plan = await service.plan(UUID(args["plan_id"]))
        advice = await precheck_rows(
            service.session,
            service.project_id,
            service.user_id,
            lambda own: focus_entity_ids(own, service.project_id, UUID(plan.attrs["robot_id"])),
            room=_MAX_PREVIEW_ROWS - len(rows),
        )
        return [*rows, *advice]

    return PresenceFlashTool(
        ToolDescriptor(
            name="hardware.flash_presence",
            description=(
                "Flash a prepared presence plan onto its reviewed local MCU. "
                "Never flash driver boards."
            ),
            params={
                "type": "object",
                "properties": {"plan_id": {"type": "string", "format": "uuid"}},
                "required": ["plan_id"],
                "additionalProperties": False,
            },
            returns={"type": "object"},
            requires_confirmation=True,
            timeout_seconds=150,
            consent_summary=(
                "Erase and replace this board firmware with the complete reviewed presence source."
            ),
        ),
        invoke,
        preview,
    )


async def _emit_presence_prepared(service: PresenceService, payload: dict[str, Any]) -> None:
    """The prepare route's event (`hardware_router.prepare_presence`), consent-gated in
    `emit_event`."""
    session = service.session
    user = await session.scalar(select(User).where(User.id == service.user_id))
    team_id = await session.scalar(select(Project.team_id).where(Project.id == service.project_id))
    if user is not None and team_id is not None:
        emit_event(
            session,
            user=user,
            event_type="hardware.presence_prepared",
            team_id=team_id,
            project_id=service.project_id,
            payload=payload,
        )


def make_prepare_presence_tool(
    service: PresenceService, sessions: async_sessionmaker[AsyncSession]
) -> InProcessTool:
    """`service` names the turn's project, member, store and provider. Its session is the turn's
    SSE dependency session and is never used here: each call works on its own."""

    async def invoke(args: dict[str, Any]) -> dict[str, Any]:
        ids = {key: args[key] for key in ("robot_id", "brain_id")}
        try:
            robot_id, brain_id = UUID(ids["robot_id"]), UUID(ids["brain_id"])
            body = PreparePresence.model_validate({k: v for k, v in args.items() if k not in ids})
        except ValueError:  # a pydantic ValidationError is one
            raise ToolException(
                "The ids are UUIDs; kind topology needs wiring_proposal_id and no other kind "
                "takes one.",
                code=ToolErrorCode.INVALID_ARGS,
                retryable=False,
            ) from None
        # `prepare` locks the project row before it writes. Closing the call's own session, on a
        # refusal and on a timeout's cancel too, drops the lock and half a plan.
        async with sessions() as own:
            scoped = PresenceService(
                own, service.project_id, service.user_id, service.store, service.provider
            )
            try:
                prepared = await scoped.prepare(robot_id, brain_id, body)
            except APIError as exc:
                raise _tool_refusal(exc) from None
            await _emit_presence_prepared(
                scoped,
                {
                    "plan_id": prepared["plan_id"],
                    "robot_id": str(robot_id),
                    "brain_id": str(brain_id),
                    "source_sha256": prepared["source_sha256"],
                    "binary_sha256": prepared["binary_sha256"],
                },
            )
            await own.commit()
        return {key: prepared[key] for key in _PREPARED_KEYS}

    return InProcessTool(
        ToolDescriptor(
            name="hardware.prepare_presence",
            description=(
                "Compile presence firmware for a robot's USB brain into a plan for "
                "hardware.flash_presence. Nothing is written to the board."
            ),
            params={
                "type": "object",
                "properties": {
                    "robot_id": _ID,
                    "brain_id": _ID,
                    "profile_id": {"enum": ["uno_avr", "nano_avr"]},
                    "kind": {"enum": ["heartbeat", "probe", "topology"]},
                    "channel": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 64,
                        "pattern": "^[A-Za-z][A-Za-z0-9_.-]*$",
                    },
                    "wiring_proposal_id": _ID,
                },
                "required": ["robot_id", "brain_id", "profile_id", "kind", "channel"],
                "additionalProperties": False,
            },
            returns={"type": "object"},
            timeout_seconds=150,
        ),
        invoke,
    )
