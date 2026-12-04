"""Strict argument parsing for the RPC methods: unknown fields rejected, types and bounds checked.
Every failure is `invalid_plan` with a stable `{path, code}` issue and never echoes the value."""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from typing import Any

from . import protocol
from ._ops import fingerprint

_DOC_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
MAX_OBJECT_NAME = 120


def invalid(path: str, code: str) -> protocol.AddonError:
    return protocol.AddonError(
        protocol.CODE_INVALID_PLAN, {"issues": [{"path": path, "code": code}]}
    )


def check_keys(
    params: dict[str, Any], required: Sequence[str], optional: Sequence[str] = ()
) -> None:
    """Reject unknown fields and demand the required ones."""
    for key in params:
        if key not in required and key not in optional:
            raise invalid(f"$.{key}", "unknown_field")
    for key in required:
        if key not in params:
            raise invalid(f"$.{key}", "missing_field")


def doc_name(params: dict[str, Any], key: str = "document") -> str:
    value = params.get(key)
    if not isinstance(value, str):
        raise invalid(f"$.{key}", "wrong_type")
    if not _DOC_NAME.match(value):
        raise invalid(f"$.{key}", "bad_value")
    return value


def object_name(params: dict[str, Any], key: str) -> str:
    value = params.get(key)
    if not isinstance(value, str):
        raise invalid(f"$.{key}", "wrong_type")
    if not 1 <= len(value) <= MAX_OBJECT_NAME:
        raise invalid(f"$.{key}", "bad_value")
    return value


def string(params: dict[str, Any], key: str, max_len: int = 512) -> str:
    value = params.get(key)
    if not isinstance(value, str):
        raise invalid(f"$.{key}", "wrong_type")
    if len(value) > max_len:
        raise invalid(f"$.{key}", "string_too_long")
    return value


def integer(
    params: dict[str, Any], key: str, low: int, high: int, default: int | None = None
) -> int:
    value = params.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise invalid(f"$.{key}", "wrong_type" if key in params else "missing_field")
    if not low <= value <= high:
        raise invalid(f"$.{key}", "out_of_range")
    return value


def number(params: dict[str, Any], key: str, low: float, high: float, default: float) -> float:
    value = params.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise invalid(f"$.{key}", "wrong_type")
    if not math.isfinite(value):
        raise invalid(f"$.{key}", "not_finite")
    if not low <= value <= high:
        raise invalid(f"$.{key}", "out_of_range")
    return float(value)


def boolean(params: dict[str, Any], key: str, default: bool) -> bool:
    value = params.get(key, default)
    if not isinstance(value, bool):
        raise invalid(f"$.{key}", "wrong_type")
    return value


def choice(
    params: dict[str, Any], key: str, options: Sequence[str], default: str | None = None
) -> str:
    value = params.get(key, default)
    if not isinstance(value, str):
        raise invalid(f"$.{key}", "wrong_type" if key in params else "missing_field")
    if value not in options:
        raise invalid(f"$.{key}", "bad_value")
    return value


def fingerprint_value(params: dict[str, Any], key: str) -> str:
    value = params.get(key)
    if not isinstance(value, str):
        raise invalid(f"$.{key}", "wrong_type")
    if not fingerprint.is_fingerprint(value):
        raise invalid(f"$.{key}", "bad_value")
    return value


def string_list(
    params: dict[str, Any], key: str, low: int, high: int, *, unique: bool = False
) -> list[str]:
    value = params.get(key)
    if not isinstance(value, list):
        raise invalid(f"$.{key}", "wrong_type")
    if not low <= len(value) <= high:
        raise invalid(f"$.{key}", "too_many_items")
    for index, item in enumerate(value):
        if not isinstance(item, str) or not 1 <= len(item) <= MAX_OBJECT_NAME:
            raise invalid(f"$.{key}[{index}]", "bad_value")
    if unique and len(set(value)) != len(value):
        raise invalid(f"$.{key}", "duplicate_id")
    return list(value)
