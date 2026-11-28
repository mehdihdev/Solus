"""SOLUSDEV-330: a log line carries its context in its MESSAGE, never in `extra=` (the ratchet).

The app's one console sink (`core/logging.py`'s `_ConsoleFormatter`) writes a record's level,
logger and message and drops every `extra=` field but its own timing fields, so a line whose ids
sit in `extra` reaches the log as bare fixed words. This sweep reads every `.py` file of the API
and of the livebench package (AST, nothing imported) and counts, per rule: `extra` (any
`<expr>.<level>(...)`, whatever the receiver, passing `extra=` anything but a dict literal of the
sink's timing fields), `adapter` (`LoggerAdapter` named anywhere), and on a receiver that looks
like a logger (a name holding `log`, a `getLogger(...)` call) `spread` (a `**` keyword) and
`message` (an f-string, a `%`/`+` expression or a `.format()` as the message). `_LCR_TABLES` is
each rule's table of what is left, file to count: it may only go DOWN. A file with more such calls
than its row fails; a file with fewer fails too, until its row is lowered or removed, so the
tables never lie."""

from __future__ import annotations

import ast
from collections import Counter
from functools import cache
from pathlib import Path
from typing import Final

import pytest
from solus_api.core.logging import _TIMING_FIELDS

_LCR_REPO: Final = Path(__file__).resolve().parents[3]
_LCR_ROOTS: Final = ("packages/api/src/solus_api", "livebench/src/livebench")
_LCR_LEVELS: Final = frozenset(
    {"debug", "info", "warning", "error", "exception", "critical", "log"}
)

#: What is left, file (from the repo root) to its count of such calls. Only ever lowered.
_LCR_ALLOWED: Final = {
    # main's own (SOLUSDEV-326 Robot Onboarding): not this branch's to edit
    "packages/api/src/solus_api/agent/execution_policy.py": 1,
    "packages/api/src/solus_api/hardware/guided.py": 4,
    "packages/api/src/solus_api/hardware/hardware_router.py": 1,
    "packages/api/src/solus_api/hardware/routines.py": 4,
}
#: Each rule's table, file to count, exact both ways like `_LCR_ALLOWED`.
_LCR_TABLES: Final[dict[str, dict[str, int]]] = {
    "extra": _LCR_ALLOWED,
    "spread": {},
    "adapter": {},
    "message": {},
}


def _lcr_timing_only(value: ast.expr) -> bool:
    """A dict literal whose keys are all the sink's own timing fields (it writes those)."""
    if not isinstance(value, ast.Dict):
        return False
    return all(isinstance(k, ast.Constant) and k.value in _TIMING_FIELDS for k in value.keys)


def _lcr_name(node: ast.AST) -> str:
    """A Name's id or an Attribute's attr, else ''."""
    return node.id if isinstance(node, ast.Name) else getattr(node, "attr", "")


def _lcr_loggerish(owner: ast.expr) -> bool:
    """A receiver that looks like a logger: a Name or last Attribute holding `log`, a call to
    `getLogger`, or a `getChild(...)` of a logger-looking receiver."""
    if not isinstance(owner, ast.Call):
        return "log" in _lcr_name(owner).lower()
    func = owner.func
    if _lcr_name(func) == "getChild" and isinstance(func, ast.Attribute):
        return _lcr_loggerish(func.value)
    return _lcr_name(func) == "getLogger"


def _lcr_built(call: ast.Call, level: str) -> bool:
    """The message (`msg=`, else the first positional, the second of `.log`) is built here."""
    at = int(level == "log")
    given = [k.value for k in call.keywords if k.arg == "msg"]
    message = given[0] if given else call.args[at] if len(call.args) > at else None
    if isinstance(message, ast.JoinedStr | ast.BinOp):
        return True
    return isinstance(message, ast.Call) and _lcr_name(message.func) == "format"


def _lcr_rules(node: ast.AST) -> list[str]:
    """The rules `node` breaks: `adapter` (named anywhere), `extra` (any `.<level>(extra=...)`
    beyond timing fields), and on a logger-looking receiver `spread` (`**`) and `message`."""
    if isinstance(node, ast.Name | ast.Attribute) and _lcr_name(node) == "LoggerAdapter":
        return ["adapter"]
    if isinstance(node, ast.ImportFrom) and node.module == "logging":
        return ["adapter" for a in node.names if a.name == "LoggerAdapter"]
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
        return []
    level, owner = node.func.attr, node.func.value
    if level not in _LCR_LEVELS:
        return []
    found = ["extra" for k in node.keywords if k.arg == "extra" and not _lcr_timing_only(k.value)]
    if _lcr_loggerish(owner):
        found += ["spread" for k in node.keywords if k.arg is None]
        found += ["message"] if _lcr_built(node, level) else []
    return found


def _lcr_offenders(source: str) -> Counter[str]:
    """Each rule's count of offenders in `source`."""
    return Counter(rule for node in ast.walk(ast.parse(source)) for rule in _lcr_rules(node))


def _lcr_extra_calls(source: str) -> int:
    """How many calls in `source` pass `extra=` anything but timing fields."""
    return _lcr_offenders(source)["extra"]


@cache
def _lcr_swept() -> dict[str, Counter[str]]:
    """Every swept file (from the repo root) to its rules' counts, files with none left out."""
    found: dict[str, Counter[str]] = {}
    for root in _LCR_ROOTS:
        for path in sorted((_LCR_REPO / root).rglob("*.py")):
            if counts := _lcr_offenders(path.read_text(encoding="utf-8")):
                found[path.relative_to(_LCR_REPO).as_posix()] = counts
    return found


def _lcr_found(rule: str) -> dict[str, int]:
    return {f: c[rule] for f, c in _lcr_swept().items() if c[rule]}


@pytest.mark.parametrize("rule", sorted(_LCR_TABLES))
def test_no_rule_is_broken_beyond_its_table(rule: str) -> None:
    found, table = _lcr_found(rule), _LCR_TABLES[rule]
    more = {f: n for f, n in found.items() if n > table.get(f, 0)}
    fewer = {f: (found.get(f, 0), n) for f, n in table.items() if found.get(f, 0) < n}
    assert more == {}, f"{rule}: put the context in the message (`key=%s` args fixed): {more}"
    assert fewer == {}, f"{rule}: lower (or remove) these rows of its table, (now, row): {fewer}"


@pytest.mark.parametrize("rule", sorted(_LCR_TABLES))
def test_the_tables_name_only_files_that_exist(rule: str) -> None:
    assert [f for f in _LCR_TABLES[rule] if not (_LCR_REPO / f).is_file()] == []


# --- the sweep itself, on small sources -----------------------------------------------------------


def test_a_logger_call_with_extra_is_found() -> None:
    source = (
        "logger.info('run ended', extra={'run_id': run})\n"
        "log.warning('x', extra=facts)\n"
        "logging.error('y', extra={**ids, 'reason': r})\n"
        "_log.log(10, 'z', extra={'write_s': 1, 'run_id': run})\n"
    )
    assert _lcr_extra_calls(source) == 4


def test_a_timing_only_literal_a_model_config_and_other_calls_are_not_found() -> None:
    source = (
        "logger.info('hardware.confirm timings', extra={'write_s': 0.1, 'proposal_reused': True})\n"
        "model_config = ConfigDict(extra='forbid')\n"
        "logger.info('run ended: run=%s', run)\n"
        "build(extra={'role': role})\n"
    )
    assert _lcr_extra_calls(source) == 0


# --- P6 round 8 finding B: whatever the receiver, spreads, adapters, messages built at the call ---


@pytest.mark.parametrize(
    ("source", "rule"),
    [
        ("_LOGGER.warning('x', extra={'run': r})", "extra"),
        ("logging.getLogger(__name__).warning('x', extra=e)", "extra"),
        ("self._log.info('x', extra=e)", "extra"),
        ("make().info('x', extra=e)", "extra"),
        ("logger.info('x', **kw)", "spread"),
        ("self._log.error('x', **kw)", "spread"),
        ("logging.getLogger(n).info('x', **kw)", "spread"),
        ("LoggerAdapter(logger, {'run': r})", "adapter"),
        ("logging.LoggerAdapter(logger, {})", "adapter"),
        ("class Ours(logging.LoggerAdapter): pass", "adapter"),
        ("logger.info(f'run={run}')", "message"),
        ("logger.info('run=%s' % run)", "message"),
        ("_LOGGER.info('run=' + run)", "message"),
        ("self._log.info('run={}'.format(run))", "message"),
        ("logging.getLogger(n).error(f'run={run}')", "message"),
        ("logger.log(10, f'run={run}')", "message"),
        ("logger.info(msg=f'run={run}')", "message"),
        ("logger.log(level=10, msg='run=%s' % run)", "message"),
        ("logger.getChild('x').info(f'run={run}')", "message"),
        ("logger.getChild('x').info('x', **kw)", "spread"),
        ("logging.getLogger(n).getChild('c').error('a' + b)", "message"),
        ("from logging import LoggerAdapter as LA\nLA(logger, {})", "adapter"),
        ("import logging as lg\nlg.LoggerAdapter(logger, {})", "adapter"),
    ],
)
def test_each_form_that_hides_or_builds_a_line_s_context_is_found(source: str, rule: str) -> None:
    assert _lcr_offenders(source) == Counter({rule: 1})


@pytest.mark.parametrize(
    "source",
    [
        "self._log.info('x', extra={'write_s': 0.1})",
        "logger.warning(_LST_DROPPED, run)",
        "_LOGGER.info(msgs.DROPPED, run)",
        "logger.log(10, 'run=%s', run)",
        "logger.log(level, _LST_DROPPED, run)",
        "self.error(**kw)",
        "self.info(f'x {a}')",
        "build(extra=1)",
        "parser.error('x' + a)",
        "logger.info(msg='fixed words')",
        "logger.log(level=10, msg=_LST_DROPPED)",
        "obj.getChild('x').info('fixed words')",
        "obj.getChild('x').info(f'x {a}')",
        "from logging import getLogger as gl",
    ],
)
def test_a_fixed_message_timing_fields_and_non_logger_calls_are_not_found(source: str) -> None:
    assert _lcr_offenders(source) == Counter()
