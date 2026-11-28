"""SOLUSDEV-330 P10 on-screen record, defect 1: a robot whose brain is a robot computer reads
connected in the part views (`GET /bench/part-views`, bench-sessions.md section 13) when the
viewer connected that computer (`ssh.by`) and approved Live Bench's streamer for it (an approved
`bench.install_streamer` card of theirs for that brain), so the add menu offers it as any robot.
Nothing is reached over the network: what the start's own gates read, read here once for every
row. A teammate, a pending card, another computer's card and a hidden computer read as before.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from solus_api.graph.edges import write_edge
from solus_api.graph.read_scope import visibility_attrs
from solus_api.hardware.topology import MARKER, MEMBERSHIP
from solus_api.livebench import bench_part_view_computers as bpvc
from solus_api.livebench.bench_part_view_types import PartViewStatus
from solus_api.livebench.robot_link.link_types import INSTALL_STREAMER
from solus_api.models import (
    ConfirmationStatus,
    Domain,
    GraphEntity,
    Project,
    ToolConfirmation,
    User,
    utcnow,
)
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_part_views import (
    _BPV_ALICE,
    _BPV_BOB,
    _bpv_read,
    _bpv_row,
    _bpv_seed,
)

_TBPC_CONNECTED = PartViewStatus(kind="connected")
_TBPC_NOT = PartViewStatus(kind="not_connected")


@pytest.fixture(autouse=True)
def _tbpc_no_build(monkeypatch: pytest.MonkeyPatch) -> None:
    """No streamer build noted by an earlier test of the process (a start's gate notes one)."""
    monkeypatch.setattr(bpvc._BpvcBuilt, "sha256", None)


async def _tbpc_brain(
    db: AsyncSession, project: uuid.UUID, robot: uuid.UUID, *, by: uuid.UUID, **extra: Any
) -> uuid.UUID:
    """A robot computer the robot holds, connected by `by` (the brain node and its edge as
    onboarding's topology writes them)."""
    ssh = {"by": str(by), "host": "rover", "address": "127.0.0.4", "user": "ops", "port": 22}
    brain = GraphEntity(
        project_id=project,
        kind="hardware_brain",
        domain=Domain.ELECTRICAL,
        origin="manual",
        name="rover computer",
        attrs={
            "managed_by": MARKER,
            "channel": "ssh",
            "brain_kind": "onboard",
            "ssh": ssh,
            **extra,
        },
    )
    db.add(brain)
    await db.flush()
    await write_edge(
        db,
        project_id=project,
        src_id=robot,
        dst_id=brain.id,
        relation_type=MEMBERSHIP,
        origin="manual",
        confidence=1.0,
        evidence=[],
        created_by=None,
        attrs={"managed_by": MARKER, "robot_id": str(robot)},
        managed_by=MARKER,
    )
    return brain.id


async def _tbpc_card(
    db: AsyncSession,
    project: uuid.UUID,
    brain: uuid.UUID,
    *,
    user: uuid.UUID = _BPV_ALICE,
    status: ConfirmationStatus = ConfirmationStatus.APPROVED,
) -> None:
    """An install card as `bench.install_streamer` stores it (its `shown` names the brain)."""
    team = (await db.get(Project, project)).team_id  # type: ignore[union-attr]
    if await db.get(User, user) is None:
        db.add(User(id=user, supabase_user_id=f"sb-{user}", email=f"{user}@example.com"))
        await db.flush()
    db.add(
        ToolConfirmation(
            project_id=project,
            team_id=team,
            user_id=user,
            tool=INSTALL_STREAMER,
            summary="Install Live Bench's streamer",
            status=status,
            args={"host_id": str(brain), "shown": {"brain_id": str(brain), "sha256": "ab" * 32}},
            expires_at=utcnow() + timedelta(hours=1),
        )
    )
    await db.flush()


async def _tbpc_status(
    db: AsyncSession, project: uuid.UUID, part: uuid.UUID, viewer: uuid.UUID = _BPV_ALICE
) -> PartViewStatus:
    return _bpv_row(await _bpv_read(db, project, viewer), part).status


async def test_a_robot_computer_the_viewer_connected_and_set_up_reads_connected(
    db: AsyncSession,
) -> None:
    bench = await _bpv_seed(db)
    part = bench.arm.parts[0]
    brain = await _tbpc_brain(db, bench.project, bench.arm.robot, by=_BPV_ALICE)
    assert await _tbpc_status(db, bench.project, part) == _TBPC_NOT  # no streamer yet

    await _tbpc_card(db, bench.project, brain)
    assert await _tbpc_status(db, bench.project, part) == _TBPC_CONNECTED
    # Every part of that robot reads so, the robot row's best status with them.
    out = await _bpv_read(db, bench.project, _BPV_ALICE)
    assert {_bpv_row(out, p).status.kind for p in bench.arm.parts} == {"connected"}


async def test_only_the_member_who_connected_it_and_approved_the_streamer(
    db: AsyncSession,
) -> None:
    bench = await _bpv_seed(db)
    part = bench.arm.parts[0]
    brain = await _tbpc_brain(db, bench.project, bench.arm.robot, by=_BPV_ALICE)
    await _tbpc_card(db, bench.project, brain, user=_BPV_BOB)
    # Bob approved a card, but Alice connected the computer: neither reads connected.
    assert await _tbpc_status(db, bench.project, part, _BPV_ALICE) == _TBPC_NOT
    assert await _tbpc_status(db, bench.project, part, _BPV_BOB) == _TBPC_NOT

    await _tbpc_card(db, bench.project, brain, status=ConfirmationStatus.PENDING)
    assert await _tbpc_status(db, bench.project, part) == _TBPC_NOT

    await _tbpc_card(db, bench.project, uuid.uuid4())  # another computer's card
    assert await _tbpc_status(db, bench.project, part) == _TBPC_NOT


async def test_a_computer_hidden_from_the_viewer_connects_nothing(db: AsyncSession) -> None:
    bench = await _bpv_seed(db)
    part = bench.arm.parts[0]
    hidden = visibility_attrs(in_graph=False, onboarded_by=_BPV_BOB)
    brain = await _tbpc_brain(db, bench.project, bench.arm.robot, by=_BPV_ALICE, **hidden)
    await _tbpc_card(db, bench.project, brain)
    assert await _tbpc_status(db, bench.project, part) == _TBPC_NOT


async def test_an_approved_card_for_the_brain_in_another_project_does_not_count(
    db: AsyncSession,
) -> None:
    bench = await _bpv_seed(db)
    part = bench.arm.parts[0]
    brain = await _tbpc_brain(db, bench.project, bench.arm.robot, by=_BPV_ALICE)
    home = await db.get(Project, bench.project)
    assert home is not None
    other = Project(team_id=home.team_id, name="another project", created_by=home.created_by)
    db.add(other)
    await db.flush()
    await _tbpc_card(db, other.id, brain)
    assert await _tbpc_status(db, bench.project, part) == _TBPC_NOT


async def test_a_card_for_an_older_streamer_build_reads_not_connected(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """L7: once a start has built the streamer (its digest noted), a card approved for another
    digest is what the start answers `streamer_missing`: not connected. Before any build is
    noted in this process, the card's brain alone decides (as the start would build it)."""
    bench = await _bpv_seed(db)
    part = bench.arm.parts[0]
    brain = await _tbpc_brain(db, bench.project, bench.arm.robot, by=_BPV_ALICE)
    await _tbpc_card(db, bench.project, brain)  # approved for "ab" * 32
    monkeypatch.setattr(bpvc._BpvcBuilt, "sha256", None)
    assert await _tbpc_status(db, bench.project, part) == _TBPC_CONNECTED

    bpvc.note_streamer_build("cd" * 32)
    assert await _tbpc_status(db, bench.project, part) == _TBPC_NOT

    bpvc.note_streamer_build("ab" * 32)
    assert await _tbpc_status(db, bench.project, part) == _TBPC_CONNECTED


async def test_a_deleted_computer_or_a_lost_hold_connects_nothing(db: AsyncSession) -> None:
    bench = await _bpv_seed(db)
    part = bench.arm.parts[0]
    brain = await _tbpc_brain(db, bench.project, bench.arm.robot, by=_BPV_ALICE)
    await _tbpc_card(db, bench.project, brain)
    node = await db.get(GraphEntity, brain)
    assert node is not None
    node.deleted_at = utcnow()
    await db.flush()
    assert await _tbpc_status(db, bench.project, part) == _TBPC_NOT
