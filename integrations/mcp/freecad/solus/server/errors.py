"""The error text every refusal carries: `<code>: <fixed explanation>` plus one optional line
`details: <JSON>` (docs/api/freecad-development.md section 1 and 8).

Explanations are fixed strings. Details carry only stable codes, op ids, field paths and a small
hole position index, and are bounded to 2 KiB: never file paths, design contents, add-on messages
or the RPC token.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any, Final

from solus_contracts.design.models import MAX_POSITIONS

MAX_DETAILS_BYTES: Final = 2048
MAX_ISSUES: Final = 20
_TOKEN: Final = re.compile(r"^[A-Za-z0-9_.:$\[\]-]{1,64}$")
_DETAIL_KEYS: Final = frozenset({"issues", "op_id", "op", "reason", "committed", "position"})
#: Highest hole position index a plan may carry.
MAX_POSITION: Final = MAX_POSITIONS - 1

EXPLANATIONS: Final[dict[str, str]] = {
    "invalid_plan": "the plan or arguments failed validation; nothing ran",
    "op_failed": "an operation failed; the whole transaction was aborted and nothing was written",
    "stale_plan": "the document changed since it was read; read it again and preview again",
    "addon_unavailable": "the Solus FreeCAD add-on is not available; install it from Solus "
    "settings, start FreeCAD, then retry",
    "path_outside_workspace": "the path is outside the linked workspace, absolute, traversing "
    "or a symlink",
    "document_not_found": "no open document has that name",
    "object_not_found": "the document has no object with that exact name",
    "file_not_found": "the workspace file does not exist",
    "file_exists": "the file already exists and is never overwritten here",
    "not_a_solid": "the object has no solid shape for this measurement",
}


class FreeCADToolError(Exception):
    """A typed refusal. `str()` is exactly the text the MCP client sees."""

    def __init__(self, code: str, details: Mapping[str, Any] | None = None) -> None:
        if code not in EXPLANATIONS:
            raise ValueError("unknown error code")
        self.code = code
        self.details: dict[str, Any] = sanitize_details(details or {})
        text = f"{code}: {EXPLANATIONS[code]}"
        if self.details:
            text += "\ndetails: " + json.dumps(self.details, sort_keys=True, separators=(",", ":"))
        super().__init__(text)


def invalid(path: str, code: str) -> FreeCADToolError:
    """`invalid_plan` with one issue."""
    return FreeCADToolError("invalid_plan", {"issues": [{"path": path, "code": code}]})


def _token(value: Any) -> str | None:
    return value if isinstance(value, str) and _TOKEN.match(value) else None


def _issues(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    out: list[dict[str, str]] = []
    for item in value[:MAX_ISSUES]:
        if isinstance(item, Mapping):
            path, code = _token(item.get("path")), _token(item.get("code"))
            if path and code:
                out.append({"path": path, "code": code})
    return out


def sanitize_details(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Keep only whitelisted keys holding short code-like strings, booleans, a bounded position
    index and issue lists."""
    out: dict[str, Any] = {}
    for key, value in raw.items():
        if key not in _DETAIL_KEYS:
            continue
        if key == "issues":
            issues = _issues(value)
            if issues:
                out[key] = issues
        elif key == "committed":
            if isinstance(value, bool):
                out[key] = value
        elif key == "position":
            if type(value) is int and 0 <= value <= MAX_POSITION:
                out[key] = value
        elif (text := _token(value)) is not None:
            out[key] = text
    encoded = json.dumps(out, separators=(",", ":"))
    return out if len(encoded.encode()) <= MAX_DETAILS_BYTES else {}
