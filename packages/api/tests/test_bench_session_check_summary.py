"""SOLUSDEV-330 P2 fixes, entry 201: the check summary `bench.list_sessions` gives SOL per part
(agent/tools/bench_session_tools.py; docs/api/bench-tools.md §2).

- `references` counts every bound the part is held against, by source, as the checks read
  lists them, judged or not.
- `judged` counts only the references a rule compares the reading with
  (`CheckReference.judged`). A limit listed in the part's config that no rule compares (a
  voltage limit) is a reference and is not judged, so SOL cannot say it is being checked.
- A part with no reference reads `references: {}` and `judged: 0`.

The bench is the session tools' own rig: a real session manager over the test database, no
device opened; the session's checks are noted on it as the window evaluator notes them.
"""

from __future__ import annotations

from fixtures.fake_arm import DEVICE_REF
from solus_api.agent.tools.bench_tool_types import LIST_SESSIONS
from solus_api.hardware.config import part_ref
from solus_api.livebench.bench_subject_types import BenchSubject
from solus_api.livebench.findings.session_check_types import (
    CheckReference,
    PartCheck,
    SessionChecks,
)
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_session_tools import (
    _bst_arm,
    _bst_ok,
    _bst_rows,
    _bst_session,
    _bst_stream,
    _BstRig,
)
from test_bench_session_tools import bst as bst


async def test_the_summary_counts_listed_references_apart_from_the_judged_ones(
    bst: _BstRig, db: AsyncSession
) -> None:
    arm = await _bst_arm(db, bst.project)
    robot, conn = await _bst_session(
        bst, bst.alice, BenchSubject(kind="robot", root_id=arm.robot, name="arm")
    )
    for address in ("1", "2"):
        await _bst_stream(bst, conn, part_ref(DEVICE_REF, address), arm.parts[int(address) - 1])
    bst.manager.note_checks(
        bst.project,
        robot.id,
        SessionChecks(
            session_id=robot.id,
            parts=[
                PartCheck(
                    part_id=arm.parts[0],
                    root_id=arm.robot,
                    references=[
                        # listed from the config, and no rule compares a voltage with it
                        CheckReference(quantity="voltage", slot="limit", source="config"),
                        CheckReference(
                            quantity="current", slot="limit", source="config", judged=True
                        ),
                        CheckReference(
                            channel="servo1.position",
                            slot="nominal",
                            source="measured",
                            judged=True,
                        ),
                    ],
                ),
                PartCheck(part_id=arm.parts[1], root_id=arm.robot),
            ],
        ),
    )

    listed = _bst_ok(await bst.call(bst.alice, LIST_SESSIONS, {}))

    checks = {part["id"]: part["checks"] for part in _bst_rows(listed)[str(robot.id)]["parts"]}
    assert checks[str(arm.parts[0])] == {
        "references": {"config": 2, "measured": 1},
        "judged": 2,
        "unmet": 0,
    }
    assert checks[str(arm.parts[1])] == {"references": {}, "judged": 0, "unmet": 0}


async def test_a_part_held_only_against_an_unjudged_limit_has_nothing_judged(
    bst: _BstRig, db: AsyncSession
) -> None:
    arm = await _bst_arm(db, bst.project)
    robot, conn = await _bst_session(
        bst, bst.alice, BenchSubject(kind="robot", root_id=arm.robot, name="arm")
    )
    await _bst_stream(bst, conn, part_ref(DEVICE_REF, "1"), arm.parts[0])
    bst.manager.note_checks(
        bst.project,
        robot.id,
        SessionChecks(
            session_id=robot.id,
            parts=[
                PartCheck(
                    part_id=arm.parts[0],
                    root_id=arm.robot,
                    references=[CheckReference(quantity="voltage", slot="limit", source="config")],
                )
            ],
        ),
    )

    listed = _bst_ok(await bst.call(bst.alice, LIST_SESSIONS, {}))

    (part,) = _bst_rows(listed)[str(robot.id)]["parts"]
    assert part["checks"]["references"]["config"] >= 1
    assert part["checks"]["judged"] == 0
