"""SOLUSDEV-330 P2-04: the status of a part view row (docs/api/bench-sessions.md section 13):
what the caller's own machine remembers, the active sessions the caller may see and a robot's
live connection, and the live channels a visible session's checks add.

Split from test_bench_part_views.py (the 800-line file rule); the seed and the read helpers
are that file's.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

import pytest
from fixtures.fake_arm import CHANNELS, DEVICE_REF
from solus_api.hardware.config import part_ref
from solus_api.livebench.bench_part_view_types import PartViewStatus
from solus_api.livebench.findings.session_check_types import (
    CheckChannel,
    PartCheck,
    SessionChecks,
)
from solus_api.livebench.sessions import SessionNotFoundError
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_part_views import (
    _BPV_ALICE,
    _BPV_BOB,
    _BPV_LONE_REF,
    _BPV_RIG_REF,
    _BPV_SEEN,
    _BPV_T0,
    _bpv_device,
    _bpv_machine,
    _bpv_manager,
    _bpv_patch,
    _bpv_read,
    _bpv_row,
    _bpv_seed,
    _bpv_session,
)
from test_sessions import _packet


async def test_status_follows_what_the_callers_own_machine_remembers(db: AsyncSession) -> None:
    """The Hardware page's rule, on the server: identifying while the device is being inspected
    (unless the caller said "Not now"), connected while it is plugged in, last seen once it
    left, not connected with no memory. The memory is its owner's: a teammate reads none."""
    bench = await _bpv_seed(db)
    await _bpv_patch(db, bench.lone, in_graph=True)
    part = bench.arm.parts[0]

    async def kinds_read(viewer: uuid.UUID) -> tuple[PartViewStatus, PartViewStatus]:
        out = await _bpv_read(db, bench.project, viewer)
        return _bpv_row(out, part).status, _bpv_row(out, bench.lone).status

    nothing = PartViewStatus(kind="not_connected")
    assert await kinds_read(_BPV_ALICE) == (nothing, nothing)

    await _bpv_machine(
        db,
        bench.project,
        _BPV_ALICE,
        _bpv_device(DEVICE_REF, present=True, state="inspecting"),
        _bpv_device(_BPV_LONE_REF, present=True, state="inspected"),
    )
    assert await kinds_read(_BPV_ALICE) == (
        PartViewStatus(kind="identifying"),
        PartViewStatus(kind="connected"),
    )
    assert await kinds_read(_BPV_BOB) == (nothing, nothing)

    await _bpv_machine(
        db,
        bench.project,
        _BPV_ALICE,
        _bpv_device(DEVICE_REF, present=True, state="inspecting"),
        _bpv_device(_BPV_LONE_REF, present=False),
        dismissed=[DEVICE_REF],
    )
    seen = datetime.fromisoformat(_BPV_SEEN)
    assert await kinds_read(_BPV_ALICE) == (
        PartViewStatus(kind="connected"),
        PartViewStatus(kind="last_seen", at=seen),
    )

    await _bpv_machine(
        db,
        bench.project,
        _BPV_ALICE,
        {**_bpv_device(DEVICE_REF, present=False), "last_seen": "not a time"},
        {"device_ref": 7, "present": True},
        "junk",
    )
    assert await kinds_read(_BPV_ALICE) == (nothing, nothing)

    # Bob's own machine remembers the arm's board: he reads his memory, Alice still reads hers.
    await _bpv_machine(db, bench.project, _BPV_BOB, _bpv_device(DEVICE_REF, present=True))
    assert await kinds_read(_BPV_BOB) == (PartViewStatus(kind="connected"), nothing)
    assert await kinds_read(_BPV_ALICE) == (nothing, nothing)


async def test_an_active_session_that_resolved_the_part_reads_connected_with_its_session(
    db: AsyncSession,
) -> None:
    """A part a visible active session resolved is connected and names that session. Its live
    channels are the ones the session's checks list: declared ones turn `live`, the others
    follow as undeclared with the unit the checks give; roles are the driver's words. Before
    the first assessment the part is connected with no live channel; once the session ends it
    is not connected."""
    bench = await _bpv_seed(db)
    part, idle = bench.arm.parts[0], bench.arm.parts[1]
    device = part_ref(DEVICE_REF, "1")
    manager = _bpv_manager(bench.project, {device: part})
    session_id, conn = await _bpv_session(manager, bench.project, bench.arm.robot, _BPV_ALICE)
    conn.device_facts = {
        "channel_roles": {device: {"servo1.position": "primary", "servo1.duty": "diagnostic"}}
    }
    await conn.drive(_packet(device, 0.0, **{"servo1.position": 1.0}))

    before = await _bpv_read(db, bench.project, manager=manager)

    early = _bpv_row(before, part)
    assert early.status == PartViewStatus(kind="connected", session_id=session_id)
    assert not any(channel.live for channel in early.channels) and len(early.channels) == 5
    assert _bpv_row(before, idle).status == PartViewStatus(kind="not_connected")

    manager.note_checks(
        bench.project,
        session_id,
        SessionChecks(
            session_id=session_id,
            parts=[
                PartCheck(
                    part_id=part,
                    root_id=bench.arm.robot,
                    channels=[
                        CheckChannel(name="servo1.position", unit="deg"),
                        CheckChannel(name="servo1.duty", unit="%"),
                    ],
                )
            ],
            assessed_at=_BPV_T0,
        ),
    )
    row = _bpv_row(await _bpv_read(db, bench.project, manager=manager), part)

    assert [(c.name, c.declared, c.live, c.role) for c in row.channels] == [
        ("servo1.position", True, True, "primary"),
        ("servo1.commanded_position", True, False, None),
        ("servo1.current", True, False, None),
        ("servo1.temperature", True, False, None),
        ("servo1.voltage", True, False, None),
        ("servo1.duty", False, True, "diagnostic"),
    ]
    assert row.channels[-1].unit == "%" and row.truncated is False

    await manager.stop(bench.project, session_id)
    after = _bpv_row(await _bpv_read(db, bench.project, manager=manager), part)
    assert after.status == PartViewStatus(kind="not_connected")
    assert len(after.channels) == 5 and not any(c.live or c.role for c in after.channels)


async def test_a_session_hidden_from_the_caller_makes_nothing_connected(
    db: AsyncSession,
) -> None:
    """Alice's session also carries her hidden lone part, so it is hidden from Bob: his row of
    the arm's part names no session, has no live channel and no channel the session added."""
    bench = await _bpv_seed(db)
    part, device = bench.arm.parts[0], part_ref(DEVICE_REF, "1")
    manager = _bpv_manager(bench.project, {device: part, _BPV_LONE_REF: bench.lone})
    session_id, conn = await _bpv_session(manager, bench.project, bench.arm.robot, _BPV_ALICE)
    conn.device_facts = {"channel_roles": {device: {"servo1.position": "primary"}}}
    await conn.drive(
        _packet(device, 0.0, **{"servo1.position": 1.0}), _packet(_BPV_LONE_REF, 0.0, v=1.0)
    )
    manager.note_checks(
        bench.project,
        session_id,
        SessionChecks(
            session_id=session_id,
            parts=[
                PartCheck(
                    part_id=part,
                    root_id=bench.arm.robot,
                    channels=[CheckChannel(name="servo1.position"), CheckChannel(name="extra")],
                )
            ],
        ),
    )

    theirs = _bpv_row(await _bpv_read(db, bench.project, _BPV_BOB, manager=manager), part)
    hers = _bpv_row(await _bpv_read(db, bench.project, _BPV_ALICE, manager=manager), part)

    assert theirs.status == PartViewStatus(kind="not_connected")
    assert [c.name for c in theirs.channels] == [f"servo1.{q}" for q, _ in CHANNELS]
    assert not any(c.live or c.role for c in theirs.channels)
    assert hers.status == PartViewStatus(kind="connected", session_id=session_id)
    assert [c.name for c in hers.channels if c.live] == ["servo1.position", "extra"]


async def test_a_robots_live_connection_connects_its_parts_and_a_plain_row_streams(
    db: AsyncSession,
) -> None:
    """A robot the Hardware page connected reads connected on each of its parts; a robot that
    holds no part reads streaming, from its connection, its remembered device or a session
    started on it."""
    bench = await _bpv_seed(db)
    await _bpv_patch(db, bench.arm.robot, connection={"status": "connected"})

    out = await _bpv_read(db, bench.project)
    assert {_bpv_row(out, part).status.kind for part in bench.arm.parts} == {"connected"}
    assert _bpv_row(out, bench.rig).status == PartViewStatus(kind="not_connected")

    await _bpv_patch(db, bench.rig, connection={"status": "connected"})
    by_connection = _bpv_row(await _bpv_read(db, bench.project), bench.rig)
    await _bpv_patch(db, bench.rig, connection={"status": "disconnected"})
    await _bpv_machine(db, bench.project, _BPV_ALICE, _bpv_device(_BPV_RIG_REF, present=True))
    by_device = _bpv_row(await _bpv_read(db, bench.project), bench.rig)
    await _bpv_machine(db, bench.project, _BPV_ALICE, _bpv_device(_BPV_RIG_REF, present=False))
    left = _bpv_row(await _bpv_read(db, bench.project), bench.rig)
    manager = _bpv_manager(bench.project)
    session_id, _ = await _bpv_session(manager, bench.project, bench.rig, _BPV_ALICE)
    by_session = _bpv_row(await _bpv_read(db, bench.project, manager=manager), bench.rig)

    assert by_connection.status == PartViewStatus(kind="streaming")
    assert by_device.status == PartViewStatus(kind="streaming")
    assert left.status == PartViewStatus(kind="last_seen", at=datetime.fromisoformat(_BPV_SEEN))
    assert by_session.status == PartViewStatus(kind="streaming", session_id=session_id)


async def test_a_session_that_ends_before_its_checks_are_read_counts_as_no_checks(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The session was listed, then left the manager before its checks were read: the read
    answers, with the part connected and no live channel."""
    bench = await _bpv_seed(db)
    part, device = bench.arm.parts[0], part_ref(DEVICE_REF, "1")
    manager = _bpv_manager(bench.project, {device: part})
    session_id, conn = await _bpv_session(manager, bench.project, bench.arm.robot, _BPV_ALICE)
    await conn.drive(_packet(device, 0.0, **{"servo1.position": 1.0}))

    def gone(_project: uuid.UUID, missing: uuid.UUID) -> Any:
        raise SessionNotFoundError(str(missing))

    monkeypatch.setattr(manager, "checks", gone)

    row = _bpv_row(await _bpv_read(db, bench.project, manager=manager), part)

    assert row.status == PartViewStatus(kind="connected", session_id=session_id)
    assert len(row.channels) == 5 and not any(channel.live for channel in row.channels)
