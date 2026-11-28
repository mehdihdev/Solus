"""SOLUSDEV-330 P1 (review fixes): what the session manager answers for the attach rule
(docs/api/bench-sessions.md §4). A widen from a start that picked nothing takes everything; a
holder is a session that has the brain open now; `sweep` ends the sessions whose pump has
finished, as every start does first.

Pure unit tests over the manager, with the doubles of `test_sessions.py`.
"""

import uuid

from solus_api.connectors.live import LiveStatus
from solus_api.livebench.bench_subject_types import BenchSubject
from test_sessions import FakeConn, _manager, _packet, _robot_session, _start


async def test_a_widen_with_no_picks_lifts_the_filter_and_names_the_whole_robot() -> None:
    project, robot, picked, other = (uuid.uuid4() for _ in range(4))
    manager, _ = _manager(project, resolved={"arm/1": picked, "arm/2": other})
    subject = BenchSubject(kind="parts", root_id=robot, name="Arm", part_ids=[picked])
    conn = FakeConn()
    record = await _start(
        manager,
        project,
        conn,
        mode="real",
        provider="parts",
        subject=subject,
        only_parts={picked},
        robot_entity_id=robot,
    )
    await conn.drive(_packet("arm/2", 1.0, a=1.0))
    filtered = manager.get(project, record.id).counts

    carried_nothing = manager.widen(project, record.id, [])
    whole = manager.widen(project, record.id, None)

    assert filtered == {"ingested": 0, "unresolved": 0}
    assert carried_nothing.subject == subject  # no parts carried: the filter stays
    assert whole.subject == BenchSubject(kind="robot", root_id=robot, name="Arm")
    assert subject.part_ids == [picked]  # the caller's own subject is untouched
    await conn.drive(_packet("arm/2", 2.0, a=1.0))
    out = manager.get(project, record.id)
    assert out.counts == {"ingested": 1, "unresolved": 0} and out.part_ids == [other]
    await manager.aclose_all()


async def test_a_session_holds_only_the_brains_it_has_open_now() -> None:
    project, me = uuid.uuid4(), uuid.uuid4()
    manager, _ = _manager(project)
    refs = {"usb:A", "usb:B"}
    half = await _robot_session(
        manager,
        project,
        FakeConn(),
        owner_user_id=me,
        device_refs=refs,
        device={"unreachable": [{"device_ref": "usb:B", "error": "No such device"}]},
    )
    dead_conn = FakeConn()
    dead = await _robot_session(
        manager, project, dead_conn, owner_user_id=me, device_refs=["usb:C"]
    )

    before = manager.holders(project, me, {*refs, "usb:C"})
    dead_conn._status = LiveStatus.DISCONNECTED  # its pump has finished

    assert before == [(half.id, frozenset({"usb:A"})), (dead.id, frozenset({"usb:C"}))]
    assert manager.holders(project, me, {*refs, "usb:C"}) == [(half.id, frozenset({"usb:A"}))]
    assert manager.get(project, dead.id).status == "active"  # asking who holds ends nothing
    await manager.aclose_all()


async def test_sweep_ends_every_session_whose_pump_has_finished() -> None:
    project, elsewhere = uuid.uuid4(), uuid.uuid4()
    manager, _ = _manager(project)
    dead_conn, live_conn, far_conn = FakeConn(), FakeConn(), FakeConn()
    dead = await _start(manager, project, dead_conn)
    live = await _start(manager, project, live_conn)
    far = await _start(manager, elsewhere, far_conn)
    dead_conn._status = far_conn._status = LiveStatus.DISCONNECTED

    await manager.sweep(project)
    await manager.sweep(project)  # nothing left to end
    await manager.sweep(uuid.uuid4())  # a project with no session

    assert manager.get(project, dead.id).status == "ended" and dead_conn.closed
    assert manager.get(project, live.id).status == "active" and not live_conn.closed
    assert manager.get(elsewhere, far.id).status == "active"  # another project's is not swept
    assert len(manager.list(project, status="ended")) == 1
    await manager.aclose_all()
