"""SOLUSDEV-330 P10 review: a link row's `error` is one of the desktop's `LINK_ERRORS` sentences
(`livebench/robot_link/link_errors.py`; P10 spec 1.10, 1.19; K23).

The server maps every internal end or decoder word to its fixed sentence before it reaches a link
row; a word with no sentence of its own reads one generic sentence, never the raw word. The two
lists (this module's and the desktop's constants) are held equal here, read as text.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import get_args

import pytest
from solus_api.livebench.robot_link import link_errors as le
from solus_api.livebench.robot_link.link_control import LinkEndWord

_TLE_DESKTOP = (
    Path(__file__).resolve().parents[3]
    / "apps/desktop/src/renderer/src/features/bench/robotlink/robotLinkCopy.constants.ts"
)
LOST = "The link to the robot computer was lost."
STOPPED = "The robot computer's streamer stopped."
TOO_MUCH = "The robot computer sent more than agreed."
UNCONFINED = "The decoder for this computer's topics could not be confined."


def _tle_desktop_sentences() -> list[str]:
    text = _TLE_DESKTOP.read_text(encoding="utf-8")
    body = re.search(r"export const LINK_ERRORS = \[\n(.*?)\n\] as const", text, re.S)
    assert body is not None, "LINK_ERRORS is no longer a literal array in the desktop constants"
    lines = [line.strip().rstrip(",") for line in body.group(1).splitlines() if line.strip()]
    return [ast.literal_eval(line) for line in lines]


def test_the_servers_sentences_are_the_desktops_link_errors_character_for_character() -> None:
    assert list(le.LINK_ERROR_SENTENCES) == _tle_desktop_sentences()


def test_the_generic_sentence_is_one_the_desktop_shows() -> None:
    assert le.LINK_ERROR_GENERIC in le.LINK_ERROR_SENTENCES


@pytest.mark.parametrize("word", get_args(LinkEndWord))
def test_every_end_word_reads_a_sentence_or_none_never_itself(word: str) -> None:
    said = le.link_error_sentence(word)
    if word in ("closed", "bye"):  # the laptop's own close, the robot's clean goodbye
        assert said is None
    else:
        assert said in le.LINK_ERROR_SENTENCES and said != word


@pytest.mark.parametrize(
    ("word", "sentence"),
    [
        ("over_budget", TOO_MUCH),
        ("eof", LOST),
        ("heartbeat", LOST),
        ("timeout", LOST),
        ("write_failed", LOST),
        ("robot_error", STOPPED),
        ("protocol", STOPPED),
        ("counter_exhausted", STOPPED),
        ("streamer_mismatch", STOPPED),
        ("decoder_unconfined", UNCONFINED),
    ],
)
def test_each_word_reads_its_own_sentence(word: str, sentence: str) -> None:
    assert le.link_error_sentence(word) == sentence


@pytest.mark.parametrize("word", ["decoder_stopped", "no_such_word", "x" * 400, ""])
def test_a_word_with_no_sentence_reads_the_generic_one(word: str) -> None:
    assert le.link_error_sentence(word) == le.LINK_ERROR_GENERIC


def test_a_sentence_and_none_pass_as_they_are() -> None:
    assert le.link_error_sentence(None) is None
    for sentence in le.LINK_ERROR_SENTENCES:
        assert le.link_error_sentence(sentence) == sentence
