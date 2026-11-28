"""SOLUSDEV-330 P1 fixes: a run's summary as its reader may read it, where one run is answered
(agent/tools/finding_tools.py `get_run`, livebench/runs/store.py `detail`; docs/api/bench-runs.md
"Per viewer").

- SOL's `get_run` answers through `run_visibility.visible_summary`, as the routes do: a part
  hidden from the member is not in `subject.part_ids`.
- A run of picked parts that are all hidden from the reader reads with an empty parts subject on
  both halves, and that is no disagreement between the summary and the manifest: no warning.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

import pytest
from solus_api.agent.tools.finding_tools import get_run_handler
from solus_api.graph import kinds
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.livebench.runs import run_visibility
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import RunManifest, RunSummary
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_run_tools import (
    _BRT_START,
    _brt_entity,
    _brt_file,
    _brt_part,
    _brt_robot_subject,
    _BrtRig,
)
from test_bench_run_tools import brt as brt
from test_run_subject import _hide

_RSV_MISMATCH = "run summary and manifest state different subjects"


def _rsv_halves(subject: dict[str, Any], part: uuid.UUID) -> tuple[RunSummary, RunManifest]:
    """A run's summary and manifest stating `subject`; the manifest recorded `part`."""
    info = RunSummary.model_validate(
        {
            "id": uuid.uuid4(),
            "subject": subject,
            "name": "Picked parts",
            "origin": "live",
            "status": "completed",
            "started_at": _BRT_START,
        }
    )
    manifest = RunManifest.model_validate(
        {
            "subject": subject,
            "started_at": _BRT_START,
            "parts": [_brt_part(part, "gripper", "arm/gripper").model_dump()],
        }
    )
    return info, manifest


def test_a_parts_run_with_every_part_hidden_reads_one_empty_subject_with_no_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    robot, secret = uuid.uuid4(), uuid.uuid4()
    picked = {"kind": "parts", "root_id": str(robot), "part_ids": [str(secret)]}
    info, manifest = _rsv_halves(picked, secret)
    hidden = frozenset({secret})

    with caplog.at_level(logging.WARNING, logger=run_store.logger.name):
        read = run_store.detail(
            run_visibility.summary_without_hidden(info, hidden),
            run_visibility.without_hidden(manifest, hidden),
        )

    for half in ("summary", "manifest"):
        assert read[half]["subject"]["part_ids"] == []
        assert (read[half]["subject"]["kind"], read[half]["subject"]["root_id"]) == (
            "parts",
            str(robot),
        )
    assert [record.getMessage() for record in caplog.records] == []


def test_halves_that_cannot_be_one_subject_still_say_so(caplog: pytest.LogCaptureFixture) -> None:
    """The warning stays for what it is for: a stored run whose summary and manifest cannot
    state one subject (a lone part's summary over a manifest that recorded another part)."""
    lone, other = uuid.uuid4(), uuid.uuid4()
    part = {"kind": "part", "root_id": str(lone), "part_ids": [str(lone)]}
    info, _ = _rsv_halves(part, lone)
    _, manifest = _rsv_halves({"kind": "parts", "part_ids": [str(other)]}, other)

    with caplog.at_level(logging.WARNING, logger=run_store.logger.name):
        read = run_store.detail(info, manifest)

    assert read["summary"]["subject"]["part_ids"] == [str(lone)]
    assert [_RSV_MISMATCH in record.getMessage() for record in caplog.records] == [True]


async def test_get_run_lists_only_the_parts_the_member_may_see(
    brt: _BrtRig, db: AsyncSession
) -> None:
    """A robot run that recorded a part Alice has since kept out of the graph. SOL's `get_run`
    names it to her and never to Bob: its id is not in his answer and his subject lists one
    part."""
    robot = await _brt_entity(db, brt.project, "arm", kinds.PHYSICAL_ROBOT)
    shown = await _brt_entity(db, brt.project, "elbow")
    secret = await _brt_entity(db, brt.project, "secret gripper")
    await _hide(db, brt.alice, secret)
    parts = [_brt_part(shown, "elbow", "arm/elbow"), _brt_part(secret, "grip", "arm/grip")]
    run = await _brt_file(brt, db, subject=_brt_robot_subject(robot, parts), parts=parts)

    async def read(viewer: uuid.UUID) -> dict[str, Any]:
        with bind_scope(GraphReadScope(brt.project, viewer_id=viewer)):
            rows = await get_run_handler(
                {"run_id": str(run)}, sessions=brt.maker, project_id=brt.project
            )
        assert isinstance(rows, list) and len(rows) == 1
        return dict(rows[0])

    his, hers = await read(brt.bob), await read(brt.alice)

    assert his["subject"]["part_ids"] == [str(shown)]
    assert str(secret) not in str(his)
    assert sorted(hers["subject"]["part_ids"]) == sorted([str(shown), str(secret)])
    assert (his["id"], his["robot_id"]) == (str(run), str(robot))
