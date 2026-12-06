"""Stable digests (docs/api/freecad-development.md section 9).

A fingerprint is a SHA-256 of canonical JSON, shown as four 16-hex chunks joined by `:` so it
survives ingress redaction. Two kinds: of a plan's normalised form (shown on the card, audit
only) and of a document state description (the `stale_plan` guard). The state digest reads ONLY the
documented keys, so anything incidental (visibility, camera, file path, modified flag, timestamps)
can never make a preview stale.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping
from typing import Any

from .models import DesignPlan

PLAN_FLOAT_DIGITS = 6
PLACEMENT_DIGITS = 4
SHAPE_DIGITS = 3
STATE_VERSION = 1
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_FINGERPRINT = re.compile(r"^[0-9a-f]{16}(:[0-9a-f]{16}){3}$")


def canonical_json(value: Any) -> str:
    """Sorted keys, no whitespace, ASCII only, NaN/Infinity refused (ValueError)."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    )


def format_digest(hexdigest: str) -> str:
    if not _HEX64.match(hexdigest):
        raise ValueError("a SHA-256 hex digest is 64 lowercase hex characters")
    return ":".join(hexdigest[i : i + 16] for i in range(0, 64, 16))


def is_fingerprint(value: object) -> bool:
    return isinstance(value, str) and _FINGERPRINT.match(value) is not None


def _digest(value: Any) -> str:
    return format_digest(hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest())


def _round(value: float, digits: int) -> float:
    return round(value, digits) + 0.0  # -0.0 -> 0.0


def _round_floats(value: Any, digits: int) -> Any:
    if isinstance(value, dict):
        return {key: _round_floats(item, digits) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_round_floats(item, digits) for item in value]
    if isinstance(value, float):
        return _round(value, digits)
    return value


def plan_fingerprint(plan: DesignPlan) -> str:
    """Digest of the plan's normalised form: every default materialised, floats rounded to 6 dp."""
    return _digest(_round_floats(plan.to_dict(), PLAN_FLOAT_DIGITS))


# --- document state ------------------------------------------------------------------------


def _number(value: Any, digits: int, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{what} must be a finite number")
    return _round(float(value), digits)


def _numbers(value: Any, count: int, digits: int, what: str) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != count:
        raise ValueError(f"{what} must be {count} numbers")
    return [_number(item, digits, what) for item in value]


def _count(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{what} must be a non-negative integer")
    return value


def _string(value: Any, what: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{what} must be a string")
    return value


def _shape(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError("shape must be an object or null")
    return {
        "volume_mm3": _number(value.get("volume_mm3"), SHAPE_DIGITS, "volume_mm3"),
        "bbox_mm": _numbers(value.get("bbox_mm"), 6, SHAPE_DIGITS, "bbox_mm"),
        "faces": _count(value.get("faces"), "faces"),
        "edges": _count(value.get("edges"), "edges"),
    }


def _state_object(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError("an object entry must be an object")
    return {
        "name": _string(value.get("name"), "name"),
        "type_id": _string(value.get("type_id"), "type_id"),
        "label": _string(value.get("label"), "label"),
        "placement": _numbers(value.get("placement"), 7, PLACEMENT_DIGITS, "placement"),
        "shape": _shape(value.get("shape")),
    }


def state_fingerprint(state: Mapping[str, Any]) -> str:
    """Digest of a document state description (`{v, name, objects:[...]}`); extra keys ignored."""
    if not isinstance(state, Mapping) or state.get("v") != STATE_VERSION:
        raise ValueError("state description must be an object with v == 1")
    objects = state.get("objects")
    if not isinstance(objects, (list, tuple)):
        raise ValueError("objects must be a list")
    entries = sorted((_state_object(item) for item in objects), key=lambda item: item["name"])
    names = [entry["name"] for entry in entries]
    if len(set(names)) != len(names):
        raise ValueError("object names must be unique")
    return _digest(
        {"v": STATE_VERSION, "name": _string(state.get("name"), "name"), "objects": entries}
    )
