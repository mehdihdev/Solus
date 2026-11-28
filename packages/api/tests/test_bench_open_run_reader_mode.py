"""SOLUSDEV-330 P4 review round 1 (S5.2): `bench.open_run`'s `what_happened` rows read the stored
write-up in the caller's SOL mode, as the detail does (S4.4): an Expert reader of a Guide write-up
gets no Guide line, a Guide reader gets the block's one Guide line, never two.
"""

from __future__ import annotations

from fastapi import FastAPI
from solus_api.agent.tools.bench_tool_types import OPEN_RUN
from solus_api.livebench.runs.recording_types import RunWriteUp, WriteUpBlocks, WriteUpLine
from solus_api.livebench.runs.write_up_plan import GUIDE_LINES
from solus_api.models import SolMode, utcnow
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_run_tools import _brt_entity, _brt_ok, _BrtRig
from test_bench_run_tools_v3 import (  # noqa: F401 — `tbt` is a fixture
    _TBT_ELBOW,
    _tbt_file,
    tbt,
)
from test_write_up import _twu_mode

_BOR_LINE = "elbow: 1 signals recorded."
_BOR_GUIDE = GUIDE_LINES["what_happened"]


def _bor_guided() -> RunWriteUp:
    """A Guide write-up as the recorder's stop stored it: its fixed line, then the Guide line."""
    happened = [WriteUpLine(text=_BOR_LINE), WriteUpLine(text=_BOR_GUIDE)]
    return RunWriteUp(
        state="written",
        sol_mode="guide",
        generated_at=utcnow(),
        model_made=False,
        plan_digest="0" * 64,
        blocks=WriteUpBlocks(what_happened=happened, findings=[]),
    )


async def test_open_run_reads_the_write_up_in_each_callers_mode(
    tbt: _BrtRig,  # noqa: F811 — the imported fixture
    db: AsyncSession,
    app: FastAPI,
) -> None:
    elbow = await _brt_entity(db, tbt.project, "elbow")
    run_id = await _tbt_file(tbt, db, app, {elbow: _TBT_ELBOW}, write_up=_bor_guided())
    await _twu_mode(db, tbt.bob, SolMode.EXPERT)
    await _twu_mode(db, tbt.alice, SolMode.GUIDE)

    his = _brt_ok(await tbt.call(tbt.bob, OPEN_RUN, {"run_id": str(run_id)}))[0]
    hers = _brt_ok(await tbt.call(tbt.alice, OPEN_RUN, {"run_id": str(run_id)}))[0]

    assert his["what_happened"] == [_BOR_LINE]
    assert hers["what_happened"] == [_BOR_LINE, _BOR_GUIDE]
