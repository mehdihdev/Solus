"""SOLUSDEV-330 card L1b: the converter's and the process guard's log lines carry their context in
the MESSAGE (the app's one console sink drops `extra` fields), as `key=value` pairs whose values
are ids, counts and words of a closed set: the converter handles untrusted recordings, so no
value comes from the child's output."""

from __future__ import annotations

import ast
import logging
from pathlib import Path
from uuid import uuid4

import pytest
from solus_api.core import process_guard
from solus_api.core.logging import _ConsoleFormatter
from solus_api.livebench.recordings import converter as cv

_TCL_FILES = (Path(cv.__file__), Path(process_guard.__file__))
_TCL_LEVELS = frozenset({"debug", "info", "warning", "error", "exception", "critical", "log"})


def _tcl_logger_calls(tree: ast.AST) -> list[ast.Call]:
    return [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and node.func.attr in _TCL_LEVELS and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "logger"
    ]  # fmt: skip


@pytest.mark.parametrize("path", _TCL_FILES, ids=lambda p: p.name)
def test_no_logger_call_passes_extra(path: Path) -> None:
    calls = _tcl_logger_calls(ast.parse(path.read_text()))
    assert calls  # the walk finds the file's log lines
    assert [c.lineno for c in calls if any(k.arg == "extra" for k in c.keywords)] == []


def _tcl_check_words() -> set[str]:
    """Every check word the converter's own code raises or stages (string literals only)."""
    tree = ast.parse(Path(cv.__file__).read_text())
    words = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in ("_CvRefusedError", "_cv_stage"):
                (arg,) = node.args
                if isinstance(arg, ast.Name) and arg.id == "check":
                    continue  # `_cv_stage`'s own re-raise of the word it was given
                assert isinstance(arg, ast.Constant) and isinstance(arg.value, str), node.lineno
                words.add(arg.value)
    return words


def test_every_check_word_the_converter_raises_is_in_its_closed_set() -> None:
    assert _tcl_check_words() == set(cv._CV_CHECKS)


def _tcl_refused(caplog: pytest.LogCaptureFixture, word: object) -> logging.LogRecord:
    run_id = uuid4()
    caplog.set_level(logging.DEBUG, logger=cv.logger.name)
    cv._cv_log_refused(run_id, cv._CvRefusedError(word))
    (record,) = [r for r in caplog.records if r.name == cv.logger.name]
    return record


def test_the_refusal_line_names_its_run_and_check_through_the_real_sink(
    caplog: pytest.LogCaptureFixture,
) -> None:
    record = _tcl_refused(caplog, "telemetry")
    printed = _ConsoleFormatter().format(record)
    assert "check=telemetry" in printed and "run=" in printed
    assert record.getMessage().startswith("recording output refused: run=")


@pytest.mark.parametrize("word", ["bag.mcap\nforged", "/cmd_vel", "", 7])
def test_a_check_word_outside_the_closed_set_is_logged_as_other(
    caplog: pytest.LogCaptureFixture, word: object
) -> None:
    message = _tcl_refused(caplog, word).getMessage()
    assert message.rpartition(" check=")[2] == "other"
    if isinstance(word, str) and word:  # (a digit could sit in the run's id)
        assert word not in message
