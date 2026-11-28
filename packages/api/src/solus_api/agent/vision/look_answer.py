"""SOLUSDEV-330 P7-05 — a vision model's answer to a look, read into the one closed shape
(P7 spec 1.5; CLAUDE.md §7: model output is untrusted).

`parse_look_answer` answers `(LookAnswer, None)` for a clean answer, `(None, reason)` when the
answer is unreadable, and `(LookAnswer with no concern, "ungrounded")` when the concern's words
state a number the look's own numbers do not hold. It never raises and never retries: an answer
outside the shape is unreadable once. The reason is a fixed word for the caller's log line, never
a byte of the answer.

The answer can never pick a severity, a tool, a part id, a session or a team: the shape has two
keys (`sees`, `concern`), a concern names one label the block offered (`P1`..`P8`), and anything
else, an extra key included, is unreadable.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Collection, Mapping
from typing import Any, Final

from pydantic import ValidationError

from solus_api.agent.finding_narration import grounded_numbers
from solus_api.livebench.looks.look_types import LOOK_ANSWER_MAX_BYTES, LookAnswer, LookConcern

#: Markup, links and escapes: a text holding one is unreadable (never rendered, never followed).
LOOK_UNSAFE: Final = re.compile(r"[<>\[\]{}\\]|https?://|www\.", re.I)
#: Unicode categories that each become one space: control (line breaks and tabs included),
#: format (bidi overrides, zero-width joiners, the BOM), line and paragraph separators.
_LA_UNSEEN: Final = frozenset({"Cc", "Cf", "Zl", "Zp"})
_LA_RUNS: Final = re.compile(r" {2,}")
#: One leading fence (```` ``` ```` or ```` ```json ````) and one trailing fence, the whole text.
_LA_FENCE: Final = re.compile(r"```(?:json)?[ \t]*\n?(.*?)\n?[ \t]*```", re.S)

type _LaRead = tuple[LookAnswer | None, str | None]


def _la_unfenced(text: str) -> str:
    """The text with one surrounding code fence stripped, and nothing else."""
    stripped = text.strip()
    fenced = _LA_FENCE.fullmatch(stripped)
    return fenced.group(1) if fenced else stripped


def _la_decoded(text: str) -> object:
    """The JSON value of `text`, or None when it is not JSON (deep nesting included)."""
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return None


def _la_validated(value: object) -> LookAnswer | None:
    """`value` as the closed shape, or None (an extra key, a list, a wrong type)."""
    if not isinstance(value, dict):
        return None
    try:
        return LookAnswer.model_validate(value)
    except ValidationError:
        return None


def _la_clean(text: str) -> str:
    """Each `_LA_UNSEEN` character to one space, runs of spaces collapsed, trimmed: one line
    read as written (a lone surrogate never gets here: the shape refuses it)."""
    spaced = "".join(" " if unicodedata.category(ch) in _LA_UNSEEN else ch for ch in text)
    return _LA_RUNS.sub(" ", spaced).strip()


def _la_cleaned(answer: LookAnswer) -> LookAnswer | str:
    """The answer with both texts cleaned, or the reason word it is unreadable."""
    sees = _la_clean(answer.sees)
    what = _la_clean(answer.concern.what) if answer.concern is not None else None
    texts = [sees] if what is None else [sees, what]
    if any(not text for text in texts):
        return "empty"
    if any(LOOK_UNSAFE.search(text) for text in texts):
        return "unsafe"
    concern = None
    if answer.concern is not None and what is not None:
        concern = LookConcern(part=answer.concern.part, what=what)
    return LookAnswer(sees=sees, concern=concern)


def _la_read(text: str) -> LookAnswer | str:
    """The answer read and cleaned, or the reason word it is unreadable."""
    if len(text.encode("utf-8", "replace")) > LOOK_ANSWER_MAX_BYTES:
        return "too_long"
    decoded = _la_decoded(_la_unfenced(text))
    if decoded is None:
        return "json"
    answer = _la_validated(decoded)
    return "schema" if answer is None else _la_cleaned(answer)


def parse_look_answer(
    text: str, *, offered: Collection[str], grounds: Mapping[str, Any]
) -> _LaRead:
    """The model's `text` as a `LookAnswer`, or None and the reason word (module docstring).
    `offered`: the labels the block named; `grounds`: the look's numbers, in the shape
    `finding_narration.grounded_numbers` reads (`findings`, `envelopes`)."""
    try:
        read = _la_read(text)
    except Exception:  # noqa: BLE001 — an answer is never allowed to raise
        return None, "failed"
    if isinstance(read, str):
        return None, read
    concern = read.concern
    if concern is None:
        return read, None
    if concern.part not in offered:
        return None, "label"
    if not grounded_numbers(concern.what, grounds):
        return LookAnswer(sees=read.sees, concern=None), "ungrounded"
    return read, None
