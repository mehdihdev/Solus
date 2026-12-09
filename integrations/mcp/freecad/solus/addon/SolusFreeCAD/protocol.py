"""Wire constants, the add-on error type and the JSON envelope (docs/api/freecad-development.md
sections 4 and 8). Pure standard library; imported by the RPC layer and by every method."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any

PROTOCOL_VERSION = 2  # 2: challenge-response auth, no bearer token
ADDON_VERSION = "0.1.0"

MAX_PARAM_BYTES = 256 * 1024
MAX_REQUEST_BODY_BYTES = 2 * 1024 * 1024  # XML-escaped form of a 256 KiB parameter, with room
MAX_DETAILS_BYTES = 2048

CODE_INVALID_PLAN = "invalid_plan"
CODE_OP_FAILED = "op_failed"
CODE_STALE_PLAN = "stale_plan"
CODE_ADDON_UNAVAILABLE = "addon_unavailable"
CODE_PATH_OUTSIDE = "path_outside_workspace"
CODE_DOCUMENT_NOT_FOUND = "document_not_found"
CODE_OBJECT_NOT_FOUND = "object_not_found"
CODE_FILE_NOT_FOUND = "file_not_found"
CODE_FILE_EXISTS = "file_exists"
CODE_NOT_A_SOLID = "not_a_solid"

#: Fixed explanations: no path, design content or ingested text is ever embedded in a message.
MESSAGES: dict[str, str] = {
    CODE_INVALID_PLAN: "the plan or arguments fail validation; nothing ran",
    CODE_OP_FAILED: "an operation failed; the whole transaction was aborted",
    CODE_STALE_PLAN: "the document changed since the preview; nothing was written",
    CODE_ADDON_UNAVAILABLE: "the add-on cannot do this here",
    CODE_PATH_OUTSIDE: "a path is outside the linked workspace",
    CODE_DOCUMENT_NOT_FOUND: "no open document by that name",
    CODE_OBJECT_NOT_FOUND: "no object by that exact name in the document",
    CODE_FILE_NOT_FOUND: "the workspace file does not exist",
    CODE_FILE_EXISTS: "a new-file write would overwrite an existing file",
    CODE_NOT_A_SOLID: "the object has no solid shape for this measurement",
}

REASON_RPC_TIMEOUT = "rpc_timeout"
REASON_OUTCOME_UNKNOWN = "rpc_timeout_outcome_unknown"
OUTCOME_UNKNOWN_MESSAGE = (
    "the call timed out while running and may still complete; "
    "re-inspect the document before retrying"
)


class AddonError(Exception):
    """A typed failure that reaches the caller as `{"ok": false, "error": {...}}`."""

    def __init__(
        self, code: str, details: dict[str, Any] | None = None, *, message: str | None = None
    ) -> None:
        super().__init__(code)
        self.code = code
        self.message = message
        self.details: dict[str, Any] = dict(details or {})

    def to_error(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message or MESSAGES.get(self.code, self.code),
            "details": _bounded(self.details),
        }


def op_failed(
    reason: str,
    *,
    op_id: str | None = None,
    op: str | None = None,
    committed: bool = False,
    position: int | None = None,
) -> AddonError:
    """`op_failed` with a stable reason (and which op and plan position, when known)."""
    details: dict[str, Any] = {"reason": reason, "committed": committed}
    if op_id is not None:
        details["op_id"] = op_id
    if op is not None:
        details["op"] = op
    if position is not None:
        details["position"] = position
    return AddonError(CODE_OP_FAILED, details)


def outcome_unknown() -> AddonError:
    """A call timed out while ALREADY RUNNING: it may still commit. Never claims `committed`."""
    return AddonError(
        CODE_OP_FAILED,
        {"reason": REASON_OUTCOME_UNKNOWN},
        message=OUTCOME_UNKNOWN_MESSAGE,
    )


def _bounded(details: dict[str, Any]) -> dict[str, Any]:
    try:
        text = json.dumps(details, ensure_ascii=True, allow_nan=False)
    except (TypeError, ValueError):
        return {}
    return details if len(text) <= MAX_DETAILS_BYTES else {}


def ok_envelope(result: dict[str, Any]) -> str:
    return json.dumps({"ok": True, "result": result}, ensure_ascii=True, allow_nan=False)


def error_envelope(error: AddonError) -> str:
    return json.dumps({"ok": False, "error": error.to_error()}, ensure_ascii=True, allow_nan=False)


@dataclass(frozen=True)
class Deadline:
    """A monotonic point in time by which a call must be finished."""

    at: float

    @classmethod
    def after(cls, seconds: float) -> Deadline:
        return cls(at=time.monotonic() + seconds)

    def remaining(self) -> float:
        return self.at - time.monotonic()

    def expired(self) -> bool:
        return self.remaining() <= 0.0

    def check(self, *, op_id: str | None = None, op: str | None = None) -> None:
        """Raise `op_failed`/`rpc_timeout` once the deadline has passed."""
        if self.expired():
            raise op_failed(REASON_RPC_TIMEOUT, op_id=op_id, op=op)
