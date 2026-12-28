"""Validated numeric and identity inputs shared by the board tools."""

import math
import re
import uuid
from typing import Any

from solus.development.models import DevelopmentError

MAX_COORDINATE_MM = 1000.0
MAX_BATCH = 20
_REFERENCE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,31}")
_PAD_NUMBER = re.compile(r"[A-Za-z0-9_+\-.]{0,16}")


def coordinate(value: Any) -> float:
    """A finite board coordinate with at most 4 decimals, 0..1000 mm."""
    if (
        isinstance(value, bool)
        or not isinstance(value, int | float)
        or not math.isfinite(value)
        or not 0 <= value <= MAX_COORDINATE_MM
        or abs(value - round(value, 4)) > 1e-9
    ):
        raise DevelopmentError("invalid_geometry")
    return float(value)


def size_mm(value: Any, low: float, high: float) -> float:
    """A finite positive dimension in [low, high] with at most 4 decimals."""
    if (
        isinstance(value, bool)
        or not isinstance(value, int | float)
        or not math.isfinite(value)
        or not low <= value <= high
        or abs(value - round(value, 4)) > 1e-9
    ):
        raise DevelopmentError("invalid_geometry")
    return float(value)


def quarter_turn(value: Any) -> int:
    if type(value) is not int or value not in (0, 90, 180, 270):
        raise DevelopmentError("invalid_geometry")
    return value


def board_reference(value: Any) -> str:
    if not isinstance(value, str) or not _REFERENCE.fullmatch(value):
        raise DevelopmentError("unsupported_value")
    return value


def shown_reference(value: str) -> str:
    """A reference read from the board file, for a refusal's text: only one a caller could name."""
    return value if _REFERENCE.fullmatch(value) else "another part"


def pad_number(value: Any) -> str:
    if not isinstance(value, str) or not _PAD_NUMBER.fullmatch(value):
        raise DevelopmentError("unsupported_value")
    return value


def net_name(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 256
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
    ):
        raise DevelopmentError("unsupported_value")
    return value


def identity(value: Any) -> str:
    try:
        parsed = uuid.UUID(value) if isinstance(value, str) else None
    except ValueError:
        parsed = None
    if parsed is None or str(parsed) != value:
        raise DevelopmentError("unsupported_value")
    return str(parsed)


def batch(value: Any, maximum: int = MAX_BATCH) -> list[Any]:
    if not isinstance(value, list) or not 1 <= len(value) <= maximum:
        raise DevelopmentError("unsupported_value")
    return value


def exact_keys(
    value: Any, required: set[str], optional: frozenset[str] = frozenset()
) -> dict[str, Any]:
    if not isinstance(value, dict) or not required <= set(value) <= required | optional:
        raise DevelopmentError("unsupported_value")
    return value
