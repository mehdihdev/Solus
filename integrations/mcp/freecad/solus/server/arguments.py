"""Strict, stdlib-only argument validation for the ten tools.

Every tool rejects unknown fields; numbers are finite and in range; booleans are never numbers.
Failures are `invalid_plan` with one stable (path, code) issue and never echo the offending value.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any, Final

from solus_contracts.design.fingerprint import is_fingerprint
from solus_contracts.design.models import MAX_PATH, PlanValidationError
from solus_contracts.design.validate import check_workspace_path

from .errors import FreeCADToolError, invalid

MAX_INPUT_BYTES: Final = 128 * 1024
MAX_NAME: Final = 120
DOC_NAME: Final = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")


class Args:
    """One tool call's arguments: read each field once, then `finish()` rejects leftovers."""

    def __init__(self, data: Any) -> None:
        if not isinstance(data, Mapping):
            raise invalid("$", "wrong_type")
        self._data = dict(data)
        self._seen: set[str] = set()

    def _raw(self, key: str, *, required: bool) -> Any:
        self._seen.add(key)
        if key in self._data and self._data[key] is not None:
            return self._data[key]
        if required:
            raise invalid(f"$.{key}", "missing_field")
        return None

    def present(self, key: str) -> bool:
        return self._data.get(key) is not None

    def doc_name(self, key: str = "document") -> str:
        value = self._raw(key, required=True)
        if not isinstance(value, str):
            raise invalid(f"$.{key}", "wrong_type")
        if DOC_NAME.match(value) is None:
            raise invalid(f"$.{key}", "bad_value")
        return value

    def name(self, key: str) -> str:
        return self._name(self._raw(key, required=True), f"$.{key}")

    def optional_name(self, key: str) -> str | None:
        value = self._raw(key, required=False)
        return None if value is None else self._name(value, f"$.{key}")

    @staticmethod
    def _name(value: Any, path: str) -> str:
        if not isinstance(value, str):
            raise invalid(path, "wrong_type")
        if not 1 <= len(value) <= MAX_NAME:
            raise invalid(path, "out_of_range")
        if any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
            raise invalid(path, "bad_text")
        return value

    def names(self, key: str, low: int, high: int, *, unique: bool, required: bool) -> list[str]:
        value = self._raw(key, required=required)
        if value is None:
            return []
        if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
            raise invalid(f"$.{key}", "wrong_type")
        if not low <= len(value) <= high:
            raise invalid(f"$.{key}", "out_of_range")
        items = [self._name(item, f"$.{key}[{i}]") for i, item in enumerate(value)]
        if unique and len(set(items)) != len(items):
            raise invalid(f"$.{key}", "duplicate_id")
        return items

    def integer(self, key: str, low: int, high: int, default: int) -> int:
        value = self._raw(key, required=False)
        if value is None:
            return default
        if isinstance(value, bool) or not isinstance(value, int):
            raise invalid(f"$.{key}", "wrong_type")
        if not low <= value <= high:
            raise invalid(f"$.{key}", "out_of_range")
        return value

    def number(self, key: str, low: float, high: float, default: float) -> float:
        value = self._raw(key, required=False)
        if value is None:
            return default
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise invalid(f"$.{key}", "wrong_type")
        try:
            number = float(value)
        except OverflowError:
            raise invalid(f"$.{key}", "not_finite") from None
        if not math.isfinite(number):
            raise invalid(f"$.{key}", "not_finite")
        if not low <= number <= high:
            raise invalid(f"$.{key}", "out_of_range")
        return number + 0.0

    def boolean(self, key: str, default: bool) -> bool:
        value = self._raw(key, required=False)
        if value is None:
            return default
        if not isinstance(value, bool):
            raise invalid(f"$.{key}", "wrong_type")
        return value

    def enum(self, key: str, choices: Sequence[str], default: str | None = None) -> str:
        value = self._raw(key, required=default is None)
        if value is None:
            assert default is not None
            return default
        if not isinstance(value, str):
            raise invalid(f"$.{key}", "wrong_type")
        if value not in choices:
            raise invalid(f"$.{key}", "bad_value")
        return value

    def fingerprint(self, key: str, *, required: bool) -> str | None:
        value = self._raw(key, required=required)
        if value is None:
            return None
        if not isinstance(value, str):
            raise invalid(f"$.{key}", "wrong_type")
        if not is_fingerprint(value):
            raise invalid(f"$.{key}", "bad_value")
        return value

    def path(self, key: str, suffixes: Sequence[str] = (), *, required: bool = False) -> str | None:
        """A workspace-relative path. Shape violations are `path_outside_workspace`; a wrong
        extension is an ordinary argument error."""
        value = self._raw(key, required=required)
        if value is None:
            return None
        if not isinstance(value, str):
            raise invalid(f"$.{key}", "wrong_type")
        if len(value) > MAX_PATH:
            raise invalid(f"$.{key}", "string_too_long")
        try:
            check_workspace_path(value, f"$.{key}")
        except PlanValidationError:
            raise FreeCADToolError("path_outside_workspace") from None
        if suffixes and not value.lower().endswith(tuple(suffixes)):
            raise invalid(f"$.{key}", "bad_path")
        return value

    def raw_object(self, key: str) -> Any:
        return self._raw(key, required=True)

    def finish(self) -> None:
        for key in self._data:
            if key not in self._seen:
                raise invalid(f"$.{key}", "unknown_field")


def reject_non_finite(value: Any, path: str = "$") -> None:
    """Refuse NaN/Infinity anywhere in a JSON-like value (json.loads accepts them)."""
    if isinstance(value, float) and not math.isfinite(value):
        raise invalid(path, "not_finite")
    if isinstance(value, Mapping):
        for key, item in value.items():
            reject_non_finite(item, f"{path}.{key}" if len(path) < 48 else path)
    elif isinstance(value, list):
        for item in value:
            reject_non_finite(item, path)
