"""SOLUSDEV-330 M2-01 (amendment H1): stopping a Run first stops the hardware routine that filed
it (`livebench/runs/routine_stop.py`). The registry is a fake whose `by_run` is the real filter
over the fake's own tables: no motion, no serial device, no real routine."""

from __future__ import annotations

import logging
import uuid
from types import SimpleNamespace

import pytest
from solus_api.hardware import routines
from solus_api.hardware.routines import RoutineRegistry
from solus_api.livebench.runs.routine_stop import stop_routines_of

_RST_PROJECT = uuid.UUID(int=11)
_RST_OTHER_PROJECT = uuid.UUID(int=12)
_RST_RUN = uuid.UUID(int=13)
_RST_OTHER_RUN = uuid.UUID(int=14)
_RST_LOGGER = "solus_api.livebench.runs.routine_stop"


class _RstRegistry:
    """The registry's two calls a Run's stop makes; `by_run` is the real one."""

    by_run = RoutineRegistry.by_run
    ending = RoutineRegistry.ending  # Y3: no stop of its own is ever in flight

    def __init__(self, *ops: SimpleNamespace, fail: str | None = None) -> None:
        self._ops = {op.id: op for op in ops}
        self._reserved: dict[str, SimpleNamespace] = {}
        self._ending: dict[str, object] = {}
        self.fail = fail
        self.stopped: list[tuple[str, str]] = []

    async def stop(self, operation_id: str, reason: str, detail: str | None = None) -> None:
        if self.fail == "stop":
            raise RuntimeError("registry down")
        self.stopped.append((operation_id, reason))


class _RstBrokenRegistry(_RstRegistry):
    def by_run(self, run_id: str, project_id: str) -> list[SimpleNamespace]:  # type: ignore[override]
        raise RuntimeError("registry down")


def _rst_op(op_id: str, project: uuid.UUID, run: uuid.UUID = _RST_RUN) -> SimpleNamespace:
    return SimpleNamespace(id=op_id, run_id=str(run), project_id=project)


def _rst_patch(monkeypatch: pytest.MonkeyPatch, registry: _RstRegistry) -> _RstRegistry:
    monkeypatch.setattr(routines, "ROUTINES", registry)
    return registry


async def test_stopping_a_run_stops_its_routine_once_as_stopped_and_says_so(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    registry = _rst_patch(monkeypatch, _RstRegistry(_rst_op("op-a", _RST_PROJECT)))

    with caplog.at_level(logging.INFO, logger=_RST_LOGGER):
        count = await stop_routines_of(_RST_RUN, _RST_PROJECT)

    assert (count, registry.stopped) == (1, [("op-a", "stopped")])
    said = [record.getMessage() for record in caplog.records if record.name == _RST_LOGGER]
    assert said == [f"routines stopped with their run run={_RST_RUN} count=1"]


async def test_a_run_no_routine_filed_stops_nothing_and_logs_nothing(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    registry = _rst_patch(monkeypatch, _RstRegistry(_rst_op("op-b", _RST_PROJECT, _RST_OTHER_RUN)))

    with caplog.at_level(logging.INFO, logger=_RST_LOGGER):
        count = await stop_routines_of(_RST_RUN, _RST_PROJECT)

    assert (count, registry.stopped) == (0, [])
    assert [record for record in caplog.records if record.name == _RST_LOGGER] == []


async def test_another_projects_routine_with_the_same_run_id_is_never_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    theirs = _rst_op("op-theirs", _RST_OTHER_PROJECT)
    registry = _rst_patch(monkeypatch, _RstRegistry(theirs, _rst_op("op-mine", _RST_PROJECT)))

    count = await stop_routines_of(_RST_RUN, _RST_PROJECT)

    assert (count, registry.stopped) == (1, [("op-mine", "stopped")])
    only_theirs = _rst_patch(monkeypatch, _RstRegistry(theirs))
    assert await stop_routines_of(_RST_RUN, _RST_PROJECT) == 0
    assert only_theirs.stopped == []


@pytest.mark.parametrize("failing", ["stop", "by_run"])
async def test_a_failing_registry_is_logged_in_fixed_words_and_never_raised(
    failing: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    kind = _RstBrokenRegistry if failing == "by_run" else _RstRegistry
    _rst_patch(monkeypatch, kind(_rst_op("op-c", _RST_PROJECT), fail=failing))

    with caplog.at_level(logging.INFO, logger=_RST_LOGGER):
        count = await stop_routines_of(_RST_RUN, _RST_PROJECT)

    assert count == 0
    said = [record for record in caplog.records if record.name == _RST_LOGGER]
    assert [record.getMessage() for record in said] == [
        f"stopping a run's routine failed run={_RST_RUN}"
    ]
    assert said[0].levelno == logging.ERROR
    assert "registry down" not in said[0].getMessage()
