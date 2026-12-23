"""Validated primitives shared by the owned schematic development tools."""

import hashlib
import math
import re
from dataclasses import dataclass
from typing import Any

MAX_SCHEMATIC_BYTES = 8 * 1024 * 1024


class DevelopmentError(Exception):
    """A safe stable reason, without paths or design contents."""

    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason
        #: Which of the caller's own arguments it was, already validated (`J1.3 to R1.2`).
        self.detail = detail
        super().__init__(reason)


def fingerprint(data: bytes) -> str:
    digest = hashlib.sha256(data).hexdigest()
    return ":".join(digest[index : index + 16] for index in range(0, 64, 16))


#: What a caller expects when the project has no board file yet: the fingerprint of nothing.
NO_BOARD_FINGERPRINT = "e3b0c44298fc1c14:9afbf4c8996fb924:27ae41e4649b934c:a495991b7852b855"


def validate_fingerprint(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{16}(?::[a-f0-9]{16}){3}", value):
        raise DevelopmentError("stale_plan")
    return value


def _relative_design_path(value: Any, suffixes: tuple[str, ...]) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 512
        or "\\" in value
        or ":" in value
        or any(ord(c) < 32 for c in value)
        or any(part in ("", ".", "..") for part in value.split("/"))
        or not value.endswith(suffixes)
    ):
        raise DevelopmentError("path_escapes_workspace")
    return value


def schematic_path(value: Any) -> str:
    return _relative_design_path(value, (".kicad_sch",))


def board_path(value: Any) -> str:
    return _relative_design_path(value, (".kicad_pcb",))


def project_path(value: Any) -> str:
    """A workspace-relative `.kicad_pro` path, read only (never a publication target)."""
    return _relative_design_path(value, (".kicad_pro",))


def design_path(value: Any) -> str:
    """A workspace-relative sheet or board path (the shared file-publication boundary)."""
    return _relative_design_path(value, (".kicad_sch", ".kicad_pcb"))


@dataclass(frozen=True)
class Point:
    x_mm: float
    y_mm: float

    @classmethod
    def from_dict(cls, value: Any) -> "Point":
        result = cls.from_saved(value)
        if any(abs(number - round(number, 4)) > 1e-9 for number in (result.x_mm, result.y_mm)):
            raise DevelopmentError("invalid_geometry")
        return result

    @classmethod
    def from_saved(cls, value: Any) -> "Point":
        if not isinstance(value, dict) or set(value) != {"x_mm", "y_mm"}:
            raise DevelopmentError("invalid_geometry")
        for number in value.values():
            if (
                isinstance(number, bool)
                or not isinstance(number, int | float)
                or not math.isfinite(number)
                or not 0 <= number <= 1000
            ):
                raise DevelopmentError("invalid_geometry")
        return cls(float(value["x_mm"]), float(value["y_mm"]))
