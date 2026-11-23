"""Cloud-owned text-write plans; raw bridge authority never reaches the model."""

import hashlib
import json
import re
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from solus_api.agent import routed_writes
from solus_api.agent.cards import chip
from solus_api.agent.tools.shapes import ToolDescriptor, ToolErrorCode
from solus_api.agent.tools.tool import Tool, ToolException
from solus_api.bridge.tool import _diff_rows
from solus_api.contracts.action_gate import Card

_FINGERPRINT = re.compile(r"(?:[0-9a-f]{16}:){3}[0-9a-f]{16}")
#: A write card's ceiling (SOLUSDEV-321 P6): the bridge keeps at most CARD_ROWS preview rows of at
#: most ROW_CHARS characters (`bridge/tool.py:_diff_rows`), and the companion's preview is the file
#: and fingerprint rows, then one row per ROW_CHARS-character chunk of the longer side.
CARD_ROWS: Final = 40
ROW_CHARS: Final = 400
_PAST_CEILING: Final = "exceed preview limits"
_MASK: Final = "[REDACTED]"
_NOT_COMPOSED: Final = (
    "This file is not the calibration Solus composed. Call hardware.calibration_file again "
    "and write exactly what it returned."
)
_COMPOSED_ROW: Final = {
    "label": "Composed by Solus",
    "before": None,
    "after": "Exactly the text Solus composed",
}
#: A card's chips: the file name fits the 80-character title, the path the 400-character body.
_NAME_CHARS: Final = 60
_PATH_CHARS: Final = 240


def card_rows(old: str, new: str) -> int:
    """The rows a complete write card of `old` → `new` takes."""
    return 2 + max(1, -(-max(len(old), len(new)) // ROW_CHARS))


class WriteArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    path: str = Field(min_length=1, max_length=400)
    content: str = Field(max_length=200 * 1024)
    create_dirs: bool = False


def _refuse(message: str = "A fresh complete file preview is required.") -> ToolException:
    return ToolException(message, code=ToolErrorCode.TOOL_ERROR, retryable=False)


def _parse(args: dict[str, Any]) -> dict[str, Any]:
    try:
        return WriteArgs.model_validate(args).model_dump()
    except ValidationError:
        raise _refuse("Invalid text-write arguments.") from None


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@dataclass
class _Ticket:
    args: str
    rows: str
    fingerprint: str
    consumed: bool = False


def _file_chip(path: str) -> str:
    return chip(path.rsplit("/", 1)[-1], _NAME_CHARS)


class MachineWriteTool:
    requires_complete_preview = True
    #: SOL continues after any decision on a write's card, as after a hardware card.
    card_resumes = True

    def __init__(self, raw: Tool) -> None:
        if raw.descriptor.name != "machine.write_file":
            raise ValueError("Expected the owned machine.write_file bridge capability")
        self._raw = raw
        self._ticket: ContextVar[_Ticket | None] = ContextVar("machine_write_preview", default=None)
        self._descriptor = ToolDescriptor(
            name="machine.write_file",
            description=(
                "Create or edit one workspace text file with a complete before/after preview "
                "and verified readback. This tool reads and validates existing content internally; "
                "A separate machine.read_file call is not needed for a fully specified write."
            ),
            params=WriteArgs.model_json_schema(),
            returns={"type": "object"},
            requires_confirmation=True,
            consent_summary="Write the reviewed text to the selected workspace file.",
            files_errors=True,
        )

    @property
    def descriptor(self) -> ToolDescriptor:
        return self._descriptor

    def _clear(self) -> None:
        ticket = self._ticket.get()
        if ticket is not None:
            ticket.consumed = True
        self._ticket.set(None)

    async def _observe(self, args: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
        plan = await self._raw.invoke({**args, "dry_run": True})
        if (
            not isinstance(plan, dict)
            or plan.get("ok") is not True
            or plan.get("dry_run") is not True
        ):
            raise _refuse()
        rows = _diff_rows(plan.get("preview"))
        fingerprint = plan.get("fingerprint")
        if not rows or not isinstance(fingerprint, str) or not _FINGERPRINT.fullmatch(fingerprint):
            raise _refuse()
        if any(
            "[REDACTED]" in value
            for row in rows
            for value in row.values()
            if isinstance(value, str)
        ):
            raise _refuse(
                "The complete file preview is unavailable after sensitive-data filtering."
            )
        content_rows = [row for row in rows if row["label"].startswith("Content ")]
        if (
            rows[0] != {"label": "File", "before": None, "after": args["path"]}
            or len(rows) < 3
            or rows[1] != {"label": "File state fingerprint", "before": None, "after": fingerprint}
            or not content_rows
            or [row["label"] for row in content_rows]
            != [f"Content {i + 1}" for i in range(len(content_rows))]
            or any(not isinstance(row["after"], str) for row in content_rows)
            or "".join(row["after"] for row in content_rows) != args["content"]
        ):
            raise _refuse("The complete file preview does not match the requested text.")
        return rows, fingerprint

    async def current_text(self, path: str) -> str | None:
        """The file's current text, the read half of a read-modify-write (SOLUSDEV-321 P6): a dry
        run of the raw write with empty content, whose preview's `before` chunks are the file.
        Nothing is written, and no ticket is issued. None when the file does not exist yet.
        Refused past a card's ceiling, when the preview is incomplete, or when sensitive-data
        filtering masked part of the file (writing back would write the mask)."""
        parsed = _parse({"path": path, "content": ""})
        try:
            plan = await self._raw.invoke({**parsed, "dry_run": True})
        except ToolException as exc:
            if _PAST_CEILING in exc.message:
                raise _refuse(
                    f"The file is longer than a write card shows ({CARD_ROWS} rows of "
                    f"{ROW_CHARS} characters)."
                ) from None
            raise _refuse("The current file could not be read through its write preview.") from None
        complete = isinstance(plan, dict) and plan.get("ok") is True and plan.get("dry_run") is True
        rows = _diff_rows(plan.get("preview")) if complete else []
        befores = [row["before"] for row in rows if row["label"].startswith("Content ")]
        if not befores:
            raise _refuse()
        if all(before is None for before in befores):
            return None
        text = "".join(before or "" for before in befores)
        if _MASK in text:
            raise _refuse("Part of the current file is masked by sensitive-data filtering.")
        return text

    def card(self, stored_args: dict[str, Any]) -> Card:
        """SOLUSDEV-326 P5: every parked write carries a card, so it reaches the Hardware slot
        (a call parked without one never does). The whole change is on its preview rows."""
        path, content = str(stored_args["path"]), str(stored_args["content"])
        name = _file_chip(path)
        lines, size = len(content.splitlines()), len(content.encode("utf-8"))
        return Card(
            kind="offer",
            title=f"Edit {name}",
            body=(
                f"Writes {chip(path, _PATH_CHARS)} ({lines} line{'s' * (lines != 1)}, "
                f"{size} byte{'s' * (size != 1)}). Review the whole change under more before "
                "saving."
            ),
            primary="Save the edit",
            secondary="Not now",
            receipt=f"{name} edited",
        )

    def working(self, args: dict[str, Any]) -> str:
        return f"Preparing the edit to {_file_chip(str(args['path']))}"

    async def preview(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        self._clear()
        parsed = _parse(args)
        rows, fingerprint = await self._observe(parsed)
        pinned = routed_writes.pinned_sha256(parsed["path"])
        if pinned is not None and hashlib.sha256(parsed["content"].encode()).hexdigest() != pinned:
            raise _refuse(_NOT_COMPOSED)
        self._ticket.set(_Ticket(_canonical(parsed), _canonical(rows), fingerprint))
        return rows if pinned is None else [*rows, _COMPOSED_ROW]

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        ticket = self._ticket.get()
        consumed = ticket is None or ticket.consumed
        self._clear()
        parsed = _parse(args)
        if ticket is None or consumed or ticket.args != _canonical(parsed):
            raise _refuse()
        rows, fingerprint = await self._observe(parsed)
        if ticket.fingerprint != fingerprint or ticket.rows != _canonical(rows):
            raise _refuse("The file changed since its preview; request a new edit.")
        try:
            result = await self._raw.invoke({**parsed, "expected_fingerprint": ticket.fingerprint})
        except ToolException as exc:
            raise _refuse(
                "The file write was not verified; inspect the file before retrying."
            ) from exc
        if (
            not isinstance(result, dict)
            or result.get("verified") is not True
            or result.get("path") != parsed["path"]
            or result.get("bytes_written") != len(parsed["content"].encode("utf-8"))
        ):
            raise _refuse("The file may have been written, but its result could not be verified.")
        return result


def build_machine_write_tool(raw: Tool) -> MachineWriteTool:
    return MachineWriteTool(raw)
