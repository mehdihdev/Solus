"""SOLUSDEV-330 P3-04: the brain names on a presented session's link rows (spec section 1.9,
docs/api/bench-sessions.md section 7 `links`).

A row's `brain_id` is the live endpoint brain its `device_ref` names, as the bound viewer may
see it; a host-stamped row's `label` is the one reviewed host computer above that endpoint. The
host attach is seeded as `host_topology._persist` writes it: the host brain, its USB bus and the
two edges, through `write_edge` with `managed_by=HOST_MARKER`.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from solus_api.graph import kinds
from solus_api.graph.edges import write_edge
from solus_api.graph.read_scope import GraphReadScope, bind_scope, visibility_attrs
from solus_api.hardware.topology import (
    HOST_MARKER,
    RELATION,
    endpoint_id,
    host_brain_id,
    serving,
)
from solus_api.livebench.bench_session_service import _presented
from solus_api.livebench.bench_subject_types import BenchDeps
from solus_api.livebench.session_link_brains import LinkBrain, link_brains
from solus_api.models import Domain, GraphEdge, GraphEntity, utcnow
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from test_bench_subjects import ALICE_ID, BOB_ID, _sub_manager, _sub_project, _sub_record

_TLB_REF = "usb:BOARD-0001"
_TLB_HOST = "bench computer"


def _tlb_clock(stamped_by: str) -> dict[str, Any]:
    """A full seven-key link clock (spec 1.1), as a dumped row carries it."""
    return {
        "state": "host" if stamped_by == "host" else "as_sent",
        "basis": "wall",
        "stamped_by": stamped_by,
        "offset_ms": 0.0,
        "jitter_ms": None,
        "method": None,
        "measured_at": None,
    }


def _tlb_row(ref: str | None, stamped_by: str | None = "host") -> dict[str, Any]:
    """One dumped link row of `ref`; `stamped_by` None is a row with no clock yet."""
    return {
        "source": ref or "raw-x",
        "device_ref": ref,
        "brain_id": None,
        "label": None,
        "status": "connected",
        "packets": 3,
        "clock": None if stamped_by is None else _tlb_clock(stamped_by),
        "resolved": ref is not None,
    }


async def _tlb_brain(
    db: AsyncSession, project: uuid.UUID, entity_id: uuid.UUID, name: str, **attrs: Any
) -> uuid.UUID:
    db.add(
        GraphEntity(
            id=entity_id,
            project_id=project,
            kind=kinds.HARDWARE_BRAIN,
            domain=Domain.ELECTRICAL,
            origin="manual",
            name=name,
            attrs=attrs,
        )
    )
    await db.flush()
    return entity_id


async def _tlb_endpoint(db: AsyncSession, project: uuid.UUID, ref: str = _TLB_REF) -> uuid.UUID:
    return await _tlb_brain(db, project, endpoint_id(project, ref), "board")


async def _tlb_host_edge(
    db: AsyncSession, project: uuid.UUID, robot: uuid.UUID, src: uuid.UUID, dst: uuid.UUID
) -> None:
    base = {"managed_by": HOST_MARKER, "robot_id": str(robot), "protocol": "usb", "address": None}
    await write_edge(
        db,
        project_id=project,
        src_id=src,
        dst_id=dst,
        relation_type=RELATION,
        origin="manual",
        confidence=1.0,
        evidence=[],
        created_by=None,
        attrs=serving(base, {str(dst)}),
        edge_id=uuid.uuid5(robot, f"{HOST_MARKER}:{src}:{dst}"),
        managed_by=HOST_MARKER,
    )


async def _tlb_host(
    db: AsyncSession,
    project: uuid.UUID,
    endpoints: list[uuid.UUID],
    *,
    machine: str = "machine-1",
    name: str = _TLB_HOST,
    **attrs: Any,
) -> uuid.UUID:
    """A reviewed host attach of `endpoints`: the host brain, its USB bus and its edges."""
    host = await _tlb_brain(
        db,
        project,
        host_brain_id(project, machine),
        name,
        managed_by=HOST_MARKER,
        brain_kind="host",
        channel="usb",
        **attrs,
    )
    bus = uuid.uuid5(host, "usb")
    db.add(
        GraphEntity(
            id=bus,
            project_id=project,
            kind=kinds.HARDWARE_BUS,
            domain=Domain.ELECTRICAL,
            origin="manual",
            name="usb",
            attrs={"managed_by": HOST_MARKER, "brain_kind": None, "channel": "usb"},
        )
    )
    await db.flush()
    robot = uuid.uuid4()
    await _tlb_host_edge(db, project, robot, host, bus)
    for endpoint in endpoints:
        await _tlb_host_edge(db, project, robot, bus, endpoint)
    return host


@contextmanager
def _tlb_statements(engine: AsyncEngine) -> Iterator[list[str]]:
    """Every SQL statement the engine runs inside the block."""
    seen: list[str] = []

    def note(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        seen.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", note)
    try:
        yield seen
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", note)


async def _tlb_as(
    db: AsyncSession, project: uuid.UUID, viewer: uuid.UUID | None, rows: list[dict[str, Any]]
) -> dict[str, LinkBrain]:
    with bind_scope(GraphReadScope(project, viewer_id=viewer)):
        return await link_brains(db, project, rows)


# ------------------------------------------------------------------------------ brain_id


async def test_a_row_of_a_live_endpoint_brain_the_viewer_sees_gets_its_id(
    db: AsyncSession,
) -> None:
    project = await _sub_project(db)
    brain = await _tlb_endpoint(db, project)

    found = await _tlb_as(db, project, BOB_ID, [_tlb_row(_TLB_REF, "device")])

    assert found == {_TLB_REF: LinkBrain(brain_id=brain, label=None)}


async def test_a_brain_out_of_the_graph_answers_its_onboarder_alone(db: AsyncSession) -> None:
    project = await _sub_project(db)
    brain = await _tlb_brain(
        db,
        project,
        endpoint_id(project, _TLB_REF),
        "board",
        **visibility_attrs(in_graph=False, onboarded_by=ALICE_ID),
    )
    rows = [_tlb_row(_TLB_REF, "device")]

    assert (await _tlb_as(db, project, BOB_ID, rows))[_TLB_REF] == LinkBrain(None, None)
    assert (await _tlb_as(db, project, ALICE_ID, rows))[_TLB_REF] == LinkBrain(brain, None)


async def test_a_ref_with_no_brain_and_a_deleted_brain_answer_null(db: AsyncSession) -> None:
    project = await _sub_project(db)
    gone = await db.get(GraphEntity, await _tlb_endpoint(db, project, "usb:BOARD-0002"))
    assert gone is not None
    gone.deleted_at = gone.created_at
    await db.flush()

    found = await _tlb_as(db, project, BOB_ID, [_tlb_row(_TLB_REF), _tlb_row("usb:BOARD-0002")])

    assert found == {_TLB_REF: LinkBrain(None, None), "usb:BOARD-0002": LinkBrain(None, None)}


async def test_another_projects_brain_never_answers(db: AsyncSession) -> None:
    """A brain of project B stored under the id project A's ref would name is not A's."""
    project, other = await _sub_project(db), await _sub_project(db)
    await _tlb_brain(db, other, endpoint_id(project, _TLB_REF), "their board")
    await _tlb_host(db, other, [])

    found = await _tlb_as(db, project, None, [_tlb_row(_TLB_REF)])

    assert found == {_TLB_REF: LinkBrain(None, None)}


# --------------------------------------------------------------------------------- label


async def test_a_host_stamped_row_reads_the_name_of_the_one_host_above_it(
    db: AsyncSession,
) -> None:
    project = await _sub_project(db)
    brain = await _tlb_endpoint(db, project)
    await _tlb_host(db, project, [brain])

    found = await _tlb_as(db, project, BOB_ID, [_tlb_row(_TLB_REF, "host")])

    assert found == {_TLB_REF: LinkBrain(brain, _TLB_HOST)}


async def test_device_stamped_unknown_and_clockless_rows_get_no_label(db: AsyncSession) -> None:
    project = await _sub_project(db)
    refs = ("usb:BOARD-0001", "usb:BOARD-0002", "usb:BOARD-0003")
    brains = [await _tlb_endpoint(db, project, ref) for ref in refs]
    await _tlb_host(db, project, brains)
    rows = [_tlb_row(refs[0], "device"), _tlb_row(refs[1], "unknown"), _tlb_row(refs[2], None)]

    found = await _tlb_as(db, project, BOB_ID, rows)

    assert found == {ref: LinkBrain(brain, None) for ref, brain in zip(refs, brains, strict=True)}


async def test_two_hosts_above_one_endpoint_give_no_label(db: AsyncSession) -> None:
    project = await _sub_project(db)
    brain = await _tlb_endpoint(db, project)
    await _tlb_host(db, project, [brain])
    await _tlb_host(db, project, [brain], machine="machine-2", name="second computer")

    found = await _tlb_as(db, project, BOB_ID, [_tlb_row(_TLB_REF)])

    assert found == {_TLB_REF: LinkBrain(brain, None)}


async def test_a_hidden_host_gives_no_label_but_to_its_onboarder(db: AsyncSession) -> None:
    project = await _sub_project(db)
    brain = await _tlb_endpoint(db, project)
    hidden = visibility_attrs(in_graph=False, onboarded_by=ALICE_ID)
    await _tlb_host(db, project, [brain], **hidden)
    rows = [_tlb_row(_TLB_REF)]

    assert (await _tlb_as(db, project, BOB_ID, rows))[_TLB_REF] == LinkBrain(brain, None)
    assert (await _tlb_as(db, project, ALICE_ID, rows))[_TLB_REF] == LinkBrain(brain, _TLB_HOST)


async def test_a_hidden_endpoint_under_a_visible_host_gives_no_label_but_to_its_onboarder(
    db: AsyncSession,
) -> None:
    """A label on a row with no brain would tell a teammate hidden hardware sits under that
    host: the host is read only for an endpoint the viewer sees."""
    project = await _sub_project(db)
    hidden = visibility_attrs(in_graph=False, onboarded_by=ALICE_ID)
    brain = await _tlb_brain(db, project, endpoint_id(project, _TLB_REF), "board", **hidden)
    await _tlb_host(db, project, [brain])
    rows = [_tlb_row(_TLB_REF, "host")]

    assert (await _tlb_as(db, project, BOB_ID, rows))[_TLB_REF] == LinkBrain(None, None)
    assert (await _tlb_as(db, project, ALICE_ID, rows))[_TLB_REF] == LinkBrain(brain, _TLB_HOST)


async def test_a_hidden_second_host_is_not_counted_but_by_its_onboarder(db: AsyncSession) -> None:
    """Hosts are counted after the viewer's filter: a teammate who sees one host reads its
    name; the onboarder, who sees two, reads none."""
    project = await _sub_project(db)
    brain = await _tlb_endpoint(db, project)
    await _tlb_host(db, project, [brain])
    hidden = visibility_attrs(in_graph=False, onboarded_by=ALICE_ID)
    await _tlb_host(db, project, [brain], machine="machine-2", name="second computer", **hidden)
    rows = [_tlb_row(_TLB_REF, "host")]

    assert (await _tlb_as(db, project, BOB_ID, rows))[_TLB_REF] == LinkBrain(brain, _TLB_HOST)
    assert (await _tlb_as(db, project, ALICE_ID, rows))[_TLB_REF] == LinkBrain(brain, None)


async def test_a_host_name_with_a_line_break_comes_back_on_one_capped_line(
    db: AsyncSession,
) -> None:
    project = await _sub_project(db)
    brain = await _tlb_endpoint(db, project)
    await _tlb_host(db, project, [brain], name="bench\ncomputer " + "x" * 300)

    label = (await _tlb_as(db, project, BOB_ID, [_tlb_row(_TLB_REF)]))[_TLB_REF].label

    assert label is not None
    assert label.startswith("bench computer x")
    assert "\n" not in label and len(label) <= 160


async def test_a_deleted_host_edge_names_no_host(db: AsyncSession) -> None:
    project = await _sub_project(db)
    brain = await _tlb_endpoint(db, project)
    await _tlb_host(db, project, [brain])
    edge = await db.scalar(select(GraphEdge).where(GraphEdge.dst_id == brain))
    assert edge is not None
    edge.deleted_at = utcnow()
    await db.flush()

    found = await _tlb_as(db, project, BOB_ID, [_tlb_row(_TLB_REF)])

    assert found == {_TLB_REF: LinkBrain(brain, None)}


# ------------------------------------------------------------------------- statement bound


async def test_a_call_over_16_rows_makes_at_most_four_statements(
    db: AsyncSession, engine: AsyncEngine
) -> None:
    project = await _sub_project(db)
    refs = [f"usb:BOARD-{index:04d}" for index in range(17)]
    brains = [await _tlb_endpoint(db, project, ref) for ref in refs]
    await _tlb_host(db, project, brains)

    with _tlb_statements(engine) as seen:
        found = await _tlb_as(db, project, BOB_ID, [_tlb_row(ref) for ref in refs])

    assert len(seen) <= 4
    assert found == {
        ref: LinkBrain(brain, _TLB_HOST) for ref, brain in zip(refs, brains, strict=True)
    }


async def test_rows_with_no_device_ref_make_no_statement(
    db: AsyncSession, engine: AsyncEngine
) -> None:
    project = await _sub_project(db)

    with _tlb_statements(engine) as seen:
        found = await _tlb_as(db, project, BOB_ID, [_tlb_row(None), _tlb_row(None, None)])

    assert (found, seen) == ({}, [])


# ------------------------------------------------------------- bench_session_service._presented


def _tlb_deps() -> BenchDeps:
    """A hosted API's deps: no runner, no capture manager (no recording to read)."""
    return BenchDeps(
        local=None, settings=None, manager=_sub_manager(), captures=None, artifacts=None, hub=None
    )


async def test_presented_gives_an_active_real_sessions_rows_their_brains(
    db: AsyncSession,
) -> None:
    project = await _sub_project(db)
    brain = await _tlb_endpoint(db, project)
    await _tlb_host(db, project, [brain])
    record = _sub_record(links=[_tlb_row(_TLB_REF), _tlb_row(None)])

    with bind_scope(GraphReadScope(project, viewer_id=ALICE_ID)):
        shown = await _presented(_tlb_deps(), db, project, record, ALICE_ID, ALICE_ID)

    assert [(row["brain_id"], row["label"]) for row in shown.links] == [
        (str(brain), _TLB_HOST),
        (None, None),
    ]
    assert record.links[0]["brain_id"] is None  # the record given is not touched


async def test_presented_reads_no_graph_for_an_ended_or_a_sim_session(
    db: AsyncSession, engine: AsyncEngine
) -> None:
    project = await _sub_project(db)
    await _tlb_host(db, project, [await _tlb_endpoint(db, project)])
    ended = _sub_record(status="ended", ended_at=utcnow(), links=[_tlb_row(_TLB_REF)])
    sim = _sub_record(mode="sim", provider="mujoco", links=[_tlb_row(_TLB_REF)])

    with _tlb_statements(engine) as seen, bind_scope(GraphReadScope(project, viewer_id=ALICE_ID)):
        shown = [
            await _presented(_tlb_deps(), db, project, record, ALICE_ID, ALICE_ID)
            for record in (ended, sim)
        ]

    assert seen == []
    for record in shown:
        assert [(row["brain_id"], row["label"]) for row in record.links] == [(None, None)]
