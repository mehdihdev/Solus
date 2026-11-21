"""SOLUSDEV-326 — SOL's thought summary, streamed as `thinking` frames.

The provider adapters yield `Thinking` pieces (orchestration/providers.py) only on SOL's answer
rounds. A piece is model output, untrusted (CLAUDE.md §7), and a delta can end in the middle of a
word — or of a credential the model is quoting from synced content. `redact_text` judges whole
whitespace-split tokens and `label: value` assignments, so masking each delta on its own would let
the two halves of a key — or a label and its value — pass. `ThinkingRelay` therefore holds text back
until a sentence or line ends, never cuts inside a secret value still arriving (a label without
its value, an unclosed quote, a block scalar or a continued command not yet over:
`pending_secret_start`), masks each release WHOLE, then cuts the masked text into frames of at
most `THINKING_CHUNK_CAP` at whitespace, and stops for the turn at `THINKING_TURN_CAP`. One relay
spans every round of a turn, so the cap is the turn's, not the round's. Nothing on the server
reads a frame back.
"""

from __future__ import annotations

import re
from typing import Final

from solus_api.agent.stream import (
    THINKING_CHUNK_CAP,
    THINKING_TURN_CAP,
    AgentEvent,
    AgentEventType,
)
from solus_api.agent.tools.untrusted import (
    REDACTED,
    Pending,
    pending_secret_start,
    redact_text,
)

#: Held text is released once it reaches this many characters AND ends a sentence or line.
_RELEASE_AT: Final = 60
#: Past this many held characters with no sentence end, release through the last whitespace.
_FORCE_AT: Final = 600
#: A sentence end ('. ', '? ', '! ') or a line end: a safe place to cut, outside any token.
_BOUNDARY: Final = re.compile(r"[.?!]\s|\n")
_WHITESPACE: Final = re.compile(r"\s")
#: Past this many characters held inside one still-open secret value, the text before the value
#: goes out with the mask, the raw value is dropped, and `_Masking` drops the rest of it.
_PENDING_MAX: Final = 1200
_WORD_CHAR: Final = re.compile(r"[A-Za-z0-9_-]")
#: A URL up to its authority's end: `scheme://` and the run of characters before a `/` or a blank.
_URL_RUN: Final = re.compile(r"[A-Za-z][A-Za-z0-9+.-]{0,31}+://[^\s/]*+")


def _last_cut(text: str, pattern: re.Pattern[str]) -> int:
    """The index just past the last `pattern` match in `text`, or 0 when there is none."""
    ends = [match.end() for match in pattern.finditer(text)]
    return ends[-1] if ends else 0


def _forced_cut(text: str) -> int:
    """Where to release text that has no sentence end: past the last whitespace, else at the last
    character outside a word (so a key such as `"pass|word"` is never split), else (one huge word)
    all of it once it passes the hold bound."""
    if cut := _last_cut(text, _WHITESPACE):
        return cut
    # never at `:`, `/` or `@` (a `scheme://user:secret@host` cut there leaves the secret bare), nor
    # inside a URL's authority (its userinfo may hold any other character)
    breaks = [i for i, ch in enumerate(text) if not _WORD_CHAR.match(ch) and ch not in ":/@"]
    if not breaks:
        return len(text) if len(text) > _PENDING_MAX else 0
    cut = breaks[-1]
    inside = [m.start() for m in _URL_RUN.finditer(text) if m.start() < cut <= m.end()]
    return inside[0] if inside else cut


def _label_safe(text: str, cut: int) -> int:
    """`cut` moved back before any secret value that would end the released text without all of
    it, so the label waits for the value and both reach `redact_text` together."""
    pending = pending_secret_start(text[:cut]) if cut else None
    return cut if pending is None else pending.start


def _pieces(text: str, size: int) -> list[str]:
    """`text` cut into pieces of at most `size`, each cut at whitespace where there is any."""
    pieces: list[str] = []
    while len(text) > size:
        cut = _last_cut(text[:size], _WHITESPACE) or size
        pieces.append(text[:cut])
        text = text[cut:]
    return [*pieces, text] if text else pieces


class _Masking:
    """A secret value the relay had to release before it ended: its raw text was dropped and the
    mask shown, and every later piece is dropped up to where THAT form ends: a `word` at its next
    blank, a `line` at a newline no backslash continues, a `block` at a non-blank line indented no
    deeper than its key. `skip` returns what follows (None while the value goes on)."""

    def __init__(self, kind: str, indent: int, tail: str) -> None:
        self._kind, self._indent, self._prev = kind, indent, tail[-2:]
        self._col = 0  # a block: the indentation of the line being read
        self._seen = False  # a word: its first character has been dropped
        self._in_line = kind == "block"  # a block: still inside a line that is dropped

    def skip(self, text: str) -> str | None:
        for i, ch in enumerate(text):
            if self._ends(ch):
                return " " * self._col + text[i:]
        return None

    def _ends(self, ch: str) -> bool:
        if self._kind == "word":
            ended = ch in "\r\n" or (ch in " \t" and self._seen)
            self._seen = self._seen or not ch.isspace()
            return ended
        if self._kind == "line":
            ended = ch == "\n" and self._prev[-1:] != "\\" and self._prev != "\\\r"
            self._prev = (self._prev + ch)[-2:]
            return ended
        return self._block_ends(ch)

    def _block_ends(self, ch: str) -> bool:
        if self._in_line:
            self._in_line, self._col = ch != "\n", 0
        elif ch in " \t":
            self._col += 1
        elif ch == "\n":
            self._col = 0
        elif ch != "\r":
            self._in_line = self._col > self._indent
            return not self._in_line
        return False


class ThinkingRelay:
    """One turn's thought summary, as masked and bounded `thinking` frames. `feed` each piece as
    it arrives; `flush` when the model starts answering, and at the end of each round."""

    def __init__(self) -> None:
        self._held = ""
        self._masking: _Masking | None = None
        #: Characters this turn has streamed (after masking).
        self.used = 0

    @property
    def spent(self) -> bool:
        return self.used >= THINKING_TURN_CAP

    def feed(self, text: str) -> list[AgentEvent]:
        if self.spent:
            return []
        if self._masking is not None:
            rest = self._masking.skip(text)
            if rest is None:
                return []
            self._masking, text = None, rest
        self._held += text
        cut = _last_cut(self._held, _BOUNDARY) if len(self._held) >= _RELEASE_AT else 0
        if not cut and len(self._held) > _FORCE_AT:
            cut = _forced_cut(self._held)
        cut = _label_safe(self._held, cut)
        pending = pending_secret_start(self._held)
        if pending is None and not cut and len(self._held) > _PENDING_MAX:
            pending = self._open_url()  # a URL authority the forced cut cannot split
        if pending is None:
            return self._release(cut)
        if len(self._held) - pending.start > _PENDING_MAX:
            return self._release_masked(pending)
        return self._release(min(cut, pending.start))

    def _open_url(self) -> Pending | None:
        """Held text that is one `scheme://...` run with no blank or `/` yet: its userinfo may be
        a secret, so it counts as a secret value of the `word` form (the scheme shows, the rest
        is masked and dropped up to the next blank)."""
        match = _URL_RUN.match(self._held)
        return Pending(0, self._held.index("://") + 3, "word") if match else None

    def flush(self) -> list[AgentEvent]:
        self._masking = None
        return self._release(len(self._held))

    def discard(self) -> None:
        """Drop text held back and never sent (a refused round that is asked again)."""
        self._held, self._masking = "", None

    def _release(self, cut: int) -> list[AgentEvent]:
        released, self._held = self._held[:cut], self._held[cut:]
        return self._emit(released)

    def _release_masked(self, pending: Pending) -> list[AgentEvent]:
        """The held text goes out up to the secret value, which has outgrown the hold: the mask
        stands for it, its raw text is dropped, and `_Masking` drops the rest as it arrives."""
        shown = self._held[: pending.value]
        self._masking = _Masking(pending.kind, pending.indent, self._held)
        self._held = ""
        return self._emit(shown, REDACTED)

    def _emit(self, released: str, mask: str = "") -> list[AgentEvent]:
        events: list[AgentEvent] = []
        # Masked whole BEFORE it is cut into frames, so no frame boundary splits what redaction
        # judges together; each frame then fits the cap without being cut again.
        for piece in _pieces(redact_text(released) + mask, THINKING_CHUNK_CAP):
            text = piece[: THINKING_TURN_CAP - self.used]
            if not text:
                self._held = ""
                break
            self.used += len(text)
            events.append(AgentEvent(type=AgentEventType.THINKING, data={"text": text}))
        return events
