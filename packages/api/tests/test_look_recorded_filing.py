"""SOLUSDEV-330 recordings review round 1 (`recording_judge._rj_cut`), for a recorded look: the
recorder's look finding is filed into the run on the recorded span AND the look's wall clock.

`raise_finding` stamps the row's `first_seen`/`last_seen` with the wall clock, while the look's
window sits at the recorded moment. The filing's span starts at the earlier of the recorded start
and the look's own time (the row's `first_seen`) and ends at the later of now and the recorded
end, so a recording ahead of the server's clock, or rebased long ago, keeps its look.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Final

import pytest
from solus_api.graph import kinds
from solus_api.livebench.looks.look_evidence import keep_look
from solus_api.livebench.looks.look_recorded import file_look_finding
from solus_api.livebench.looks.look_types import (
    LookConcern,
    LookRequest,
    LookResult,
    LookStill,
    OfferedPart,
)
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import RunFinding, RunManifest, RunSummary
from test_look_scheduler import _tlsc_jpeg, _TlscRig, tlsc
from test_recorded_run_reader import _trd_entity
from test_run_file_routes import _trf_manifest

__all__ = ["tlsc"]  # the rig's fixture, used here by name

_TLRF_TTL: Final = 3600
_TLRF_LENGTH: Final = timedelta(seconds=20)
_TLRF_AT: Final = timedelta(seconds=10)


async def _tlrf_run(rig: _TlscRig, start: datetime) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """Alice's ended recording of a real session from `start` for 20 s: its id, its robot, its
    camera part."""
    async with rig.maker() as db:
        robot = await _trd_entity(db, rig.project, "rig", kinds.PHYSICAL_ROBOT)
        camera = await _trd_entity(db, rig.project, "cam", kinds.PART)
        stated = _trf_manifest(robot, [], []).model_copy(update={"started_at": start})
        manifest = RunManifest.model_validate(stated.model_dump(mode="json"))
        info = RunSummary.model_validate(
            {"id": uuid.uuid4(), "robot_id": robot, "name": "filing", "origin": "live",
             "status": "completed", "started_at": start, "ended_at": start + _TLRF_LENGTH,
             "subject": manifest.model_dump(mode="json")["subject"]}
        )  # fmt: skip
        record = run_store.new_record(rig.project, info, rig.alice_id, real=True)
        db.add(record)
        await db.flush()
        await run_store.save(db, rig.app.state.artifact_store, record, info, manifest,
                             rig.alice_id, final=True)  # fmt: skip
        await db.commit()
        return info.id, robot, camera


async def _tlrf_filed(
    rig: _TlscRig, start: datetime
) -> tuple[uuid.UUID, datetime, list[RunFinding]]:
    """The recorder's look at `start + 10 s` raised and filed: its finding, the moment, and the
    stored manifest's rows of it."""
    run, robot, camera = await _tlrf_run(rig, start)
    moment = start + _TLRF_AT
    cam = OfferedPart("P1", camera, "cam")
    jpeg = _tlsc_jpeg((320, 180))
    request = LookRequest(
        project_id=rig.project, team_id=rig.team_id, billed_user=rig.alice_id, bucket=run,
        recorded=True, recording_run=None, camera=cam, offered=(cam,), moment=moment,
        stills=(LookStill(at_us=0, jpeg=jpeg, width=320, height=180),), numbers={}, scan=None,
        question=None, trigger="asked", root_id=robot,
    )  # fmt: skip
    result = LookResult("raised", "a loose cable", LookConcern(part="P1", what="check it"), 1, True)
    store = rig.app.state.artifact_store
    async with rig.maker() as db:
        finding = await keep_look(db, store, request, result, look_id=uuid.uuid4())
        assert finding is not None
        filed = await file_look_finding(
            db, store, project_id=rig.project, run_id=run, finding_id=finding,
            asker=rig.alice_id, ttl=_TLRF_TTL,
        )  # fmt: skip
        assert filed is True
        entity = await run_store.record(db, rig.project, run)
        stored = await run_store.load(db, store, entity, rig.alice_id, _TLRF_TTL)
    return finding, moment, [f for f in stored.findings if f.finding_id == finding]


@pytest.mark.parametrize(
    "offset",
    [timedelta(hours=2), timedelta(days=-30), timedelta(days=-4)],
    ids=["two_hours_ahead", "rebased_30_days_ago", "ordinary"],
)
async def test_the_recorders_look_is_filed_with_its_window_at_the_recorded_moment(
    tlsc: _TlscRig, offset: timedelta
) -> None:
    start = datetime.now(UTC).replace(microsecond=0) + offset

    finding, moment, rows = await _tlrf_filed(tlsc, start)

    (row,) = rows
    assert row.finding_id == finding
    occurrences = row.occurrences
    assert len(occurrences) == 1
    assert occurrences[0].from_at <= moment <= occurrences[0].to_at
