"""SOLUSDEV-330 P8-05: which links count (docs/api/bench-sessions.md section 13, `cad_node_id`
and `cad_link`; spec 1.10).

A link is a `same_as` edge between a hardware part and a live connector-origin mechanical node
the viewer may see: the fingerprint matcher's matched link (confidence at least 0.8), or the
manual confirmed edge `hardware.link_part` writes (origin `manual`, confidence 1.0, a
`USER_CONFIRMED` evidence entry). Either direction, de-duplicated by CAD node; the part side is
scoped too. `cad_node_id` and `subassembly` follow the same rule.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

import pytest
from fixtures.session_clocks import fixed_arrival_clock
from solus_api.graph import kinds
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.edges import write_edge
from solus_api.graph.read_scope import GraphReadScope, bind_scope, visibility_attrs
from solus_api.graph.resolver import DictEntityResolver
from solus_api.graph.telemetry import TelemetryPlumbing
from solus_api.linking.linker import LINK_ORIGIN, RELATION_SAME_AS
from solus_api.livebench import cad_links
from solus_api.livebench.bench_part_view_types import PartViewGroup, PartViewsOut
from solus_api.livebench.bench_part_views import part_views
from solus_api.livebench.bench_subassembly import subassemblies_of
from solus_api.livebench.bench_subject_types import BenchDeps
from solus_api.livebench.cad_links import (
    cad_links_of,
    counts_as_link,
    live_cad_links,
)
from solus_api.livebench.sessions import SessionManager
from solus_api.livebench.twin.twin_types import CadLinkOut
from solus_api.models import Domain, GraphEdge, GraphEntity, Project, Team
from solus_contracts.relations import EdgeEvidence, EvidenceKind
from sqlalchemy.ext.asyncio import AsyncSession
from test_sessions import T0

_TCL_ALICE, _TCL_BOB = uuid.uuid4(), uuid.uuid4()
_TCL_CONFIRMED = {"kind": "user_confirmed", "ref": "someone"}


def _tcl_id(low: bool) -> uuid.UUID:
    """A fresh id that sorts below (`low`) or above every other fresh id."""
    return uuid.UUID(("0" if low else "f") + uuid.uuid4().hex[1:])


async def _tcl_project(db: AsyncSession, name: str = "cad links") -> uuid.UUID:
    team = Team(name=name)
    db.add(team)
    await db.flush()
    project = Project(team_id=team.id, name=name)
    db.add(project)
    await db.flush()
    return project.id


async def _tcl_cad(
    db: AsyncSession,
    project: uuid.UUID,
    name: str = "bracket",
    *,
    node_id: uuid.UUID | None = None,
    assembly: bool = False,
    **attrs: Any,
) -> uuid.UUID:
    """One CAD node as a connector writes it."""
    node = GraphEntity(
        id=node_id or uuid.uuid4(),
        project_id=project,
        kind=kinds.PART,
        domain=Domain.MECHANICAL,
        origin="connector",
        name=name,
        attrs={"is_assembly": assembly, **attrs},
    )
    db.add(node)
    await db.flush()
    return node.id


async def _tcl_part(
    db: AsyncSession,
    project: uuid.UUID,
    name: str = "servo A",
    *,
    part_id: uuid.UUID | None = None,
    **attrs: Any,
) -> uuid.UUID:
    """One hardware part as onboarding writes it: manual, electrical, no source."""
    part = GraphEntity(
        id=part_id or uuid.uuid4(),
        project_id=project,
        kind=kinds.PART,
        domain=Domain.ELECTRICAL,
        origin="manual",
        name=name,
        attrs=attrs,
    )
    db.add(part)
    await db.flush()
    return part.id


async def _tcl_manual(
    db: AsyncSession,
    project: uuid.UUID,
    part: uuid.UUID,
    cad: uuid.UUID,
    *,
    confirmed: bool = True,
    part_first: bool = True,
) -> None:
    """The edge `hardware.link_part` writes (part to CAD node), or the other way round."""
    evidence = [EdgeEvidence(kind=EvidenceKind.USER_CONFIRMED, ref=str(_TCL_ALICE))]
    await write_edge(
        db,
        project_id=project,
        src_id=part if part_first else cad,
        dst_id=cad if part_first else part,
        relation_type=RELATION_SAME_AS,
        origin="manual",
        confidence=1.0,
        evidence=evidence if confirmed else [],
        created_by=_TCL_ALICE,
    )


async def _tcl_fingerprint(
    db: AsyncSession, project: uuid.UUID, part: uuid.UUID, cad: uuid.UUID
) -> None:
    """The identity link the fingerprint matcher writes, CAD node to part."""
    db.add(
        GraphEdge(
            project_id=project,
            src_id=cad,
            dst_id=part,
            relation_type=RELATION_SAME_AS,
            domain_pair="electrical<->mechanical",
            origin=LINK_ORIGIN,
            confidence=0.9,
            attrs={"matched": True, "canonical_id": str(uuid.uuid4())},
        )
    )
    await db.flush()


async def _tcl_views(
    db: AsyncSession, project: uuid.UUID, viewer: uuid.UUID = _TCL_ALICE
) -> PartViewsOut:
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), DictEntityResolver({}))
    manager = SessionManager(plumbing, clock=fixed_arrival_clock(T0))
    deps = BenchDeps(
        local=None, settings=None, manager=manager, captures=None, artifacts=None, hub=None
    )
    return await part_views(db, deps, project, viewer)


def _tcl_row_of(out: PartViewsOut, part: uuid.UUID) -> tuple[uuid.UUID | None, Any]:
    (row,) = [row for row in out.parts if row.entity_id == part]
    return row.cad_node_id, row.cad_link


async def _tcl_links(
    db: AsyncSession, project: uuid.UUID, *parts: uuid.UUID, viewer: uuid.UUID = _TCL_ALICE
) -> dict[uuid.UUID, CadLinkOut]:
    with bind_scope(GraphReadScope(project, viewer_id=viewer)):
        return await cad_links_of(db, project, parts)


# ------------------------------------------------------------------------------ the predicate


@pytest.mark.parametrize(
    ("origin", "confidence", "attrs", "counts"),
    [
        (LINK_ORIGIN, 0.8, {"matched": True}, True),
        (LINK_ORIGIN, 1.0, {"matched": True}, True),
        (LINK_ORIGIN, 0.79, {"matched": True}, False),
        (LINK_ORIGIN, 0.9, {"matched": False}, False),
        (LINK_ORIGIN, 0.9, {}, False),
        (LINK_ORIGIN, float("nan"), {"matched": True}, False),
        (LINK_ORIGIN, 1.5, {"matched": True}, False),
        ("manual", 1.0, {"evidence": [_TCL_CONFIRMED]}, True),
        ("manual", 1.0, {"evidence": [{"kind": "config", "ref": "x"}, _TCL_CONFIRMED]}, True),
        ("manual", 0.99, {"evidence": [_TCL_CONFIRMED]}, False),
        ("manual", 1.0, {"evidence": []}, False),
        ("manual", 1.0, {"evidence": [{"kind": "config", "ref": "x"}]}, False),
        ("manual", 1.0, {"evidence": "user_confirmed"}, False),
        ("manual", 1.0, {"evidence": ["user_confirmed"]}, False),
        ("manual", 1.0, {}, False),
        ("inferred", 1.0, {"matched": True, "evidence": [_TCL_CONFIRMED]}, False),
        ("connector", 1.0, {"matched": True}, False),
        (LINK_ORIGIN, "0.9", {"matched": True}, False),
        (LINK_ORIGIN, 0.9, None, False),
        (LINK_ORIGIN, True, {"matched": True}, False),
    ],
)
def test_the_predicate_takes_a_matched_fingerprint_link_or_a_confirmed_manual_one(
    origin: str, confidence: Any, attrs: Any, counts: bool
) -> None:
    assert counts_as_link(origin, confidence, attrs) is counts


# ------------------------------------------------------------------------------ manual links


@pytest.mark.parametrize("part_low", [True, False], ids=["part-id-below", "part-id-above"])
@pytest.mark.parametrize("part_first", [True, False], ids=["part-to-cad", "cad-to-part"])
async def test_a_confirmed_manual_link_names_the_cad_node_and_reads_live(
    db: AsyncSession, part_low: bool, part_first: bool
) -> None:
    project = await _tcl_project(db)
    part = await _tcl_part(db, project, part_id=_tcl_id(part_low))
    cad = await _tcl_cad(db, project, "elbow bracket", node_id=_tcl_id(not part_low))
    assert (part < cad) is part_low
    await _tcl_manual(db, project, part, cad, part_first=part_first)

    cad_node_id, cad_link = _tcl_row_of(await _tcl_views(db, project), part)

    assert cad_node_id == cad
    assert cad_link == CadLinkOut(state="live", cad_node_id=cad, name="elbow bracket")


async def test_a_manual_edge_with_no_user_confirmed_evidence_is_no_link(
    db: AsyncSession,
) -> None:
    project = await _tcl_project(db)
    part = await _tcl_part(db, project)
    cad = await _tcl_cad(db, project)
    await _tcl_manual(db, project, part, cad, confirmed=False)

    assert _tcl_row_of(await _tcl_views(db, project), part) == (None, None)
    assert await _tcl_links(db, project, part) == {}


async def test_a_matched_fingerprint_link_counts_as_before(db: AsyncSession) -> None:
    project = await _tcl_project(db)
    part = await _tcl_part(db, project)
    cad = await _tcl_cad(db, project, "wrist plate")
    await _tcl_fingerprint(db, project, part, cad)

    assert _tcl_row_of(await _tcl_views(db, project), part) == (
        cad,
        CadLinkOut(state="live", cad_node_id=cad, name="wrist plate"),
    )


async def test_a_fingerprint_and_a_manual_link_to_one_node_are_one_link(
    db: AsyncSession,
) -> None:
    project = await _tcl_project(db)
    part = await _tcl_part(db, project)
    cad = await _tcl_cad(db, project)
    await _tcl_fingerprint(db, project, part, cad)
    await _tcl_manual(db, project, part, cad)

    links = await live_cad_links(db, GraphReadScope(project, viewer_id=_TCL_ALICE), [part])

    assert links == {part: (cad,)}
    assert _tcl_row_of(await _tcl_views(db, project), part)[0] == cad


async def test_a_part_with_two_cad_nodes_has_none(db: AsyncSession) -> None:
    project = await _tcl_project(db)
    part = await _tcl_part(db, project)
    first, second = await _tcl_cad(db, project, "one"), await _tcl_cad(db, project, "two")
    await _tcl_fingerprint(db, project, part, first)
    await _tcl_manual(db, project, part, second)

    links = await live_cad_links(db, GraphReadScope(project, viewer_id=_TCL_ALICE), [part])

    assert set(links[part]) == {first, second}
    assert _tcl_row_of(await _tcl_views(db, project), part) == (None, None)


# ------------------------------------------------------------------------------ who sees what


async def test_a_cad_node_hidden_from_the_viewer_gives_none(db: AsyncSession) -> None:
    project = await _tcl_project(db)
    part = await _tcl_part(db, project)
    kept_out = visibility_attrs(in_graph=False, onboarded_by=_TCL_BOB)
    cad = await _tcl_cad(db, project, "secret bracket", **kept_out)
    await _tcl_manual(db, project, part, cad)

    assert _tcl_row_of(await _tcl_views(db, project), part) == (None, None)
    assert await _tcl_links(db, project, part) == {}
    theirs = _tcl_row_of(await _tcl_views(db, project, _TCL_BOB), part)
    assert theirs == (cad, CadLinkOut(state="live", cad_node_id=cad, name="secret bracket"))


async def test_a_part_hidden_from_the_viewer_is_no_link_for_that_viewer(
    db: AsyncSession,
) -> None:
    project = await _tcl_project(db)
    kept_out = visibility_attrs(in_graph=False, onboarded_by=_TCL_ALICE)
    part = await _tcl_part(db, project, "private servo", **kept_out)
    cad = await _tcl_cad(db, project)
    await _tcl_manual(db, project, part, cad)

    hers = GraphReadScope(project, viewer_id=_TCL_ALICE)
    his = GraphReadScope(project, viewer_id=_TCL_BOB)

    assert await live_cad_links(db, hers, [part]) == {part: (cad,)}
    assert await live_cad_links(db, his, [part]) == {}
    assert await _tcl_links(db, project, part, viewer=_TCL_BOB) == {}
    with bind_scope(his):
        assert await subassemblies_of(db, project, [part]) == {part: (None, None)}
    assert part not in {row.entity_id for row in (await _tcl_views(db, project, _TCL_BOB)).parts}


async def test_another_teams_edge_never_counts(db: AsyncSession) -> None:
    """An edge row of another project that names this project's part counts for no one."""
    project = await _tcl_project(db)
    other = await _tcl_project(db, "another team")
    part = await _tcl_part(db, project)
    theirs = await _tcl_cad(db, other, "their bracket")
    db.add(
        GraphEdge(
            project_id=other,
            src_id=part,
            dst_id=theirs,
            relation_type=RELATION_SAME_AS,
            domain_pair="electrical<->mechanical",
            origin="manual",
            confidence=1.0,
            attrs={"evidence": [_TCL_CONFIRMED]},
        )
    )
    await db.flush()

    assert await live_cad_links(db, GraphReadScope(project), [part]) == {}
    assert await live_cad_links(db, GraphReadScope(other), [part]) == {}
    assert await _tcl_links(db, project, part) == {}
    assert _tcl_row_of(await _tcl_views(db, project), part) == (None, None)


async def test_the_subassembly_follows_the_manual_link(db: AsyncSession) -> None:
    project = await _tcl_project(db)
    leaf = await _tcl_cad(db, project, "elbow bracket")
    arm = await _tcl_cad(db, project, "Arm", assembly=True)
    top = await _tcl_cad(db, project, "Rover", assembly=True)
    for child, parent in ((leaf, arm), (arm, top)):
        db.add(
            GraphEdge(
                project_id=project,
                src_id=child,
                dst_id=parent,
                relation_type="part_of",
                domain_pair="mechanical<->mechanical",
                origin="connector",
            )
        )
    part = await _tcl_part(db, project)
    await _tcl_manual(db, project, part, leaf)

    with bind_scope(GraphReadScope(project, viewer_id=_TCL_ALICE)):
        found = await subassemblies_of(db, project, [part])

    assert found == {part: (leaf, PartViewGroup(id=arm, name="Arm"))}
    (row,) = [row for row in (await _tcl_views(db, project)).parts if row.entity_id == part]
    assert row.subassembly == PartViewGroup(id=arm, name="Arm")


async def test_past_the_row_cap_no_link_is_named_and_the_log_says_why(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    project = await _tcl_project(db)
    first, second = await _tcl_part(db, project, "one"), await _tcl_part(db, project, "two")
    for part in (first, second):
        await _tcl_manual(db, project, part, await _tcl_cad(db, project))
    monkeypatch.setattr(cad_links, "_CL_ROWS", 1)

    with caplog.at_level(logging.WARNING, logger="solus.livebench.cad_links"):
        assert await live_cad_links(db, GraphReadScope(project), [first, second]) == {}
        assert await _tcl_links(db, project, first, second) == {}

    assert "too many identity links" in caplog.text
    assert str(project) in caplog.text


async def test_nothing_asked_reads_nothing(db: AsyncSession) -> None:
    project = await _tcl_project(db)

    assert await live_cad_links(db, GraphReadScope(project), []) == {}
    assert await _tcl_links(db, project) == {}
