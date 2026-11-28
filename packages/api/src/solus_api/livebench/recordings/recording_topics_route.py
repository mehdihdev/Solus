"""SOLUSDEV-330 P6: a converted recording's channel table, read per viewer (P6 spec 1.15, "The
topics read"; docs/api/bench-runs.md).

`GET /bench/runs/{run_id}/topics` answers `RecordingTopicsOut`: the stored `recording.source`
(1.4) as the caller may read it. A member's read, no data event.

Who sees what (decision 17) is the run routes' own rule, never a second one: the run through
`store.record` (a hidden part's run, another team's and an unknown one are one 404, and so is a
run with no source: a recorded session); its manifest through `load_visible`. Only the channels
whose device that visible manifest lists are answered (`manifest_devices` and its sensor rows),
so a teammate never reads the importer's unmapped channels (`real=True`) and nobody reads a
hidden part's; a channel's `part_id` only for a part the visible manifest names; `unchecked`
only over those parts. The candidates (1.13 R3) are read now, under the caller's bound scope, for
the visible unmapped channels only, and the hinted robot's name only when the caller may see the
robot (`robot_root`); else the name is None and its overlap 0. Every name is cut to one
printable line of at most 120 characters; nothing else of the recording is echoed but its
validated, stored rows.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping, Sequence
from typing import Any, Final

from fastapi import APIRouter, Depends, Request
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.cards import single_line
from solus_api.core.errors import APIError
from solus_api.core.responses import envelope
from solus_api.deps import ProjectCtx, SessionDep, require_role, require_verified
from solus_api.graph.read_scope import current_scope
from solus_api.hardware.store import robot_root
from solus_api.livebench.recordings.import_types import RecordingChannel, RecordingTopicsOut
from solus_api.livebench.recordings.recording_mapping import channel_candidates
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs import store
from solus_api.livebench.runs.models import RunManifest, manifest_devices
from solus_api.livebench.runs.run_visibility import load_visible
from solus_api.models import GraphEntity, Role

router = APIRouter(
    prefix="/api/v1/projects/{project_id}/bench/runs", dependencies=[Depends(require_verified)]
)
logger = logging.getLogger(__name__)

#: a name the table shows (a robot's, a part's): one printable line of at most this
_RTR_NAME_MAX_CHARS: Final = 120
_RTR_CANDIDATES_MAX: Final = 3


def _rtr_source(entity: GraphEntity) -> rt.RecordingSource:
    """The record's stored source; the run's 404 when it has none (a recorded session) or a
    stored one that no longer validates."""
    held = entity.attrs.get(store.RECORDING)
    try:
        recording = None if held is None else rt.RunRecording.model_validate(held)
    except ValidationError:
        recording = None
    if recording is None or recording.source is None:
        logger.info("recording topics refused run=%s reason=%s", entity.id, "no source")
        raise APIError(404, "not_found", "Run not found")
    return recording.source


def _rtr_name(text: str | None) -> str | None:
    name = single_line(text or "", _RTR_NAME_MAX_CHARS)
    return name or None


def _rtr_channels(
    source: rt.RecordingSource, visible: RunManifest
) -> tuple[list[RecordingChannel], frozenset[uuid.UUID]]:
    """The channels whose device `visible` lists, in the stored order, each `part_id` kept only
    for a part `visible` names; and those parts."""
    devices = set(manifest_devices(visible)) | {sensor.device_id for sensor in visible.sensors}
    parts = frozenset(part.entity_id for part in visible.parts)
    kept = [
        channel if channel.part_id is None or channel.part_id in parts
        else channel.model_copy(update={"part_id": None})
        for channel in source.channels
        if channel.device_id in devices
    ]  # fmt: skip
    return kept, parts


async def _rtr_hint(
    session: AsyncSession, project_id: uuid.UUID, source: rt.RecordingSource
) -> tuple[uuid.UUID | None, str | None]:
    """The hinted robot and its name, when the caller may see that robot; else (None, None)."""
    if source.robot_hint is None:
        return None, None
    try:
        robot = await robot_root(session, project_id, source.robot_hint)
    except APIError:
        return None, None
    name = _rtr_name(robot.name)
    return (robot.id, name) if name is not None else (None, None)


async def _rtr_names(
    session: AsyncSession, project_id: uuid.UUID, part_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, str]:
    """The names of the parts the caller may see among `part_ids`, each one line."""
    if not part_ids:
        return {}
    stmt = select(GraphEntity.id, GraphEntity.name).where(
        GraphEntity.project_id == project_id,
        GraphEntity.id.in_(list(part_ids)),
        current_scope(project_id).entity_predicate(),
    )
    named = {part: _rtr_name(name) for part, name in (await session.execute(stmt)).tuples()}
    return {part: name for part, name in named.items() if name is not None}


async def _rtr_candidates(
    session: AsyncSession,
    project_id: uuid.UUID,
    channels: Sequence[RecordingChannel],
    robot_id: uuid.UUID | None,
) -> dict[str, list[str]]:
    """Device id → the names of at most three visible candidate parts, unmapped channels only
    (1.13 R3; the hinted robot's parts when the caller sees it)."""
    found: Mapping[str, list[uuid.UUID]] = await channel_candidates(
        session, project_id, channels, robot_id=robot_id, limit=_RTR_CANDIDATES_MAX
    )
    names = await _rtr_names(session, project_id, [p for parts in found.values() for p in parts])
    shown = {device: [names[p] for p in parts if p in names] for device, parts in found.items()}
    return {device: listed for device, listed in shown.items() if listed}


async def _rtr_table(
    session: AsyncSession, project_id: uuid.UUID, source: rt.RecordingSource, visible: RunManifest
) -> dict[str, Any]:
    channels, parts = _rtr_channels(source, visible)
    hint, hint_name = await _rtr_hint(session, project_id, source)
    candidates = await _rtr_candidates(session, project_id, channels, hint)
    table = RecordingTopicsOut(
        file_name=source.file_name, format=source.format, duration_ms=source.duration_ms,
        rebased=source.rebased, channels=channels, channels_cut=source.channels_cut,
        names_refused=source.names_refused, messages_late=source.messages_late, stop=source.stop,
        judged=source.judged,
        unchecked=sum(judged.unmet for judged in source.judged_parts if judged.part_id in parts),
        robot_hint_name=hint_name,
        robot_hint_overlap=source.robot_hint_overlap if hint_name is not None else 0,
        candidates=candidates,
    )  # fmt: skip
    return table.model_dump(mode="json")


@router.get("/{run_id}/topics")
async def run_recording_topics(
    ctx: ProjectCtx, session: SessionDep, request: Request, run_id: uuid.UUID
) -> dict[str, Any]:
    """A converted recording's channels as the caller may read them."""
    require_role(ctx, Role.MEMBER)
    entity = await store.record(session, ctx.project.id, run_id)
    source = _rtr_source(entity)
    ttl = request.app.state.settings.artifact_ttl_seconds
    artifacts = request.app.state.artifact_store
    visible = await load_visible(session, artifacts, entity, ctx.user.id, ttl)
    return envelope(await _rtr_table(session, ctx.project.id, source, visible))
