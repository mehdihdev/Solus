"""SOLUSDEV-330 P5-18: the stopped notice's preset words (P4 spec 1.18, P5 spec 1.16).

Moved out of `sol_bench_notice` (P4-18's `_bn_plain`, `_bn_at`, `_bn_preset`) so that file stays
under its cap. The first sentence names the parts and, when the reader's visible manifest has
camera devices, the cameras: "14 parts, 2 cameras". The same words in both modes; no model call.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from solus_api.agent.cards import single_line
from solus_api.agent.deterministic import DeterministicAnswer
from solus_api.livebench.runs.write_up_plan import GUIDE_LINES

_BN_LINE: Final = 300
_BN_MARKDOWN: Final = str.maketrans({sign: "\\" + sign for sign in "\\`*_[]()<>#|~"})
_BN_SAVED: Final = "Session saved. I wrote this from what the session had: {parts}."
_BN_COMPARED: Final = "There is an earlier session, so I compared them."
_BN_CHIP: Final = "Open the session from its chip to see the timeline."


def _bnp_plain(text: object) -> str:
    """A write-up line for the chat's markdown: one printable line, every markup sign escaped."""
    return single_line(text, _BN_LINE).translate(_BN_MARKDOWN)


def _bnp_at(ms: int | None) -> str:
    """A findings line's time, `mm:ss.d · `; nothing when it has none."""
    if ms is None or ms < 0:
        return "" if ms is None else "before the recording · "
    return f"{ms // 60_000:02d}:{ms // 1000 % 60:02d}.{ms // 100 % 10} · "


def _bnp_counted(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _bnp_preset(
    shown: Mapping[str, Any], parts: int, *, guide: bool, cameras: int = 0
) -> DeterministicAnswer:
    """The stopped notice's words (1.18); the stored Guide lines give way to the reader's mode."""
    kept = {
        block: [ln for ln in shown["blocks"][block] or [] if ln["fact_ids"] or ln["text"] != line]
        for block, line in GUIDE_LINES.items()
    }
    happened = [_bnp_plain(ln["text"]) for ln in kept["what_happened"][:3]]
    found = [_bnp_at(ln["from_ms"]) + _bnp_plain(ln["text"]) for ln in kept["findings"][:1]]
    counted = [_bnp_counted(parts, "part"), *([_bnp_counted(cameras, "camera")] if cameras else [])]
    said = [_BN_SAVED.format(parts=", ".join(counted))]
    said += [*happened, *([GUIDE_LINES["what_happened"]] if guide else []), *found]
    said += [_BN_COMPARED] if shown["blocks"]["comparison"] is not None else []
    text = "\n\n".join([*said, *([_BN_CHIP] if guide else [])])
    return DeterministicAnswer(text, citations=(), sources=("session",))
