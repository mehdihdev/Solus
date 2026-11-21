"""The member's own workspace sketches as evidence for an inspection (SOLUSDEV-326 P5-T11;
docs/api/hardware.md §4 "SOL's hardware tools").

A sketch entity of a LOCAL source the member linked is read through that member's own companion
(`machine.read_code_file`, as `agent/tools/read_code_file.py` reads a working copy) and handed to
the local runner beside their authorized sources, where the print-order parser names a line
stream's channels. Sketch text is untrusted input: bounded here, parsed by syntax tree there,
never executed and never instructions. A sketch that cannot be read is skipped alone.
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import PurePosixPath
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.tools.tool import ToolException
from solus_api.bridge.registry import BridgeSession, BridgeSessionRegistry
from solus_api.bridge.service import dispatch
from solus_api.connectors.local_acquire import BridgeFolderAcquirer
from solus_api.graph import kinds
from solus_api.hardware.detect import ProposalOut
from solus_api.hardware.local_sources import MAX_SOURCE_REFS
from solus_api.models import GraphEntity, Source, SourceStatus, SourceType

logger = logging.getLogger("solus.hardware.sketch_sources")

READ_TOOL: Final = "machine.read_code_file"
MAX_SKETCHES: Final = MAX_SOURCE_REFS
MAX_SKETCH_BYTES: Final = 128 * 1024
#: Every read of one inspection together: the listen waits for them.
# ponytail: one budget for all reads; a per-read timeout if one slow file starves the rest.
READ_BUDGET_S = 10.0
#: The runner's opaque source token (`decode_extraction_source`), which is also what a card
#: shows: a file name with any other character is left out, so no path or prose reaches either.
_NAME: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}")

#: The runner's print-order parser, as `RepoMatchOut.parser_id` names it (held equal to the
#: plugin's own id by livebench's `lb_sketch_parser_test`).
PRINT_ORDER_PARSER: Final = "sketch-print-order"

#: What an inspection calls for its extra sources, bound to one member in one project.
SketchSources = Callable[[AsyncSession], Awaitable[list[dict[str, Any]]]]


def _offers_read(live: BridgeSession) -> bool:
    return any(
        spec.descriptor.name == READ_TOOL and not spec.descriptor.requires_confirmation
        for spec in live.inventory
    )


async def _read(live: BridgeSession, path: str, call_cap_bytes: int) -> dict[str, Any] | None:
    """One sketch as a runner source, or None when the companion did not answer its text."""
    name = PurePosixPath(path).name
    if _NAME.fullmatch(name) is None:
        return None
    try:
        result = await dispatch(live, READ_TOOL, {"path": path}, call_cap_bytes=call_cap_bytes)
        value = result.value if result.ok else None
        if (
            not isinstance(value, Mapping)
            or value.get("path") != path
            or value.get("encoding") != "utf-8"
            or not isinstance(value.get("content"), str)
        ):
            return None
        content = value["content"].encode("utf-8")
    except (ToolException, TimeoutError, ValueError):  # ValueError: text that is not encodable
        return None  # the budget's own expiry is a cancellation here, never this TimeoutError
    if len(content) > MAX_SKETCH_BYTES:
        return None
    return {"source_ref": name, "suffix": PurePosixPath(name).suffix, "content": content}


async def workspace_sketch_sources(
    session: AsyncSession,
    bridge: BridgeSessionRegistry | None,
    *,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    team_id: uuid.UUID,
    call_cap_bytes: int,
) -> list[dict[str, Any]]:
    """The sketches of `user_id`'s own connected LOCAL sources in `project_id`, read through
    their companion: `{source_ref, suffix, content}` each, at most `MAX_SKETCHES`. No companion
    gives none; never raises for a file or a companion that fails."""
    if bridge is None or bridge.get(user_id, team_id, project_id) is None:
        return []
    acquirer = BridgeFolderAcquirer(
        sessions=bridge,
        project_id=project_id,
        team_id=team_id,
        acting_user_id=user_id,
        call_cap_bytes=call_cap_bytes,
    )
    found = await session.execute(
        select(GraphEntity.id, GraphEntity.attrs, Source.config)
        .join(Source, GraphEntity.source_id == Source.id)
        .where(
            GraphEntity.project_id == project_id,
            GraphEntity.kind == kinds.ARDUINO_SKETCH,
            GraphEntity.deleted_at.is_(None),
            Source.project_id == project_id,
            Source.type == SourceType.LOCAL,
            Source.status == SourceStatus.CONNECTED,
            Source.created_by == user_id,
        )
        .order_by(GraphEntity.name, GraphEntity.id)
        .limit(MAX_SKETCHES)
    )
    sources: list[dict[str, Any]] = []
    try:
        async with asyncio.timeout(READ_BUDGET_S):
            for entity_id, attrs, config in found.tuples().all():
                path = attrs.get("sketch_file")
                live = acquirer.session_for(config)
                if not isinstance(path, str) or live is None or not _offers_read(live):
                    continue
                source = await _read(live, path, call_cap_bytes)
                if source is None:
                    logger.debug("workspace sketch left out entity=%s", entity_id)
                elif source not in sources:
                    sources.append(source)
    except TimeoutError:
        logger.debug("workspace sketch reads stopped at the time budget project=%s", project_id)
    return sources


def print_order_sketch(proposal: ProposalOut, channels: Sequence[str]) -> tuple[str, bool] | None:
    """Why a lone board's channels have their names: (the sketch's label, whether its baud is
    the one heard) when `channels` are exactly the names the proposal's only repo match, a
    print-order sketch, gave the stream's columns; else None."""
    stream = proposal.stream
    if stream is None or len(proposal.repo_matches) != 1:
        return None
    match = proposal.repo_matches[0]
    if match.parser_id != PRINT_ORDER_PARSER or list(channels) != stream.channel_names:
        return None
    baud = match.params.get("baud")
    return match.label, type(baud) is int and baud == proposal.params.get("baud")


def bound_sketch_sources(
    bridge: BridgeSessionRegistry | None,
    *,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    team_id: uuid.UUID | None,
    call_cap_bytes: int,
) -> SketchSources | None:
    """`workspace_sketch_sources` for one member in one project, or None without a bridge."""
    if bridge is None or team_id is None:
        return None

    async def sketches(session: AsyncSession) -> list[dict[str, Any]]:
        return await workspace_sketch_sources(
            session,
            bridge,
            project_id=project_id,
            user_id=user_id,
            team_id=team_id,
            call_cap_bytes=call_cap_bytes,
        )

    return sketches


__all__ = [
    "MAX_SKETCHES",
    "MAX_SKETCH_BYTES",
    "PRINT_ORDER_PARSER",
    "SketchSources",
    "bound_sketch_sources",
    "print_order_sketch",
    "workspace_sketch_sources",
]
