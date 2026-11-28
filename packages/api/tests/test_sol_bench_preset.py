"""SOLUSDEV-330 P5-18: the stopped notice's preset words, in their own module (P5 spec 1.16).

`_bnp_plain` and `_bnp_at` are P4-18's helpers moved out of `sol_bench_notice`; `_bnp_preset`
gains `cameras`, the count of the reader's camera devices, said after the parts. Pure functions:
no database, no model.
"""

from __future__ import annotations

from typing import Any

import pytest
from solus_api.livebench.runs.write_up_plan import GUIDE_LINES
from solus_api.routers.sol_bench_preset import _bnp_at, _bnp_plain, _bnp_preset

_TSBP_SAVED = "Session saved. I wrote this from what the session had: {parts}."
_TSBP_COMPARED = "There is an earlier session, so I compared them."
_TSBP_CHIP = "Open the session from its chip to see the timeline."


def _tsbp_shown(*, compared: bool = False) -> dict[str, Any]:
    """A reader's write-up with one what_happened line, one timed finding, a Guide line each."""
    line: dict[str, Any] = {
        "text": "elbow: 2 signals recorded.",
        "fact_ids": ["f1"],
        "from_ms": None,
    }
    found: dict[str, Any] = {"text": "elbow runs warm", "fact_ids": ["f2"], "from_ms": 5_000}
    guide: dict[str, Any] = {"text": GUIDE_LINES["what_happened"], "fact_ids": [], "from_ms": None}
    blocks: dict[str, Any] = dict.fromkeys(GUIDE_LINES)
    blocks.update(what_happened=[line, guide], findings=[found])
    blocks["comparison"] = (
        [{"text": "x", "fact_ids": ["f3"], "from_ms": None}] if compared else None
    )
    return {"blocks": blocks}


def test_plain_escapes_every_markdown_character_and_keeps_one_line() -> None:
    plain = _bnp_plain("a\\b`c*d_e[f]g(h)i<j>k#l|m~n\nnext")

    assert plain == r"a\\b\`c\*d\_e\[f\]g\(h\)i\<j\>k\#l\|m\~n next"


def test_plain_cuts_a_line_at_three_hundred_characters() -> None:
    assert _bnp_plain("x" * 400) == "x" * 300


@pytest.mark.parametrize(
    ("ms", "words"),
    [
        (125_380, "02:05.3 · "),
        (0, "00:00.0 · "),
        (-1, "before the recording · "),
        (None, ""),
    ],
)
def test_at_words_a_findings_time(ms: int | None, words: str) -> None:
    assert _bnp_at(ms) == words


@pytest.mark.parametrize(
    ("cameras", "parts_words"),
    [(0, "3 parts"), (1, "3 parts, 1 camera"), (2, "3 parts, 2 cameras")],
)
def test_preset_says_the_cameras_after_the_parts(cameras: int, parts_words: str) -> None:
    answer = _bnp_preset(_tsbp_shown(), 3, guide=False, cameras=cameras)

    first = answer.text.split("\n\n")[0]
    assert first == _TSBP_SAVED.format(parts=parts_words)
    assert answer.citations == () and answer.sources == ("session",)


def test_preset_defaults_to_no_cameras_and_keeps_one_part_singular() -> None:
    answer = _bnp_preset(_tsbp_shown(), 1, guide=False)

    assert answer.text.split("\n\n")[0] == _TSBP_SAVED.format(parts="1 part")


def test_preset_leaves_the_rest_of_its_words_as_they_were() -> None:
    shown = _tsbp_shown(compared=True)

    expert = _bnp_preset(shown, 2, guide=False, cameras=2).text
    guide = _bnp_preset(shown, 2, guide=True, cameras=2).text

    body = ["elbow: 2 signals recorded.", "00:05.0 · elbow runs warm", _TSBP_COMPARED]
    saved = _TSBP_SAVED.format(parts="2 parts, 2 cameras")
    assert expert == "\n\n".join([saved, *body])
    assert guide == "\n\n".join(
        [saved, body[0], GUIDE_LINES["what_happened"], *body[1:], _TSBP_CHIP]
    )
