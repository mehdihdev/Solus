"""`firmware.flashed` and `firmware.read` history rows (SOLUSDEV-320 P5-T7, SOLUSDEV-326
P5-T13, docs/api/solus.md §9).

The success twin of `agent/errors_filing.file_tool_error`: a `code.arduino_upload` call that
RAN and left the board flashed, or a `code.arduino_read_chip` call that RAN and read the chip,
is one history row. Its values are the STORED call's stamps (`board_flash.FlashStored`) and, for
a read, what the companion answered, each kept only in its documented shape: a companion's
words never put a path or a token into history. The part and brain are linked only when they
are this project's. Called from the same two sites with the same `executed` fact (the runner's
post-dispatch hook and `confirmations.decide_confirmation`, which is where a gated flash
actually runs). Never raises.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Mapping
from typing import Any, Final

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.agent.errors_filing import _project_entity, logger, run_failure
from solus_api.agent.tools.shapes import ToolCall, ToolResult
from solus_api.models import Domain
from solus_api.services.activity import record_project_activity

#: The companion tool whose clean run is a flash, and the one whose clean run is a read.
FLASH_TOOL: Final = "code.arduino_upload"
READ_TOOL: Final = "code.arduino_read_chip"
FLASHED: Final = "firmware.flashed"
READ: Final = "firmware.read"

#: The one definition of a device ref and of the fork's `Commit` and `Application size` rows
#: (docs/api/code-arduino-development.md): `board_flash` validates and stamps with these, and
#: history reads its stamps back with the same ones.
DEVICE_REF = re.compile(r"usb:[^/\\\s]{1,196}")
COMMIT_ROW = re.compile(
    r"(?P<head>[0-9a-f]{12})(?: \(clean\)|(?P<dirty> \+ uncommitted changes in .{1,512}))"
    r"|not read \(.{0,200}\)"
)
SIZE_ROW = re.compile(r"(?P<bytes>\d{1,9}) bytes")
_SKETCH = re.compile(r"(?!/)(?!.*\.\.)[^\\\s]{1,512}")  # workspace-relative, as the fork takes it
_READBACK = re.compile(r"[0-9a-f-]{1,64}")
_SIGNATURE = re.compile(r"[0-9a-f]{6}")
_FQBN = re.compile(r"[a-z0-9_]+(?::[a-z0-9_=]+){2,3}", re.ASCII)
_FULL_COMMIT = re.compile(r"[0-9a-f]{7,64}")


def _shaped(pattern: re.Pattern[str], value: object) -> str | None:
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _size(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < 10**9:
        return None
    return value


def _flashed(args: Mapping[str, Any], value: Mapping[str, Any]) -> dict[str, Any] | None:
    """A flash's own fields, or None unless the board is known to run the new build."""
    if value.get("device_state") != "flashed":
        return None
    plan = _mapping(args.get("plan"))
    commit = COMMIT_ROW.fullmatch(plan["commit"]) if isinstance(plan.get("commit"), str) else None
    size = SIZE_ROW.fullmatch(plan.get("application_size") or "") if plan else None
    head = commit and commit["head"]  # None for "not read (...)": no commit to name
    return {
        "commit": head and head + ("-dirty" if commit and commit["dirty"] else ""),
        "size_bytes": int(size["bytes"]) if size else None,
        "saved_readback_id": _shaped(
            _READBACK, _mapping(args.get("saved_firmware")).get("readback_id")
        ),
    }


def _read(args: Mapping[str, Any], value: Mapping[str, Any]) -> dict[str, Any] | None:
    """A chip read's own fields, or None unless the chip answered its signature."""
    signature = _shaped(_SIGNATURE, value.get("signature"))
    if value.get("ok") is not True or value.get("dry_run") is not False or signature is None:
        return None
    return {
        "readback_id": _shaped(_READBACK, value.get("readback_id")),
        "size_bytes": _size(value.get("size_bytes")),
        "signature": signature,
        "answered_fqbn": _shaped(_FQBN, value.get("answered_fqbn")),
        "match_commit": _shaped(_FULL_COMMIT, _mapping(value.get("match")).get("commit")),
    }


_ROWS: Final[Mapping[str, tuple[str, Callable[..., dict[str, Any] | None]]]] = {
    FLASH_TOOL: (FLASHED, _flashed),
    READ_TOOL: (READ, _read),
}


async def _own(session: AsyncSession, project_id: Any, value: object) -> uuid.UUID | None:
    """A stamped entity id, only when it names one of THIS project's entities."""
    try:
        return await _project_entity(session, project_id, uuid.UUID(str(value)))
    except ValueError:
        return None


async def record_tool_history(
    sessionmaker: async_sessionmaker[AsyncSession] | Callable[[], Any],
    *,
    project_id: Any,
    user_id: Any,
    call: ToolCall,
    result: ToolResult,
    executed: bool,
) -> None:
    row = _ROWS.get(call.tool)
    if not (executed and row and result.ok and run_failure(result) is None):
        return
    try:
        activity, fields = row
        own = fields(call.args, _mapping(result.value))
        if own is None:
            return
        async with sessionmaker() as session:
            try:
                part = await _own(session, project_id, call.args.get("part_entity_id"))
                brain = await _own(session, project_id, call.args.get("brain_id"))
                await record_project_activity(
                    session,
                    project_id,
                    activity,
                    actor_id=user_id,
                    domain=Domain.CODE.value,
                    payload={
                        "tool": call.tool,
                        "device_ref": _shaped(DEVICE_REF, call.args.get("device_ref")),
                        "brain_id": str(brain) if brain else None,
                        "sketch": _shaped(_SKETCH, call.args.get("sketch")),
                        **own,
                    },
                    entity_ids=[entity for entity in (part, brain) if entity is not None],
                )
                await session.commit()
            except Exception:
                await session.rollback()  # a shared session is handed back usable
                raise
    except Exception as exc:  # noqa: BLE001 — history must never fail the turn
        logger.warning(
            "flash history skipped call_id=%.128r project=%s reason=%s",
            call.call_id,
            project_id,
            type(exc).__name__,
        )
