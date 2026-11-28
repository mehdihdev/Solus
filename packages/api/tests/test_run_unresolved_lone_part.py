"""SOLUSDEV-330 P1: recording a lone part's session before its part has resolved (a silent or
rebooting board) is `409 nothing_to_record` (docs/api/bench-runs.md, "Recording"), with or
without the part named as `robot_id`, never `404`; once a packet resolves it records."""

from __future__ import annotations

from solus_api.livebench.bench_subject_types import BenchSubject
from solus_api.livebench.runs.models import RunSubject
from sqlalchemy.ext.asyncio import AsyncSession
from test_run_recording_service import (
    _RRS_LONE_REF,
    _events,
    _refusal,
    _RrsRig,
    _session,
    _stream,
    rig,
)
from test_run_subject import _lone_part

__all__ = ["rig"]  # the fixture, imported for pytest


async def test_a_lone_part_session_with_nothing_resolved_is_nothing_to_record(
    rig: _RrsRig, db: AsyncSession
) -> None:
    part = await _lone_part(db, rig.project, ref=_RRS_LONE_REF)
    subject = BenchSubject(kind="part", root_id=part.id, name=part.name)
    bench = await _session(rig, subject, provider="hardware")
    assert (bench.part_ids, bench.subject and bench.subject.kind) == ([], "part")

    assert await _refusal(rig.start([bench.id])) == (409, "nothing_to_record")
    assert await _refusal(rig.start([bench.id], robot_id=part.id)) == (409, "nothing_to_record")
    assert rig.captures.active == {}
    assert await _events(db, rig, "bench.run_started") == []

    await _stream(rig, bench.id, _RRS_LONE_REF, part.id, **{"board.position": 0.0})
    started = await rig.start([bench.id])

    assert started.subject == RunSubject(kind="part", root_id=part.id, part_ids=[part.id])
