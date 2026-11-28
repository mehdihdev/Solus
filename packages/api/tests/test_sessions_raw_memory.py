"""SOLUSDEV-330 P1 (second review round, docs/api/bench-sessions.md §6): what the session
manager remembers of the devices that resolve to nothing.

- A device is remembered as unresolved BEFORE its packet is ingested, unless the session already
  knows it as resolved. So no read shows it to a teammate while it is being resolved, and an
  ingest that raises leaves it its owner's.
- A device that resolves in a real session leaves the memory of every session of the project,
  the ended ones too, and a session that only ever saw it unresolved lists it no longer. So
  `raw_device_owners` names only devices that still resolve to nothing.
- A simulated session resolves by its own aliases: it clears no real session's memory.

Pure unit tests over the manager, with the connection double of `test_sessions.py`.
"""

import asyncio
import uuid
from typing import Any

import pytest
from fixtures.session_clocks import fixed_arrival_clock
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.telemetry import TelemetryPlumbing
from solus_api.livebench.bench_subjects import present_session, raw_devices_of_others
from solus_api.livebench.sessions import BenchSessionOut, SessionManager
from solus_api.livebench.stream import snapshot
from test_sessions import T0, FakeConn, _packet, _start


class _SrmResolver:
    """Device id to part, as the test names them. `aliases` resolve only for a simulated
    session (a lookup with a source); `gate` holds every lookup until it is set, and `waiting`
    is set once one waits; a device in `failing` raises."""

    def __init__(self) -> None:
        self.known: dict[str, uuid.UUID] = {}
        self.aliases: dict[str, uuid.UUID] = {}
        self.failing: set[str] = set()
        self.gate: asyncio.Event | None = None
        self.waiting = asyncio.Event()

    async def resolve(
        self, project_id: uuid.UUID, device_id: str, *, source: str | None = None
    ) -> uuid.UUID | None:
        if device_id in self.failing:
            raise RuntimeError("the resolver's database is down")
        if self.gate is not None:
            self.waiting.set()
            await self.gate.wait()
        if source is not None and device_id in self.aliases:
            return self.aliases[device_id]
        return self.known.get(device_id)


class _SrmSlowBuffer(InMemoryTelemetryBuffer):
    """A buffer whose reads wait, as the deployed one's do: `signal_names` sets `reading` and
    waits for `gate` while one is set."""

    def __init__(self) -> None:
        super().__init__()
        self.gate: asyncio.Event | None = None
        self.reading = asyncio.Event()

    async def signal_names(self, project_id: uuid.UUID, entity_id: uuid.UUID) -> list[str]:
        if self.gate is not None:
            self.reading.set()
            await self.gate.wait()
        return await super().signal_names(project_id, entity_id)


class _SrmBench:
    """One project's manager over an in-memory plumbing, Alice (who starts the sessions) and
    Bob, and what each of them reads of a session."""

    def __init__(self, **kwargs: Any) -> None:
        self.project, self.alice, self.bob = (uuid.uuid4() for _ in range(3))
        self.resolver, self.buffer = _SrmResolver(), _SrmSlowBuffer()
        self.plumbing = TelemetryPlumbing(self.buffer, self.resolver)
        # SOLUSDEV-330 P3: its packets are dated T0; the sessions are given that arrival clock
        self.manager = SessionManager(self.plumbing, **{"clock": fixed_arrival_clock(T0), **kwargs})

    async def real(self, conn: FakeConn, **kwargs: Any) -> uuid.UUID:
        """A real session of Alice's (or `owner_user_id`) on `conn`; its id."""
        started: dict[str, Any] = {"mode": "real", "provider": "robot", "owner_user_id": self.alice}
        record = await _start(self.manager, self.project, conn, **{**started, **kwargs})
        found: uuid.UUID = record.id
        return found

    def raw(self) -> dict[str, uuid.UUID | None]:
        return self.manager.raw_device_owners(self.project)

    def record(self, session: uuid.UUID, viewer: uuid.UUID) -> BenchSessionOut:
        """The session record as `viewer` reads it, by the one rule the service asks."""
        return present_session(
            self.manager.get(self.project, session),
            viewer_id=viewer,
            owner_id=self.manager.owner_of(self.project, session),
            recording=None,
            others_raw=raw_devices_of_others(self.manager, self.project, viewer),
        )

    async def frame(self, session: uuid.UUID, viewer: uuid.UUID, *visible: uuid.UUID) -> list[str]:
        """The devices of one stream frame sent to `viewer`, who may see `visible`."""
        sent = await snapshot(
            self.plumbing, self.manager, self.project, session, set(visible), viewer_id=viewer
        )
        return [device["device_id"] for device in sent["devices"]]


async def test_a_device_that_resolves_leaves_every_sessions_unresolved_memory() -> None:
    """Alice streams an unmapped board, stops, binds it to a part and starts again. The ended
    session's memory of the board is gone with its first resolved packet: the manager names no
    unresolved device, and Bob reads the board on the new session like any resolved device."""
    bench, part = _SrmBench(), uuid.uuid4()
    first, second = FakeConn(), FakeConn()
    old = await bench.real(first, provider="serial")
    await first.drive(_packet("usb:X", 0.0, v=1.0))
    await bench.manager.stop(bench.project, old)
    remembered = bench.raw()

    bench.resolver.known["usb:X"] = part
    new = await bench.real(second, provider="hardware", robot_entity_id=part)
    await second.drive(_packet("usb:X", 1.0, v=2.0))

    assert remembered == {"usb:X": bench.alice}
    assert bench.raw() == {}
    his = bench.record(new, bench.bob)
    assert (his.device_ids, his.part_ids) == (["usb:X"], [part])
    assert his.counts == {"ingested": 1, "unresolved": 0}
    assert await bench.frame(new, bench.bob, part) == ["usb:X"]
    # the ended session only ever saw the board unresolved: it names it to nobody now
    assert bench.manager.get(bench.project, old).device_ids == []
    await bench.manager.aclose_all()


async def test_a_device_another_session_resolves_leaves_a_picked_parts_session() -> None:
    """A session that picked other parts saw the board while it resolved to nothing. The board
    is then bound to a part the session did not pick, so the session never ingests it again.
    Another real session resolving it is enough: the picked-parts session forgets it."""
    bench, part, robot = _SrmBench(), uuid.uuid4(), uuid.uuid4()
    picked, other = FakeConn(), FakeConn()
    held = await bench.real(picked, robot_entity_id=robot, only_parts=[uuid.uuid4()])
    await picked.drive(_packet("usb:X", 0.0, v=1.0))
    remembered = bench.raw()

    bench.resolver.known["usb:X"] = part
    await bench.real(other, provider="hardware", robot_entity_id=part, owner_user_id=bench.bob)
    await other.drive(_packet("usb:X", 1.0, v=2.0))

    assert remembered == {"usb:X": bench.alice}
    assert bench.raw() == {}
    assert bench.manager.get(bench.project, held).device_ids == []
    await bench.manager.aclose_all()


async def test_a_picked_parts_session_forgets_a_device_that_now_resolves_to_another_part() -> None:
    """The session's own filter resolves the device before it drops the packet. That is the
    device resolving: it is no unresolved device any more, and the session that does not take
    it does not list it."""
    bench, robot = _SrmBench(), uuid.uuid4()
    conn = FakeConn()
    held = await bench.real(conn, robot_entity_id=robot, only_parts=[uuid.uuid4()])
    await conn.drive(_packet("usb:X", 0.0, v=1.0))
    remembered = bench.raw()

    bench.resolver.known["usb:X"] = uuid.uuid4()
    await conn.drive(_packet("usb:X", 1.0, v=2.0))

    out = bench.manager.get(bench.project, held)
    assert remembered == {"usb:X": bench.alice}
    assert bench.raw() == {}
    assert (out.device_ids, out.part_ids) == ([], [])
    assert out.counts == {"ingested": 0, "unresolved": 1}
    await bench.manager.aclose_all()


async def test_a_simulated_sessions_resolution_clears_no_real_sessions_memory() -> None:
    """A simulated session also reads a part's simulator aliases, so what it resolves says
    nothing of a real session's device with the same id: that one stays its owner's."""
    bench = _SrmBench()
    board, scene = FakeConn(), FakeConn()
    real = await bench.real(board, provider="serial")
    await board.drive(_packet("joint1", 0.0, v=1.0))

    bench.resolver.aliases["joint1"] = uuid.uuid4()
    sim = await _start(bench.manager, bench.project, scene, owner_user_id=bench.bob)
    await scene.drive(_packet("joint1", 1.0, qpos=2.0))

    assert bench.manager.get(bench.project, sim.id).counts == {"ingested": 1, "unresolved": 0}
    assert bench.raw() == {"joint1": bench.alice}
    assert bench.record(real, bench.alice).device_ids == ["joint1"]
    await bench.manager.aclose_all()


async def test_a_device_still_being_resolved_is_not_shown_to_a_teammate() -> None:
    """The first packet of a new board waits in the resolver (a database read). The board is
    Alice's from before that wait: neither a frame nor the record names it to Bob, then or
    once it resolved to nothing."""
    bench, robot = _SrmBench(), uuid.uuid4()
    conn = FakeConn()
    session = await bench.real(conn, robot_entity_id=robot)
    bench.resolver.gate = asyncio.Event()

    tap = asyncio.create_task(conn.tap(_packet("usb:X", 0.0, v=1.0)))
    await bench.resolver.waiting.wait()
    during = (
        bench.raw(),
        await bench.frame(session, bench.bob),
        bench.record(session, bench.bob).device_ids,
    )
    bench.resolver.gate.set()
    await tap

    assert during == ({"usb:X": bench.alice}, [], [])
    assert await bench.frame(session, bench.bob) == []
    assert bench.record(session, bench.bob).device_ids == []
    assert await bench.frame(session, bench.alice) == ["usb:X"]
    assert bench.record(session, bench.alice).device_ids == ["usb:X"]
    assert bench.raw() == {"usb:X": bench.alice}
    await bench.manager.aclose_all()


async def test_a_device_is_forgotten_when_its_ingest_resolves_it() -> None:
    """A new device that resolves is remembered only while its first packet is ingested; a
    device the session knows as resolved is not remembered again."""
    bench, part = _SrmBench(), uuid.uuid4()
    conn = FakeConn()
    session = await bench.real(conn, provider="hardware", robot_entity_id=part)
    bench.resolver.known["usb:X"] = part
    bench.resolver.gate = asyncio.Event()

    tap = asyncio.create_task(conn.tap(_packet("usb:X", 0.0, v=1.0)))
    await bench.resolver.waiting.wait()
    first = bench.raw()
    bench.resolver.gate.set()
    await tap
    bench.resolver.gate, bench.resolver.waiting = asyncio.Event(), asyncio.Event()
    again = asyncio.create_task(conn.tap(_packet("usb:X", 1.0, v=2.0)))
    await bench.resolver.waiting.wait()
    second = bench.raw()
    bench.resolver.gate.set()
    await again

    assert (first, second) == ({"usb:X": bench.alice}, {})
    assert bench.raw() == {}
    assert await bench.frame(session, bench.bob, part) == ["usb:X"]
    assert bench.record(session, bench.bob).device_ids == ["usb:X"]
    assert bench.manager.get(bench.project, session).counts == {"ingested": 2, "unresolved": 0}
    await bench.manager.aclose_all()


async def test_two_sessions_resolving_one_device_at_once_both_list_it() -> None:
    """Two real sessions take the first packet of one device together. The first to resolve it
    clears the other's memory of it; the other, which ingests it too, still lists it."""
    bench, part = _SrmBench(), uuid.uuid4()
    one, two = FakeConn(), FakeConn()
    first = await bench.real(one, provider="hardware", robot_entity_id=part)
    second = await bench.real(
        two, provider="hardware", robot_entity_id=part, owner_user_id=bench.bob
    )
    bench.resolver.known["usb:X"] = part
    bench.resolver.gate = asyncio.Event()

    taps = [asyncio.create_task(conn.tap(_packet("usb:X", 0.0, v=1.0))) for conn in (one, two)]
    await asyncio.sleep(0.01)  # both wait inside the ingest, each remembering the device
    in_flight = bench.raw()
    bench.resolver.gate.set()
    await asyncio.gather(*taps)

    assert list(in_flight) == ["usb:X"]
    assert bench.raw() == {}
    for session in (first, second):
        out = bench.manager.get(bench.project, session)
        assert (out.device_ids, out.part_ids) == (["usb:X"], [part])
    await bench.manager.aclose_all()


async def test_a_device_whose_ingest_raised_stays_its_owners() -> None:
    """The resolver raises inside the ingest (the pump logs it and goes on). Nothing says the
    device resolves, so it is remembered: Alice's, and never named to Bob. A later packet that
    resolves frees it."""
    bench, part, robot = _SrmBench(), uuid.uuid4(), uuid.uuid4()
    conn = FakeConn()
    session = await bench.real(conn, robot_entity_id=robot)
    bench.resolver.failing.add("usb:Y")

    with pytest.raises(RuntimeError):
        await conn.tap(_packet("usb:Y", 0.0, v=1.0))
    failed = (
        bench.raw(),
        await bench.frame(session, bench.bob),
        bench.record(session, bench.bob).device_ids,
        bench.record(session, bench.alice).device_ids,
    )
    bench.resolver.failing.clear()
    bench.resolver.known["usb:Y"] = part
    await conn.tap(_packet("usb:Y", 1.0, v=2.0))

    assert failed == ({"usb:Y": bench.alice}, [], [], ["usb:Y"])
    assert bench.raw() == {}
    assert bench.record(session, bench.bob).device_ids == ["usb:Y"]
    await bench.manager.aclose_all()


async def test_a_device_that_stops_resolving_while_a_frame_is_built_is_not_sent_to_a_teammate() -> (
    None
):
    """A frame reads one device after another and each read waits (the buffer). A board that
    was a part when the frame began is unbound meanwhile: its next packet resolves to nothing,
    so it is Alice's. The frame asks the rule after each read: Bob's leaves the board out."""
    bench, first, second, robot = _SrmBench(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    conn = FakeConn()
    session = await bench.real(conn, robot_entity_id=robot)
    bench.resolver.known.update({"arm/1": first, "arm/2": second})
    await conn.drive(_packet("arm/1", 0.0, v=1.0), _packet("arm/2", 0.0, v=1.0))
    bench.buffer.gate = asyncio.Event()

    his = asyncio.create_task(bench.frame(session, bench.bob, first, second))
    await bench.buffer.reading.wait()  # his frame waits on the first device's read
    del bench.resolver.known["arm/2"]
    await conn.tap(_packet("arm/2", 1.0, v=2.0))
    bench.buffer.gate.set()

    assert await his == ["arm/1"]
    assert await bench.frame(session, bench.alice, first, second) == ["arm/1", "arm/2"]
    assert bench.raw() == {"arm/2": bench.alice}
    await bench.manager.aclose_all()


def _srm_withheld_from_bob(bench: _SrmBench) -> dict[str, list[bool]]:
    """Stand where the run capture stands (the plumbing's sink, handed each packet inside its
    ingest, once its device resolved): per device, whether the one rule withholds that packet
    from a recording of Bob's."""
    withheld: dict[str, list[bool]] = {}

    def sink(item: Any) -> None:
        theirs = raw_devices_of_others(bench.manager, bench.project, bench.bob)
        withheld.setdefault(item.packet.device_id, []).append(item.packet.device_id in theirs)

    bench.plumbing.capture_sink = sink
    return withheld


async def test_a_resolved_device_the_session_has_no_room_to_list_is_known_as_resolved() -> None:
    """The session lists as many devices as it keeps, and one more part streams. Knowing a
    device as resolved does not depend on listing it: the part is remembered for its first
    ingest only, so a teammate's recording keeps every packet after that one."""
    bench, robot = _SrmBench(device_ids_kept=2), uuid.uuid4()
    conn = FakeConn()
    session = await bench.real(conn, robot_entity_id=robot)
    devices = ["arm/1", "arm/2", "arm/3"]
    bench.resolver.known.update({device: uuid.uuid4() for device in devices})
    withheld = _srm_withheld_from_bob(bench)

    for second in range(3):
        await conn.drive(*(_packet(device, float(second), v=1.0) for device in devices))

    assert withheld == dict.fromkeys(devices, [True, False, False])
    assert bench.raw() == {}
    out = bench.manager.get(bench.project, session)
    assert out.device_ids == ["arm/1", "arm/2"]  # the third is ingested and not listed
    assert out.counts == {"ingested": 9, "unresolved": 0}
    await bench.manager.aclose_all()


async def test_past_the_resolved_devices_a_session_keeps_it_fails_closed() -> None:
    """The memory of devices known as resolved is bounded (`resolved_kept`). A part past it is
    not known: it is remembered for each of its ingests and forgotten after each, so it is
    withheld from a teammate's recording and still read as the part it is."""
    bench, robot = _SrmBench(resolved_kept=1), uuid.uuid4()
    first, second = uuid.uuid4(), uuid.uuid4()
    conn = FakeConn()
    session = await bench.real(conn, robot_entity_id=robot)
    bench.resolver.known.update({"arm/1": first, "arm/2": second})
    withheld = _srm_withheld_from_bob(bench)

    for tick in range(3):
        await conn.drive(_packet("arm/1", float(tick), v=1.0), _packet("arm/2", float(tick), v=1.0))

    assert withheld == {"arm/1": [True, False, False], "arm/2": [True, True, True]}
    assert bench.raw() == {}
    assert await bench.frame(session, bench.bob, first, second) == ["arm/1", "arm/2"]
    assert bench.record(session, bench.bob).device_ids == ["arm/1", "arm/2"]
    await bench.manager.aclose_all()


async def test_a_device_that_resolves_no_longer_frees_its_place_among_the_resolved() -> None:
    """A device the session knew as resolved is unbound: its next packet resolves to nothing,
    so it is remembered as unresolved and is known as resolved no longer. Its place goes to
    the next part that resolves."""
    bench, robot = _SrmBench(resolved_kept=1), uuid.uuid4()
    conn = FakeConn()
    await bench.real(conn, robot_entity_id=robot)
    bench.resolver.known["arm/1"] = uuid.uuid4()
    await conn.drive(_packet("arm/1", 0.0, v=1.0))
    del bench.resolver.known["arm/1"]
    await conn.drive(_packet("arm/1", 1.0, v=1.0))
    bench.resolver.known["arm/2"] = uuid.uuid4()
    withheld = _srm_withheld_from_bob(bench)

    for tick in range(2, 5):
        await conn.drive(_packet("arm/2", float(tick), v=1.0))

    assert withheld == {"arm/2": [True, False, False]}
    assert bench.raw() == {"arm/1": bench.alice}
    await bench.manager.aclose_all()
