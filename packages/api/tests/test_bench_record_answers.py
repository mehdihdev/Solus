"""SOLUSDEV-330 P1 fixes: what SOL's `bench.record` answers (agent/tools/bench_session_tools.py;
docs/api/bench-tools.md §2, docs/api/bench-runs.md "Recording" and "Per viewer").

- Its answer is the run's summary as the member may read it: a part hidden from them is not
  counted in `subject.parts`.
- Recording a lone part's session before its first packet resolves is the service's
  `409 nothing_to_record`. The tool answers it as its typed refusal `unavailable`, in the
  service's one sentence, and never raises.

The bench is the session tools' own rig: a real session manager and capture manager over the
test database, no device opened.
"""

from __future__ import annotations

import uuid

from solus_api.agent.tools.bench_tool_types import RECORD
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.graph import kinds
from solus_api.livebench.bench_subject_types import BenchSubject
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import RunManifest, RunSummary
from solus_api.livebench.runs.snapshot import NOTHING_TO_RECORD
from solus_api.models import utcnow
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_run_tools import _brt_entity, _brt_part, _brt_robot_subject
from test_bench_session_tools import (
    _bst_code,
    _bst_error,
    _bst_events,
    _bst_lone_part,
    _bst_ok,
    _bst_run_status,
    _bst_session,
    _bst_stream,
    _BstRig,
)
from test_bench_session_tools import bst as bst
from test_run_subject import _hide


async def _bra_lost_run(bst: _BstRig, db: AsyncSession, hidden_from_bob: bool) -> uuid.UUID:
    """A robot run Alice recorded whose record still says `running` and whose capture is gone
    (the API restarted). It recorded two parts; with `hidden_from_bob` Alice has since kept one
    of them out of the graph."""
    robot = await _brt_entity(db, bst.project, "arm", kinds.PHYSICAL_ROBOT)
    elbow = await _brt_entity(db, bst.project, "elbow")
    grip = await _brt_entity(db, bst.project, "gripper")
    if hidden_from_bob:
        await _hide(db, bst.alice, grip)
    parts = [_brt_part(elbow, "elbow", "arm/elbow"), _brt_part(grip, "gripper", "arm/grip")]
    subject = _brt_robot_subject(robot, parts)
    started = utcnow()
    info = RunSummary.model_validate(
        {
            "id": uuid.uuid4(),
            "robot_id": robot,
            "subject": subject,
            "name": "Sweep",
            "origin": "live",
            "status": "running",
            "started_at": started,
        }
    )
    manifest = RunManifest.model_validate(
        {
            "robot_id": robot,
            "subject": subject,
            "started_at": started,
            "parts": [part.model_dump() for part in parts],
        }
    )
    record = run_store.new_record(bst.project, info, bst.alice)
    db.add(record)
    await db.flush()
    await run_store.save(db, bst.captures.artifacts, record, info, manifest, bst.alice, final=False)
    return info.id


async def test_bench_record_counts_only_the_parts_the_member_may_see(
    bst: _BstRig, db: AsyncSession
) -> None:
    """Bob stops a run that recorded a part Alice has since kept out of the graph. His answer
    counts the one part he may see; hers counts both. A run with nothing hidden counts both
    for him too."""
    hidden = await _bra_lost_run(bst, db, hidden_from_bob=True)
    plain = await _bra_lost_run(bst, db, hidden_from_bob=False)

    his = _bst_ok(await bst.call(bst.bob, RECORD, {"action": "stop", "run_id": str(hidden)}))
    hers = _bst_ok(await bst.call(bst.alice, RECORD, {"action": "stop", "run_id": str(hidden)}))
    his_plain = _bst_ok(await bst.call(bst.bob, RECORD, {"action": "stop", "run_id": str(plain)}))

    assert (his["run_id"], his["status"]) == (str(hidden), "interrupted")
    assert his["subject"]["parts"] == 1
    assert hers["subject"]["parts"] == 2
    assert his_plain["subject"]["parts"] == 2
    assert await _bst_run_status(db, str(hidden)) == "interrupted"


async def test_bench_record_answers_nothing_to_record_as_a_typed_refusal(
    bst: _BstRig, db: AsyncSession
) -> None:
    """A lone part's session whose board has sent nothing yet: the start is refused as
    `unavailable` (never `not_found`), in the service's sentence on one line, by name and by
    "my sessions". Nothing is recorded. Once a packet resolves, the same call records."""
    serial = uuid.uuid4().hex[:10].upper()
    part = await _bst_lone_part(db, bst.project, "silent board", serial)
    subject = BenchSubject(kind="part", root_id=part, name="silent board")
    record, conn = await _bst_session(bst, bst.alice, subject)
    named = {"action": "start", "session_ids": [str(record.id)]}

    refusals = [
        await bst.call(bst.alice, RECORD, named),
        await bst.call(bst.alice, RECORD, {"action": "start"}),
    ]

    for refused in refusals:
        assert _bst_code(refused) is ToolErrorCode.UNAVAILABLE
        message = _bst_error(refused).message
        assert message == NOTHING_TO_RECORD and "\n" not in message
    assert bst.captures.active == {}
    assert "bench.run_started" not in await _bst_events(db)

    await _bst_stream(bst, conn, f"usb:{serial}", part)
    started = _bst_ok(await bst.call(bst.alice, RECORD, named))

    assert (started["status"], started["subject"]["kind"]) == ("running", "part")
    assert started["subject"]["parts"] == 1
