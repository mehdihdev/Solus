"""SOLUSDEV-330 P2-06, review fixes: the findings of the bench block (docs/api/API-implementation.md
§11, "The bench block").

- A root's open findings are read to the end, the ranked severities first, so an old critical
  finding is listed whatever was raised since, and `more_findings` counts everything left out
  that the viewer may read (never a finding of hardware hidden from them).
- A finding notice's own finding is pinned: listed first, the last thing the block gives up
  (after the parts, the other findings and the subject names), and under the same
  hidden-subject rule as every other.

Sessions run on the real session manager over a fake connection, as in `test_bench_context.py`.
"""

from __future__ import annotations

import uuid

import pytest
from fixtures.fake_arm import seed_fake_arm
from solus_api.agent import bench_context
from solus_api.agent.bench_context import bench_context_block, load_bench_context
from solus_api.agent.bench_context_types import (
    BENCH_BLOCK_CAP,
    MAX_CONTEXT_FINDINGS,
    BenchScreenContext,
)
from solus_api.checkers.interface import Severity
from solus_api.graph.read_scope import visibility_attrs
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_context import (
    _BCX_ALICE,
    _BCX_BOB,
    _BCX_LONE_NAME,
    _BCX_LONE_REF,
    _BCX_NONCE,
    _bcx_body,
    _bcx_deps,
    _bcx_entity,
    _bcx_project,
    _bcx_raised,
    _bcx_rig,
    _bcx_started,
    _bcx_worst,
)


async def test_a_critical_finding_older_than_a_page_is_listed_first_and_the_rest_counted(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One critical finding raised before 110 notes on the same root: it is listed first and
    the 95 left out are all counted, also when the read takes several pages. Past the page
    bound the ranked severities are still whole and `more_findings` is a floor."""
    project = await _bcx_project(db)
    robot, parts = await _bcx_rig(db, project, 2)
    deps = _bcx_deps({})
    await _bcx_started(deps, project, robot, _BCX_ALICE)
    critical = await _bcx_raised(
        db, project, [parts[0]], severity=Severity.CRITICAL, rule="r.old", minute=0
    )
    for n in range(110):
        await _bcx_raised(
            db, project, [parts[1]], severity=Severity.INFO, rule=f"r.info.{n}", minute=n + 1
        )

    whole = await load_bench_context(db, deps, project, _BCX_ALICE)
    monkeypatch.setattr(bench_context, "_BCX_PAGE", 30)  # four pages reach the end
    paged = await load_bench_context(db, deps, project, _BCX_ALICE)
    monkeypatch.setattr(bench_context, "_BCX_PAGE", 25)  # four pages stop at 100 of 111
    bounded = await load_bench_context(db, deps, project, _BCX_ALICE)

    for context in (whole, paged, bounded):
        assert context.findings[0].id == critical
        assert len(context.findings) == MAX_CONTEXT_FINDINGS
    assert whole.more_findings == paged.more_findings == 111 - MAX_CONTEXT_FINDINGS
    assert whole.findings == paged.findings
    # The newest 100 notes and the critical one were read: a floor under the true 95.
    assert bounded.more_findings == 101 - MAX_CONTEXT_FINDINGS


async def test_more_findings_never_counts_a_finding_of_hardware_hidden_from_the_viewer(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The count is made of the findings the viewer may read, page after page: 30 findings
    that also blame a part its onboarder keeps out of the graph are in her count and in no
    teammate's."""
    monkeypatch.setattr(bench_context, "_BCX_PAGE", 20)
    project = await _bcx_project(db)
    arm = await seed_fake_arm(db, project, user_id=None)
    kept_out = visibility_attrs(in_graph=False, onboarded_by=_BCX_ALICE)
    lone = await _bcx_entity(db, project, _BCX_LONE_NAME, ref=_BCX_LONE_REF, **kept_out)
    deps = _bcx_deps({})
    await _bcx_started(deps, project, arm.robot, _BCX_ALICE)
    for n in range(20):
        await _bcx_raised(db, project, [arm.parts[0]], rule=f"r.seen.{n}", minute=n)
    for n in range(30):
        await _bcx_raised(db, project, [arm.parts[1], lone], rule=f"r.mixed.{n}", minute=n)

    owner = await load_bench_context(db, deps, project, _BCX_ALICE)
    teammate = await load_bench_context(db, deps, project, _BCX_BOB)

    assert (len(owner.findings), owner.more_findings) == (MAX_CONTEXT_FINDINGS, 34)
    assert (len(teammate.findings), teammate.more_findings) == (MAX_CONTEXT_FINDINGS, 4)
    assert str(lone) not in teammate.model_dump_json()


async def test_a_pinned_finding_is_listed_first_and_survives_the_cut(db: AsyncSession) -> None:
    """Seventeen open warnings on the bench's root: the newest is the one left out, unless a
    notice pinned it. Pinned, it is listed first, once, and the oldest of the rest follow."""
    project = await _bcx_project(db)
    robot, parts = await _bcx_rig(db, project, 1)
    deps = _bcx_deps({})
    await _bcx_started(deps, project, robot, _BCX_ALICE)
    raised = [await _bcx_raised(db, project, parts, rule=f"r.{n}", minute=n) for n in range(17)]
    newest = raised[-1]

    plain = await load_bench_context(db, deps, project, _BCX_ALICE)
    pinned = await load_bench_context(db, deps, project, _BCX_ALICE, pinned=newest)
    listed = await load_bench_context(db, deps, project, _BCX_ALICE, pinned=raised[3])

    assert [finding.id for finding in plain.findings] == raised[:16]
    assert [finding.id for finding in pinned.findings] == [newest, *raised[:15]]
    assert [finding.id for finding in listed.findings] == [raised[3], *raised[:3], *raised[4:16]]
    assert plain.more_findings == pinned.more_findings == listed.more_findings == 1


async def test_a_pinned_finding_on_no_live_session_is_listed_under_the_same_rules(
    db: AsyncSession,
) -> None:
    """With nothing live on the bench the block lists the pinned finding alone. Not for a
    viewer one of its subjects is hidden from, and never one that is closed, gone, or
    another project's."""
    project, elsewhere = await _bcx_project(db), await _bcx_project(db)
    part = await _bcx_entity(db, project, "servo A")
    kept_out = visibility_attrs(in_graph=False, onboarded_by=_BCX_ALICE)
    lone = await _bcx_entity(db, project, _BCX_LONE_NAME, ref=_BCX_LONE_REF, **kept_out)
    far_part = await _bcx_entity(db, elsewhere, "far servo")
    deps = _bcx_deps({})
    seen = await _bcx_raised(db, project, [part], rule="r.seen")
    hidden = await _bcx_raised(db, project, [part, lone], rule="r.hidden")
    closed = await _bcx_raised(db, project, [part], rule="r.closed", status="resolved")
    far = await _bcx_raised(db, elsewhere, [far_part], rule="r.far")

    async def listed(viewer: uuid.UUID, pinned: uuid.UUID | None) -> list[uuid.UUID]:
        context = await load_bench_context(db, deps, project, viewer, pinned=pinned)
        assert context.more_findings == 0 and context.sessions == []
        return [finding.id for finding in context.findings]

    assert await listed(_BCX_ALICE, None) == []
    assert await listed(_BCX_ALICE, seen) == [seen]
    assert await listed(_BCX_BOB, seen) == [seen]
    assert await listed(_BCX_ALICE, hidden) == [hidden]
    assert await listed(_BCX_BOB, hidden) == []
    for nothing in (closed, far, part, uuid.uuid4()):
        assert await listed(_BCX_ALICE, nothing) == []


def test_a_pinned_finding_is_the_last_finding_the_block_gives_up() -> None:
    """The pinned finding is the first listed, and findings go from the end: in the largest
    context the types allow the block drops findings and still holds the pinned one."""
    worst = _bcx_worst()
    pinned = worst.findings[0].id

    payload = _bcx_body(bench_context_block(_BCX_NONCE, worst))

    assert 0 < len(payload["findings"]) < MAX_CONTEXT_FINDINGS
    assert payload["findings"][0]["id"] == str(pinned)


def _bcx_pinned_and_long_names() -> BenchScreenContext:
    """One small pinned finding with no part, and four sessions with no part whose names encode
    to twelve characters a character: the names alone pass the cap, three of them and the
    finding do not."""
    worst = _bcx_worst(name="\U0001f916" * 80)
    small = {"rule_id": "r.hot", "severity": "warning", "headline": "servo hot", "parts": []}
    pinned = worst.findings[0].model_copy(update=small)
    bare = [session.model_copy(update={"parts": []}) for session in worst.sessions]
    return worst.model_copy(update={"findings": [pinned], "sessions": bare})


def test_a_pinned_finding_outlasts_the_subject_names() -> None:
    """The first finding is the last thing given up: when taking one subject name off makes
    room, the name goes (the last session's) and the finding SOL was told about stays."""
    context = _bcx_pinned_and_long_names()

    block = bench_context_block(_BCX_NONCE, context)

    assert len(block.split("\n")[1]) <= BENCH_BLOCK_CAP
    payload = _bcx_body(block)
    assert [finding["id"] for finding in payload["findings"]] == [str(context.findings[0].id)]
    assert payload["more_findings"] == 0
    named = [session["subject_name"] is not None for session in payload["sessions"]]
    assert named == [True, True, True, False]


def test_the_first_finding_goes_once_no_subject_name_is_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Under a cap that holds the sessions with no name and nothing more, every name goes and
    then the first finding, which is counted."""
    context = _bcx_pinned_and_long_names()
    unnamed = [session.model_copy(update={"subject_name": None}) for session in context.sessions]
    least = context.model_copy(update={"findings": [], "more_findings": 1, "sessions": unnamed})
    least_block = bench_context_block(_BCX_NONCE, least)
    monkeypatch.setattr(bench_context, "BENCH_BLOCK_CAP", len(least_block.split("\n")[1]))

    block = bench_context_block(_BCX_NONCE, context)

    assert block == least_block
