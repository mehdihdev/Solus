"""SOLUSDEV-330 P4 review round 1, S1.1: a finding raised many times stays in its run.

The graph keeps a finding's latest 20 raises under `evidence.items`, each with its own window;
`RunFinding.occurrences` holds at most 16 (`MAX_OCCURRENCES`). The capture caps a finding's
windows before the model validates (the first, then the latest 15, as the cross-checkpoint merge
does) and logs what it cut, so the finding is never dropped as malformed. Nothing is stubbed:
the windows come from real raises (`raise_finding`) or the graph's own evidence merge.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta
from typing import Any

import pytest
from solus_api.checkers.interface import Severity
from solus_api.graph import kinds
from solus_api.graph.findings import FindingSpec, _merge_finding_evidence, raise_finding
from solus_api.livebench.runs import capture as capture_module
from solus_api.livebench.runs.models import RunSummary
from solus_api.livebench.runs.recording_types import MAX_OCCURRENCES, FindingOccurrence
from solus_api.models import Domain, GraphEntity, utcnow
from sqlalchemy.ext.asyncio import AsyncSession
from test_run_recording_service import _loaded, _part_session, _RrsRig
from test_run_recording_service import rig as rig
from test_run_subject import _hide, _lone_part

_TFOC_REF = "usb:OCCURRENCE-CAP-0001"
_TFOC_RULE = "sensor_frozen"


def _tfoc_window(at: datetime, n: int) -> dict[str, str]:
    """Raise `n`'s window: 5 µs, `10 * n` µs after `at` (all within the run's first 400 µs, so
    every one is over before any save reads it)."""
    start = at + timedelta(microseconds=10 * n)
    return {
        "window_start": start.isoformat(),
        "window_end": (start + timedelta(microseconds=5)).isoformat(),
    }


def _tfoc_occurrence(at: datetime, n: int) -> FindingOccurrence:
    start = at + timedelta(microseconds=10 * n)
    return FindingOccurrence(from_at=start, to_at=start + timedelta(microseconds=5))


def test_a_finding_whose_evidence_holds_20_windows_is_kept_with_16(
    caplog: pytest.LogCaptureFixture,
) -> None:
    session_id = uuid.uuid4()
    started = utcnow() - timedelta(minutes=5)
    info = RunSummary(
        id=uuid.uuid4(),
        robot_id=uuid.uuid4(),
        session_id=session_id,
        name="Recurring",
        origin="live",
        status="running",
        started_at=started,
    )
    evidence: dict[str, Any] = {}
    for n in range(40):  # the graph's own merge: the latest 20 raises under `items`
        raised = {"session_id": str(session_id), **_tfoc_window(started, n)}
        evidence = _merge_finding_evidence(evidence, raised) if evidence else raised
    row = GraphEntity(
        id=uuid.uuid4(),
        attrs={
            "rule_id": _TFOC_RULE,
            "subjects": [],
            "severity": "warning",
            "count": 40,
            "first_seen": started.isoformat(),
            "last_seen": (started + timedelta(seconds=40)).isoformat(),
            "evidence": evidence,
        },
    )
    caplog.set_level(logging.INFO)

    item = capture_module._run_finding(row, info, utcnow())

    assert item is not None
    assert len(item.occurrences) == MAX_OCCURRENCES
    assert item.occurrences[0] == _tfoc_occurrence(started, 20)  # the earliest the graph kept
    assert item.occurrences[1:] == [_tfoc_occurrence(started, n) for n in range(25, 40)]
    said = [record.getMessage() for record in caplog.records]
    assert not any("malformed" in line for line in said)
    assert f"run finding capped: run={info.id} finding={row.id} held=(20, 0)" in said


@pytest.mark.parametrize("count", [65, 70])
def test_a_finding_with_more_subjects_than_a_run_keeps_is_skipped_never_cut(
    count: int, caplog: pytest.LogCaptureFixture
) -> None:
    """Review round 2, T1.1: a cut could drop a hidden part's id, and visibility reads the stored
    subjects only; so such a finding is left out of the run (fail closed), logged."""
    session_id = uuid.uuid4()
    started = utcnow() - timedelta(minutes=1)
    info = RunSummary(
        id=uuid.uuid4(),
        robot_id=uuid.uuid4(),
        session_id=session_id,
        name="Wide",
        origin="live",
        status="running",
        started_at=started,
    )
    subjects = sorted(str(uuid.uuid4()) for _ in range(count))
    row = GraphEntity(
        id=uuid.uuid4(),
        attrs={
            "rule_id": _TFOC_RULE,
            "subjects": list(reversed(subjects)),
            "severity": "warning",
            "count": 1,
            "first_seen": started.isoformat(),
            "last_seen": utcnow().isoformat(),
            "evidence": {"session_id": str(session_id)},
        },
    )
    caplog.set_level(logging.INFO)

    item = capture_module._run_finding(row, info, utcnow())

    assert item is None
    said = [record.getMessage() for record in caplog.records]
    assert f"run finding skipped: run={info.id} finding={row.id} subjects={count}" in said


async def _tfoc_parts(db: AsyncSession, project: uuid.UUID, count: int) -> list[uuid.UUID]:
    """`count` parts of the project; the last one's id sorts after every other."""
    ids = [uuid.uuid4() for _ in range(count - 1)]
    ids.append(uuid.UUID("ffffffff-ffff-4fff-bfff-ffffffffffff"))
    for n, entity_id in enumerate(ids):
        db.add(
            GraphEntity(
                id=entity_id,
                project_id=project,
                kind=kinds.PART,
                domain=Domain.ELECTRICAL,
                origin="manual",
                name=f"sharer {n}",
            )
        )
    await db.flush()
    return ids


async def test_a_70_subject_finding_naming_a_hidden_part_is_in_the_run_for_nobody(
    rig: _RrsRig, db: AsyncSession
) -> None:
    """The wide finding names Alice's hidden board, sorted last (past any 64-subject cut): it is
    in nobody's run, Alice's included; a 10-subject finding of the same run is."""
    part = await _lone_part(db, rig.project, "wide board", "usb:OCCURRENCE-CAP-WIDE")
    sharers = await _tfoc_parts(db, rig.project, 69)
    await _hide(db, rig.alice.id, sharers[-1])
    session = await _part_session(rig, part)
    run = await rig.start([session.id], "Wide")
    started = rig.captures.active[run.id].info.started_at

    async def raised(subjects: list[uuid.UUID], n: int) -> uuid.UUID:
        spec = FindingSpec(
            rule_id=f"rail_sag_{n}",
            severity=Severity.WARNING,
            source="observer",
            headline="the rail sagged",
            subjects=subjects,
            evidence={"session_id": str(session.id), **_tfoc_window(started, n)},
            domain=Domain.ELECTRICAL,
            bucket=str(session.id),
        )
        finding = await raise_finding(db, rig.project, spec)
        await db.commit()
        return finding.id

    wide = await raised([part.id, *sharers], 1)
    narrow = await raised([part.id, *sharers[:9]], 2)
    await rig.stop(run_id=run.id)

    kept = {finding.finding_id for finding in (await _loaded(db, rig, run.id)).findings}
    assert narrow in kept
    assert wide not in kept


async def test_a_finding_raised_40_times_during_a_run_is_in_its_manifest(
    rig: _RrsRig, db: AsyncSession
) -> None:
    part = await _lone_part(db, rig.project, "recurring board", _TFOC_REF)
    session = await _part_session(rig, part)
    run = await rig.start([session.id], "Recurring")
    capture = rig.captures.active[run.id]
    started = capture.info.started_at
    assert utcnow() - started < timedelta(seconds=1)  # the windows are within the run

    async def raised(numbers: range) -> None:
        for n in numbers:
            spec = FindingSpec(
                rule_id=_TFOC_RULE,
                severity=Severity.WARNING,
                source="observer",
                headline="board.position froze",
                subjects=[part.id],
                evidence={"session_id": str(session.id), **_tfoc_window(started, n)},
                domain=Domain.ELECTRICAL,
                bucket=str(session.id),
            )
            await raise_finding(db, rig.project, spec)
        await db.commit()

    await raised(range(10))
    await rig.captures.persist(capture, final=False)  # a checkpoint sees the first ten
    await raised(range(10, 40))
    await rig.stop(run_id=run.id)

    (finding,) = (await _loaded(db, rig, run.id)).findings
    assert finding.count == 40
    assert len(finding.occurrences) == MAX_OCCURRENCES
    assert finding.occurrences[0] == _tfoc_occurrence(started, 0)
    assert finding.occurrences[1:] == [_tfoc_occurrence(started, n) for n in range(25, 40)]
