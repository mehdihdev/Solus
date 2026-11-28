"""SOLUSDEV-330 P6 review round 7, finding 5: the app's one console sink drops `extra=`, so a log
line of the recording import carries its ids and counts in its MESSAGE. No logger call in the
import's four files passes `extra=` (a static walk of their source; a tree-wide ratchet will
replace this one)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from solus_api.livebench.recordings import import_filing, import_jobs, intake_route, recording_judge

_TILL_LEVELS = frozenset({"debug", "info", "warning", "error", "exception", "critical", "log"})
_TILL_FILES = [import_filing, import_jobs, recording_judge, intake_route]


def _till_calls(path: Path) -> list[ast.Call]:
    """Every `logger.<level>(...)` call in the file."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and node.func.attr in _TILL_LEVELS and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "logger"
    ]  # fmt: skip


@pytest.mark.parametrize("module", _TILL_FILES, ids=lambda module: module.__name__.rsplit(".")[-1])
def test_no_logger_call_of_the_import_passes_extra(module: object) -> None:
    path = Path(str(getattr(module, "__file__", "")))
    calls = _till_calls(path)
    assert calls, f"{path.name}: no logger call found (the walk would pass vacuously)"
    with_extra = [call.lineno for call in calls if any(k.arg == "extra" for k in call.keywords)]
    assert with_extra == [], f"{path.name}: logger calls with extra= at lines {with_extra}"


def _till_fits(call: ast.Call) -> bool:
    """A line's message is fixed words (a literal); each `%s` has its argument. A `*ids`
    argument's length is not static: such a line is held by its behaviour test instead."""
    message, *args = call.args
    if not (isinstance(message, ast.Constant) and isinstance(message.value, str)):
        return False
    if any(isinstance(arg, ast.Starred) for arg in args):
        return True
    return message.value.count("%s") == len(args) and "%" not in message.value.replace("%s", "")


@pytest.mark.parametrize("module", _TILL_FILES, ids=lambda module: module.__name__.rsplit(".")[-1])
def test_every_import_log_line_is_fixed_words_with_one_argument_a_pair(module: object) -> None:
    path = Path(str(getattr(module, "__file__", "")))
    unfit = [call.lineno for call in _till_calls(path) if not _till_fits(call)]
    assert unfit == [], f"{path.name}: log lines whose message and arguments differ: {unfit}"
