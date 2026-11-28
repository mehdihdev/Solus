"""SOLUSDEV-330 P10-12: the names on a robot computer's link rows (P10 spec 1.10,
docs/api/bench-sessions.md section 7, "A robot computer's row", "The label").

A row whose device ref is an SSH brain's (`ssh:<fp>`) is labelled with that brain's `ssh.host`
label. A row of a brain reached through that computer (its robot's identity names the computer
as its `via`, which the topology writes as one brain -> brain edge) is labelled
`<brain name> (through <that computer's label>)` and carries the computer's brain id in
`via_brain_id`. Both are read under the viewer's scope: a brain hidden from the viewer labels
nothing, as an unknown one.
"""

from __future__ import annotations

import uuid
from typing import Any

from solus_api.graph import kinds
from solus_api.graph.edges import write_edge
from solus_api.graph.read_scope import GraphReadScope, bind_scope, visibility_attrs
from solus_api.hardware.topology import MARKER, RELATION, endpoint_id
from solus_api.livebench.session_link_brains import LINK_BRAIN_STATEMENTS, LinkBrain, link_brains
from solus_api.models import Domain, GraphEntity
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from test_bench_subjects import ALICE_ID, BOB_ID, _sub_project
from test_session_link_brains import _tlb_row, _tlb_statements

_TSB_SSH = "ssh:" + "Q" * 42 + "-"
_TSB_SERVO = "usb:SERVO-BUS-0001"
_TSB_HOST = "jetson-lab"


async def _tsb_entity(
    db: AsyncSession, project: uuid.UUID, ref: str, name: str, **attrs: Any
) -> uuid.UUID:
    entity_id = endpoint_id(project, ref)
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


async def _tsb_computer(
    db: AsyncSession, project: uuid.UUID, *, host: str = _TSB_HOST, **attrs: Any
) -> uuid.UUID:
    """A robot computer's SSH brain as onboarding stores it (its facts, its channel)."""
    ssh = {"by": str(ALICE_ID), "host": host, "address": "127.0.0.1", "user": "robot", "port": 22}
    return await _tsb_entity(
        db,
        project,
        _TSB_SSH,
        "Robot computer",
        managed_by=MARKER,
        brain_kind="onboard",
        channel="ssh",
        ssh=ssh,
        **attrs,
    )


async def _tsb_via(
    db: AsyncSession, project: uuid.UUID, computer: uuid.UUID, brain: uuid.UUID
) -> None:
    """The edge the topology writes for an identity item whose `via` is the computer."""
    robot = uuid.uuid4()
    await write_edge(
        db,
        project_id=project,
        src_id=computer,
        dst_id=brain,
        relation_type=RELATION,
        origin="manual",
        confidence=1.0,
        evidence=[],
        created_by=None,
        attrs={"managed_by": MARKER, "robot_id": str(robot), "protocol": None, "address": None},
        edge_id=uuid.uuid5(robot, f"{MARKER}:{computer}:{brain}:None:None"),
        managed_by=MARKER,
    )


async def _tsb_as(
    db: AsyncSession, project: uuid.UUID, viewer: uuid.UUID | None, refs: list[str]
) -> dict[str, LinkBrain]:
    rows = [_tlb_row(ref, "device") for ref in refs]
    with bind_scope(GraphReadScope(project, viewer_id=viewer)):
        return await link_brains(db, project, rows)


async def _tsb_robot(
    db: AsyncSession, project: uuid.UUID, **hidden: Any
) -> tuple[uuid.UUID, uuid.UUID]:
    computer = await _tsb_computer(db, project, **hidden.get("computer", {}))
    servo = await _tsb_entity(db, project, _TSB_SERVO, "Servo bus", **hidden.get("servo", {}))
    await _tsb_via(db, project, computer, servo)
    return computer, servo


def test_link_brain_has_a_via_key_that_a_row_carries_only_when_set() -> None:
    brain, computer = uuid.uuid4(), uuid.uuid4()

    assert LinkBrain(brain, "x").fields() == {"brain_id": str(brain), "label": "x"}
    assert LinkBrain(brain, "x", computer).fields() == {
        "brain_id": str(brain),
        "label": "x",
        "via_brain_id": str(computer),
    }


async def test_a_computers_row_reads_its_brain_and_its_ssh_host_label(db: AsyncSession) -> None:
    project = await _sub_project(db)
    computer = await _tsb_computer(db, project)

    found = await _tsb_as(db, project, BOB_ID, [_TSB_SSH])

    assert found == {_TSB_SSH: LinkBrain(computer, _TSB_HOST)}


async def test_a_brain_behind_the_computer_reads_through_its_label_and_its_id(
    db: AsyncSession,
) -> None:
    project = await _sub_project(db)
    computer, servo = await _tsb_robot(db, project)

    found = await _tsb_as(db, project, BOB_ID, [_TSB_SSH, _TSB_SERVO])

    assert found == {
        _TSB_SSH: LinkBrain(computer, _TSB_HOST),
        _TSB_SERVO: LinkBrain(servo, f"Servo bus (through {_TSB_HOST})", computer),
    }


async def test_a_teammate_from_whom_the_computer_is_hidden_reads_no_label_and_no_brain(
    db: AsyncSession,
) -> None:
    project = await _sub_project(db)
    hidden = visibility_attrs(in_graph=False, onboarded_by=ALICE_ID)
    computer, servo = await _tsb_robot(db, project, computer=hidden)

    teammate = await _tsb_as(db, project, BOB_ID, [_TSB_SSH, _TSB_SERVO])
    owner = await _tsb_as(db, project, ALICE_ID, [_TSB_SSH, _TSB_SERVO])

    assert teammate == {_TSB_SSH: LinkBrain(None, None), _TSB_SERVO: LinkBrain(servo, None)}
    assert owner[_TSB_SERVO] == LinkBrain(servo, f"Servo bus (through {_TSB_HOST})", computer)
    assert owner[_TSB_SSH] == LinkBrain(computer, _TSB_HOST)


async def test_a_teammate_from_whom_the_brain_behind_is_hidden_reads_nothing_of_it(
    db: AsyncSession,
) -> None:
    project = await _sub_project(db)
    hidden = visibility_attrs(in_graph=False, onboarded_by=ALICE_ID)
    computer, servo = await _tsb_robot(db, project, servo=hidden)

    teammate = await _tsb_as(db, project, BOB_ID, [_TSB_SSH, _TSB_SERVO])
    owner = await _tsb_as(db, project, ALICE_ID, [_TSB_SERVO])

    assert teammate == {_TSB_SSH: LinkBrain(computer, _TSB_HOST), _TSB_SERVO: LinkBrain(None, None)}
    assert owner[_TSB_SERVO] == LinkBrain(servo, f"Servo bus (through {_TSB_HOST})", computer)


async def test_another_teams_computer_names_nothing(db: AsyncSession) -> None:
    """A computer and its edge in project B, stored under the ids project A's refs name."""
    project, other = await _sub_project(db), await _sub_project(db)
    servo = await _tsb_entity(db, project, _TSB_SERVO, "Servo bus")
    db.add(
        GraphEntity(
            id=endpoint_id(project, _TSB_SSH),
            project_id=other,
            kind=kinds.HARDWARE_BRAIN,
            domain=Domain.ELECTRICAL,
            origin="manual",
            name="their computer",
            attrs={"channel": "ssh", "ssh": {"host": "theirs", "address": "10.0.0.2"}},
        )
    )
    await db.flush()

    found = await _tsb_as(db, project, None, [_TSB_SSH, _TSB_SERVO])

    assert found == {_TSB_SSH: LinkBrain(None, None), _TSB_SERVO: LinkBrain(servo, None)}


async def test_malformed_ssh_facts_and_a_brain_that_is_not_a_computer_label_nothing(
    db: AsyncSession,
) -> None:
    project = await _sub_project(db)
    computer = await _tsb_entity(
        db, project, _TSB_SSH, "Robot computer", channel="ssh", ssh={"host": "bad host!"}
    )
    usb = await _tsb_entity(db, project, "usb:HUB-0001", "Hub", channel="usb")
    servo = await _tsb_entity(db, project, _TSB_SERVO, "Servo bus")
    await _tsb_via(db, project, usb, servo)

    found = await _tsb_as(db, project, BOB_ID, [_TSB_SSH, _TSB_SERVO])

    assert found == {_TSB_SSH: LinkBrain(computer, None), _TSB_SERVO: LinkBrain(servo, None)}


async def test_a_long_or_multiline_through_label_comes_back_on_one_capped_line(
    db: AsyncSession,
) -> None:
    project = await _sub_project(db)
    computer = await _tsb_computer(db, project)
    servo = await _tsb_entity(db, project, _TSB_SERVO, "Servo\nbus " + "x" * 300)
    await _tsb_via(db, project, computer, servo)

    label = (await _tsb_as(db, project, BOB_ID, [_TSB_SERVO]))[_TSB_SERVO].label

    assert label is not None and label.startswith("Servo bus x")
    assert "\n" not in label and len(label) <= 160


async def test_the_statement_count_stays_within_the_modules_bound(
    db: AsyncSession, engine: AsyncEngine
) -> None:
    project = await _sub_project(db)
    await _tsb_robot(db, project)
    refs = [_TSB_SSH, _TSB_SERVO, *(f"usb:BOARD-{index:04d}" for index in range(14))]

    with _tlb_statements(engine) as seen:
        found = await _tsb_as(db, project, BOB_ID, refs)

    assert LINK_BRAIN_STATEMENTS == 6
    assert len(seen) <= LINK_BRAIN_STATEMENTS
    assert found[_TSB_SERVO].via_brain_id == endpoint_id(project, _TSB_SSH)
