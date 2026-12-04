"""Shared plumbing for the board tools: the installed footprint seam and guarded reads."""

import re
from collections.abc import Iterable

from solus.development.board_structural import require_current_format
from solus.development.commit import read_board
from solus.development.common import workspace
from solus.development.footprint_library import FootprintResolver, installed_footprint_root
from solus.development.models import (
    DevelopmentError,
    board_path,
    fingerprint,
    validate_fingerprint,
)


def footprint_resolver() -> FootprintResolver:
    """The installed-library resolver; the tests replace this seam."""
    return FootprintResolver(installed_footprint_root())


def original_board(path: object, expected_fingerprint: object) -> tuple[str, bytes]:
    """The validated board path and its bytes, which must match the caller's fingerprint."""
    relative = board_path(path)
    validate_fingerprint(expected_fingerprint)
    data = read_board(workspace(), relative)
    if fingerprint(data) != expected_fingerprint:
        raise DevelopmentError("stale_plan")
    require_current_format(data)
    return relative, data


def free_references(prefix: str, taken: Iterable[str], count: int) -> list[str]:
    """The next `count` unused references `<prefix><n>`, counting up from 1."""
    used = set(taken)
    found: list[str] = []
    number = 1
    while len(found) < count:
        candidate = f"{prefix}{number}"
        if candidate not in used:
            found.append(candidate)
        number += 1
    return found


def natural_key(reference: str) -> tuple[str, int, str]:
    match = re.fullmatch(r"([A-Za-z_]*)(\d*)(.*)", reference)
    prefix, digits, rest = match.groups() if match else (reference, "", "")
    return (prefix, int(digits) if digits else 0, rest)
