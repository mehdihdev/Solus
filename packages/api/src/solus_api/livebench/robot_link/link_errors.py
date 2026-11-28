"""SOLUSDEV-330 P10 — a link row's `error` as one fixed sentence (spec 1.10, 1.19; K23).

`LINK_ERROR_SENTENCES` equals the desktop's `LINK_ERRORS` character for character (a test reads
both); the app shows a row's `error` only when it is one of them. `link_error_sentence` maps an
internal end or decoder word to its sentence before it reaches a row: the laptop's own close and
the robot's clean goodbye read None, a word with no sentence of its own the generic one, never
the word itself.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

_LE_TOO_MUCH: Final = "The robot computer sent more than agreed."
_LE_STOPPED: Final = "The robot computer's streamer stopped."
_LE_LOST: Final = "The link to the robot computer was lost."
_LE_NOT_SET_UP: Final = "Live Bench streaming is not set up on this computer."
_LE_UNCONFINED: Final = "The decoder for this computer's topics could not be confined."
_LE_HELPER: Final = "The Solus helper is not installed on the robot computer yet."
LINK_ERROR_SENTENCES: Final = (
    _LE_TOO_MUCH,
    _LE_STOPPED,
    _LE_LOST,
    _LE_NOT_SET_UP,
    _LE_UNCONFINED,
    "Solus only listens to this device: its driver tried to send.",
    "Another program is talking on this bus on the robot computer: stop it there first.",
    _LE_HELPER,
)
LINK_ERROR_GENERIC: Final = _LE_LOST
_LE_QUIET: Final = frozenset({"closed", "bye"})
_LE_WORDS: Final[Mapping[str, str]] = {
    "over_budget": _LE_TOO_MUCH,
    "eof": _LE_LOST, "heartbeat": _LE_LOST, "timeout": _LE_LOST, "write_failed": _LE_LOST,
    "robot_error": _LE_STOPPED, "protocol": _LE_STOPPED, "counter_exhausted": _LE_STOPPED,
    "streamer_mismatch": _LE_STOPPED,
    "decoder_unconfined": _LE_UNCONFINED,
    "streamer_missing": _LE_NOT_SET_UP,
    "agent_missing": _LE_HELPER,
}  # fmt: skip


def link_error_sentence(word: str | None) -> str | None:
    """The fixed sentence a link row says for `word`; None for no end or a clean one."""
    if word is None or word in _LE_QUIET:
        return None
    if word in LINK_ERROR_SENTENCES:
        return word
    return _LE_WORDS.get(word, LINK_ERROR_GENERIC)
