"""The seam to P7's look cadence (SOLUSDEV-330 P9-11, spec 1.10).

`look_cadence` reads `deps.looks` through `getattr`, so it works before and after P7-11 adds the
field; `set_cadence` never raises. The module imports nothing of P7's."""

from __future__ import annotations

import inspect
import logging
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from solus_api.livebench.sim_tests import look_cadence as cadence_module
from solus_api.livebench.sim_tests.look_cadence import (
    LookCadence,
    NoLookCadence,
    look_cadence,
    set_cadence,
)

PROJECT = uuid.UUID(int=0x9011)
SESSION = uuid.UUID(int=0x5E55)


class _TlcLooks:
    """A scheduler double: records each call and answers `answer`, or raises `error`."""

    def __init__(self, answer: bool = True, error: Exception | None = None) -> None:
        self.calls: list[tuple[uuid.UUID, uuid.UUID, bool]] = []
        self.answer = answer
        self.error = error

    def set_test_running(
        self, project_id: uuid.UUID, session_id: uuid.UUID, on: bool, until: datetime | None = None
    ) -> bool:
        self.calls.append((project_id, session_id, on))
        if self.error is not None:
            raise self.error
        return self.answer


def test_look_cadence_answers_the_deps_looks_when_it_has_set_test_running() -> None:
    looks = _TlcTimed()  # W3: a scheduler as wired now takes the end
    assert look_cadence(SimpleNamespace(looks=looks)) is looks


@pytest.mark.parametrize(
    "deps",
    [
        SimpleNamespace(),
        SimpleNamespace(looks=None),
        SimpleNamespace(looks=SimpleNamespace()),
        SimpleNamespace(looks=SimpleNamespace(set_test_running="not callable")),
    ],
    ids=["no_looks_attribute", "looks_none", "looks_without_the_method", "method_not_callable"],
)
def test_look_cadence_answers_a_no_op_without_a_scheduler(deps: Any) -> None:
    cadence = look_cadence(deps)
    assert isinstance(cadence, NoLookCadence)
    assert cadence.set_test_running(PROJECT, SESSION, True) is False
    assert cadence.set_test_running(PROJECT, SESSION, False) is False


@pytest.mark.parametrize("on", [True, False], ids=["arm", "disarm"])
@pytest.mark.parametrize("answer", [True, False], ids=["answered_true", "answered_false"])
def test_set_cadence_calls_the_scheduler_with_the_ids_and_the_flag(on: bool, answer: bool) -> None:
    looks = _TlcLooks(answer=answer)
    set_cadence(looks, PROJECT, SESSION, on)  # its answer is ignored: nothing comes back
    assert looks.calls == [(PROJECT, SESSION, on)]


def test_set_cadence_swallows_and_logs_an_exception_by_class_name(
    caplog: pytest.LogCaptureFixture,
) -> None:
    looks = _TlcLooks(error=RuntimeError("the scheduler said something private"))
    with caplog.at_level(logging.WARNING):
        set_cadence(looks, PROJECT, SESSION, True)
    assert looks.calls == [(PROJECT, SESSION, True)]
    text = caplog.text
    assert "RuntimeError" in text
    assert str(PROJECT) in text and str(SESSION) in text
    assert "private" not in text


def test_the_no_op_is_accepted_by_set_cadence() -> None:
    set_cadence(NoLookCadence(), PROJECT, SESSION, True)


def test_the_module_imports_nothing_of_p7() -> None:
    source = Path(cadence_module.__file__).read_text(encoding="utf-8")
    imports = [
        line for line in source.splitlines() if line.lstrip().startswith(("import ", "from "))
    ]
    assert imports, "the module has imports"
    assert not any("look" in line.split("import")[0] for line in imports)
    assert "bench_looks" not in source
    assert "LookScheduler" not in source


# --- W3 (P9H review round 2): the arm's end, `until` ---
UNTIL = datetime(2026, 11, 24, 9, 5, tzinfo=UTC)


class _TlcTimed:
    """A scheduler double that takes the end: records each call with its `until`."""

    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[tuple[uuid.UUID, uuid.UUID, bool, datetime | None]] = []
        self.error = error

    def set_test_running(
        self, project_id: uuid.UUID, session_id: uuid.UUID, on: bool, until: datetime | None = None
    ) -> bool:
        self.calls.append((project_id, session_id, on, until))
        if self.error is not None:
            raise self.error
        return True


def test_the_protocol_and_the_no_op_take_until_as_a_keyword() -> None:
    assert "until" in inspect.signature(LookCadence.set_test_running).parameters
    assert NoLookCadence().set_test_running(PROJECT, SESSION, True, until=UNTIL) is False


@pytest.mark.parametrize("until", [UNTIL, None], ids=["an_end", "no_end"])
def test_set_cadence_passes_until_to_a_scheduler_that_takes_it(until: datetime | None) -> None:
    looks = _TlcTimed()
    set_cadence(looks, PROJECT, SESSION, True, until=until)
    assert looks.calls == [(PROJECT, SESSION, True, until)]


def test_set_cadence_with_until_still_swallows_an_exception(
    caplog: pytest.LogCaptureFixture,
) -> None:
    looks = _TlcTimed(error=RuntimeError("private words"))
    with caplog.at_level(logging.WARNING):
        set_cadence(looks, PROJECT, SESSION, True, until=UNTIL)
    assert looks.calls == [(PROJECT, SESSION, True, UNTIL)]
    assert "RuntimeError" in caplog.text and "private" not in caplog.text


def test_a_seam_that_cannot_take_the_end_is_refused_and_swallowed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """There is one seam, the scheduler's, and it takes `until`: nothing probes a seam's shape. A
    stale three-argument one fails loudly in the log, never silently without its end."""

    class Bare:
        def set_test_running(self, project_id: uuid.UUID, session_id: uuid.UUID, on: bool) -> bool:
            raise AssertionError("called without its end")

    with caplog.at_level(logging.WARNING):
        set_cadence(Bare(), PROJECT, SESSION, True, until=UNTIL)  # type: ignore[arg-type]
    assert "TypeError" in caplog.text
