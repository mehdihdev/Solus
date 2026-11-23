"""SOLUSDEV-326 P7-T12 — per-turn content pins for `machine.write_file`.

A tool that composes a file (`hardware.calibration_file`) pins its path and sha256 for the turn;
`machine.write_file` then refuses other text for that path and says on its card that the text is
exactly what Solus composed. Pins are bounded and forgotten oldest-first.
"""

from __future__ import annotations

import posixpath
import uuid
from collections import OrderedDict
from typing import Final

from solus_api.agent.turn_context import current_turn_id

MAX_TURNS_PINNED: Final = 1024
MAX_PATHS_PER_TURN: Final = 8
_PINS: Final[OrderedDict[uuid.UUID, OrderedDict[str, str]]] = OrderedDict()


def _norm(path: str) -> str:
    """One spelling per path: `./a//b/../b` and `a/b` are the same pin."""
    return posixpath.normpath(path)


def pin_content(turn: uuid.UUID, path: str, sha256: str) -> None:
    path = _norm(path)
    paths = _PINS.setdefault(turn, OrderedDict())
    paths[path] = sha256
    paths.move_to_end(path)
    while len(paths) > MAX_PATHS_PER_TURN:
        paths.popitem(last=False)
    _PINS.move_to_end(turn)
    while len(_PINS) > MAX_TURNS_PINNED:
        _PINS.popitem(last=False)


def pinned_sha256(path: str) -> str | None:
    """The sha256 the running turn pinned for `path`, or None."""
    turn = current_turn_id()
    paths = None if turn is None else _PINS.get(turn)
    return None if paths is None else paths.get(_norm(path))
