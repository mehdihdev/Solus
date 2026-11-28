"""SOLUSDEV-330 P1 fixes: which run and how fine a window the bench run tools answer with
(agent/tools/bench_run_tools.py, docs/api/bench-tools.md §6 and §7).

- `bench.what_changed` by a subject and two times takes, for each time, the run that started
  latest at or before it. The store pages runs by when they were filed, and an imported
  recording is filed now with the start its manifest states, so the two orders differ: every
  page up to the bound is read, never only until each time has some run.
- `bench.open_run` keeps the asked resolution when the row bound, not the size cap, is what
  leaves series out: a coarser window cannot show a twentieth row.
- `bench.compare_runs` says how one run is compared with a simulation: as both ids.
"""

from __future__ import annotations

import math
import uuid
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

from solus_api.agent.prompt import BENCH_NOTE
from solus_api.agent.tools.bench_run_tools import (
    OPEN_RUN_CAP,
    WHAT_CHANGED_PAGE_SIZE,
    WHAT_CHANGED_PAGES,
    register_bench_run_tools,
)
from solus_api.agent.tools.bench_tool_types import COMPARE_RUNS, OPEN_RUN, WHAT_CHANGED
from solus_api.agent.tools.read_tool import _wire_length
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.livebench.bench_subject_types import BenchDeps
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import RunSummary
from solus_api.models import GraphEntity
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_run_tools import (
    _BRT_START,
    _brt_entity,
    _brt_file,
    _brt_ok,
    _brt_packets,
    _brt_part,
    _brt_part_subject,
    _BrtRig,
)
from test_bench_run_tools import brt as brt

_DAY = 24 * 3600


async def _btr_filed(
    rig: _BrtRig, db: AsyncSession, subject: uuid.UUID, *, started: int, filed: int
) -> uuid.UUID:
    """A run of `subject` that started `started` seconds after the start and was filed `filed`
    seconds after it, as an import files an older recording now."""
    run = await _brt_file(rig, db, subject=_brt_part_subject(subject), at=started)
    record = await db.get(GraphEntity, run)
    assert record is not None
    record.created_at = _BRT_START + timedelta(seconds=filed)
    await db.commit()
    return run


def _btr_at(seconds: int) -> str:
    return (_BRT_START + timedelta(seconds=seconds)).isoformat()


async def _btr_pair(rig: _BrtRig, subject: uuid.UUID, start: int, end: int) -> tuple[str, str]:
    asked = {"subject_id": str(subject), "from": _btr_at(start), "to": _btr_at(end)}
    head = _brt_ok(await rig.call(rig.bob, WHAT_CHANGED, asked))[0]
    return head["before"]["run_id"], head["after"]["run_id"]


async def test_what_changed_by_time_picks_the_latest_start_past_an_older_import(
    brt: _BrtRig, db: AsyncSession
) -> None:
    """An older recording imported later is filed newest, yet a live run started after it."""
    lone = await _brt_entity(db, brt.project, "lone board")
    live = await _btr_filed(brt, db, lone, started=10 * _DAY, filed=10 * _DAY)
    later = await _btr_filed(brt, db, lone, started=13 * _DAY, filed=13 * _DAY)
    imported = await _btr_filed(brt, db, lone, started=-40 * _DAY, filed=15 * _DAY)

    assert await _btr_pair(brt, lone, 12 * _DAY, 16 * _DAY) == (str(live), str(later))
    assert await _btr_pair(brt, lone, -30 * _DAY, 11 * _DAY) == (str(imported), str(live))


async def test_what_changed_by_time_reads_every_page_for_a_later_start_filed_earlier(
    brt: _BrtRig, db: AsyncSession
) -> None:
    """The run that started last is filed first, so it sits on the second page, after a full
    page of older recordings filed later."""
    lone = await _brt_entity(db, brt.project, "lone board")
    latest = await _btr_filed(brt, db, lone, started=5 * _DAY, filed=0)
    older = [
        await _btr_filed(brt, db, lone, started=-10 * _DAY - 60 * n, filed=_DAY + 60 * n)
        for n in range(WHAT_CHANGED_PAGE_SIZE + 1)
    ]

    assert await _btr_pair(brt, lone, -5 * _DAY, 6 * _DAY) == (str(older[0]), str(latest))


async def test_what_changed_by_time_says_its_search_was_bounded_when_both_times_resolve(
    brt: _BrtRig, db: AsyncSession
) -> None:
    """A live run filed before 200 older imports is past the bound: both times resolve to an
    import, and the head says the search read only the 200 newest sessions."""
    lone = await _brt_entity(db, brt.project, "lone board")
    await _btr_filed(brt, db, lone, started=5 * _DAY, filed=0)
    imported = await _btr_filed(brt, db, lone, started=-10 * _DAY, filed=2 * _DAY)
    asked = {"subject_id": str(lone), "from": _btr_at(6 * _DAY), "to": _btr_at(7 * _DAY)}
    assert "searched" not in _brt_ok(await brt.call(brt.bob, WHAT_CHANGED, asked))[0]
    rows = []
    for n in range(WHAT_CHANGED_PAGES * WHAT_CHANGED_PAGE_SIZE - 1):
        info = RunSummary.model_validate(
            {
                "id": uuid.uuid4(),
                "subject": _brt_part_subject(lone),
                "name": f"import {n}",
                "origin": "live",
                "status": "completed",
                "started_at": _BRT_START - timedelta(days=100, minutes=-n),
            }
        )
        row = run_store.new_record(brt.project, info, brt.alice)
        row.created_at = _BRT_START + timedelta(days=1, minutes=n)
        rows.append(row)
    db.add_all(rows)
    await db.commit()

    head = _brt_ok(await brt.call(brt.bob, WHAT_CHANGED, asked))[0]

    assert (head["before"]["run_id"], head["after"]["run_id"]) == (str(imported), str(imported))
    assert head["searched"] == "the 200 newest sessions of this subject"


async def test_open_run_keeps_the_asked_resolution_when_the_row_bound_is_what_cuts(
    brt: _BrtRig, db: AsyncSession
) -> None:
    lone = await _brt_entity(db, brt.project, "lone board")
    signals = {f"board.s{n:02d}": float(n) for n in range(20)}
    run = await _brt_file(
        brt,
        db,
        subject=_brt_part_subject(lone),
        parts=[_brt_part(lone, "lone board", "usb:L")],
        packets=_brt_packets("usb:L", signals, 6),
    )
    asked = {"run_id": str(run), "part_ids": [str(lone)], "points": 100}

    result = await brt.call(brt.bob, OPEN_RUN, asked)

    head, *series = _brt_ok(result)
    assert (head["series"], len(series), head["more"]) == (20, 19, 1)
    assert head["bucket_ms"] == math.ceil((head["to_ms"] - head["from_ms"] + 1) / 100)
    assert result.value is not None and _wire_length(result.value["text"]) <= OPEN_RUN_CAP


def _btr_descriptions() -> dict[str, str]:
    registry = ToolRegistry()
    deps = BenchDeps(
        local=None,
        settings=SimpleNamespace(artifact_ttl_seconds=60),
        manager=MagicMock(),
        captures=MagicMock(),
        artifacts=MagicMock(),
        hub=None,
    )
    register_bench_run_tools(registry, MagicMock(), uuid.uuid4(), user_id=uuid.uuid4(), deps=deps)
    return {tool.name: tool.description for tool in registry.list()}


async def test_open_run_says_where_its_times_count_from_when_that_is_not_the_runs_start(
    brt: _BrtRig, db: AsyncSession
) -> None:
    """One run holds a replayed log (stamped a day before the run began) and a live board. Every
    time counts from the first replayed sample, so the head row states it (`t0`) beside the
    run's `started_at`. A run whose samples all came after its start states none: its times
    count from `started_at`."""
    lone = await _brt_entity(db, brt.project, "lone board")
    part = _brt_part(lone, "lone board", "usb:L")
    replayed = _brt_packets("usb:L", {"board.position": 0.0}, 3, at=-_DAY)
    live = _brt_packets("usb:L", {"board.position": 5.0}, 3, at=2)
    subject = _brt_part_subject(lone)
    mixed = await _brt_file(brt, db, subject=subject, parts=[part], packets=[*replayed, *live])
    plain = await _brt_file(brt, db, subject=subject, parts=[part], packets=live)

    async def opened(run: uuid.UUID) -> tuple[dict[str, Any], dict[str, Any]]:
        asked = {"run_id": str(run), "part_ids": [str(lone)], "points": 200}
        head, row = _brt_ok(await brt.call(brt.bob, OPEN_RUN, asked))
        return head, row

    head, row = await opened(mixed)
    plain_head, plain_row = await opened(plain)

    assert head["started_at"] == _BRT_START.isoformat()
    assert head["t0"] == (_BRT_START - timedelta(seconds=_DAY)).isoformat()
    assert row["t_ms"][0] == 0 and head["to_ms"] >= _DAY * 1000
    assert "t0" not in plain_head
    assert 1900 < plain_row["t_ms"][0] <= 2000


def test_open_run_description_says_where_t_ms_counts_from() -> None:
    described = _btr_descriptions()[OPEN_RUN]

    assert "t_ms from the run's start, or from t0 when the first row has one" in described
    assert "t_ms from the run's start)" not in described


def test_compare_runs_description_allows_one_run_against_a_sim() -> None:
    described = _btr_descriptions()[COMPARE_RUNS]

    assert "sim_result_id, with that run as both ids" in described
    assert "A comparison needs an earlier session" not in described
    assert "Two runs need an earlier session" in described
    assert "or with a simulation result" in BENCH_NOTE
