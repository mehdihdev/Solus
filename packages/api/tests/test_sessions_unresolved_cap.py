"""SOLUSDEV-330 P1 (review follow-up, docs/api/bench-sessions.md §6): the unresolved devices a
real session remembers are bounded, and the bound fails closed.

A device a real session streams that resolves to no entity is its session owner's alone, and
the manager's memory of such devices is what every read asks. Once that memory is full, a
packet of one more unresolved device is not admitted: it is counted, and never ingested, shown
or recorded. A resolved device is not held back, and a sim session is not bounded this way.

Pure unit tests over the manager, with the connection double of `test_sessions.py`.
"""

import asyncio
import uuid
from typing import Any

import pytest
from fixtures.session_clocks import fixed_arrival_clock
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.packet import TelemetryPacket
from solus_api.graph.telemetry import TelemetryPlumbing
from solus_api.livebench.bench_subjects import raw_devices_of_others
from solus_api.livebench.sessions import DEFAULT_DEVICE_IDS_KEPT, SessionManager
from solus_api.livebench.stream import snapshot
from test_sessions import T0, FakeConn, _packet, _start


class _SucResolver:
    """Device id to part, as the test names them; `gate` holds every lookup until it is set."""

    def __init__(self) -> None:
        self.known: dict[str, uuid.UUID] = {}
        self.gate: asyncio.Event | None = None

    async def resolve(
        self, project_id: uuid.UUID, device_id: str, *, source: str | None = None
    ) -> uuid.UUID | None:
        if self.gate is not None:
            await self.gate.wait()
        return self.known.get(device_id)


def _suc_bench(kept: int) -> tuple[SessionManager, TelemetryPlumbing, _SucResolver, list[str]]:
    """A manager that remembers `kept` devices, its plumbing, the resolver and the device id of
    every packet the run capture sink was handed."""
    resolver, recorded = _SucResolver(), []
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), resolver)
    plumbing.capture_sink = lambda item: recorded.append(item.packet.device_id)
    manager = SessionManager(plumbing, device_ids_kept=kept, clock=fixed_arrival_clock(T0))
    return manager, plumbing, resolver, recorded


def _suc_raw(count: int) -> list[TelemetryPacket]:
    """SOLUSDEV-330 P3: each device's first packet within 5 s of its arrival (stored as sent)."""
    return [_packet(f"raw/{index}", index / 100, v=1.0) for index in range(count)]


async def test_a_real_session_admits_no_unresolved_device_past_the_ones_it_remembers() -> None:
    """The 65th unresolved device of a real session is never ingested: no read lists it for a
    teammate (nor for anyone), and it is not recorded. A resolved device still gets through."""
    project, owner, teammate, part = (uuid.uuid4() for _ in range(4))
    manager, plumbing, resolver, recorded = _suc_bench(DEFAULT_DEVICE_IDS_KEPT)
    resolver.known["arm/1"] = part
    conn = FakeConn()
    record = await _start(
        manager, project, conn, mode="real", provider="serial", owner_user_id=owner
    )
    remembered = [f"raw/{index}" for index in range(DEFAULT_DEVICE_IDS_KEPT)]

    await conn.drive(*_suc_raw(DEFAULT_DEVICE_IDS_KEPT))
    await conn.drive(
        _packet("raw/extra", 1.0, v=1.0),
        _packet("arm/1", 1.01, a=1.0),
        _packet("raw/extra", 1.02, v=2.0),
        _packet("raw/0", 1.03, v=3.0),  # a remembered device keeps streaming
    )

    assert manager.raw_device_owners(project) == dict.fromkeys(remembered, owner)
    out = manager.get(project, record.id)
    assert out.counts == {"ingested": 1, "unresolved": DEFAULT_DEVICE_IDS_KEPT + 3}
    assert out.part_ids == [part] and "raw/extra" not in out.device_ids
    assert recorded == [*remembered, "arm/1", "raw/0"]
    observed = plumbing.observed_device_ids(project)
    assert "raw/extra" not in observed
    assert (await plumbing.get_device_recent(project, "raw/extra")).signals == []
    assert (await plumbing.get_recent_values(project, part)).signals
    # what a teammate is left with once the one rule has hidden the owner's devices
    hidden = raw_devices_of_others(manager, project, teammate)
    assert [device for device in observed if device not in hidden] == ["arm/1"]
    frame = await snapshot(plumbing, manager, project, record.id, {part}, viewer_id=teammate)
    assert frame["devices"] == []
    await manager.aclose_all()


async def test_a_remembered_device_that_resolves_frees_its_place() -> None:
    project, owner, part = (uuid.uuid4() for _ in range(3))
    manager, plumbing, resolver, _ = _suc_bench(2)
    conn = FakeConn()
    await _start(manager, project, conn, mode="real", provider="serial", owner_user_id=owner)
    await conn.drive(*_suc_raw(3))
    full = manager.raw_device_owners(project)

    resolver.known["raw/0"] = part
    await conn.drive(_packet("raw/0", 1.0, v=1.0), _packet("raw/2", 1.1, v=1.0))

    assert full == {"raw/0": owner, "raw/1": owner}
    assert manager.raw_device_owners(project) == {"raw/1": owner, "raw/2": owner}
    assert "raw/2" in plumbing.observed_device_ids(project)
    await manager.aclose_all()


async def test_a_sim_session_is_not_bounded_by_unresolved_devices() -> None:
    """A sim or recording session keeps no unresolved device of its owner's alone (§6): every
    device it streams is ingested, as before."""
    project = uuid.uuid4()
    manager, plumbing, _, recorded = _suc_bench(1)
    conn = FakeConn()
    record = await _start(manager, project, conn, owner_user_id=uuid.uuid4())

    await conn.drive(*_suc_raw(3))

    assert manager.raw_device_owners(project) == {}
    assert manager.get(project, record.id).counts == {"ingested": 0, "unresolved": 3}
    assert plumbing.observed_device_ids(project) == ["raw/0", "raw/1", "raw/2"]
    assert recorded == ["raw/0", "raw/1", "raw/2"]
    await manager.aclose_all()


async def test_a_packet_in_flight_holds_the_last_place() -> None:
    """A session of several brains taps from several pumps at once. A device is remembered
    before its packet is ingested, so the first packet in flight holds the last place: a second
    unresolved device that arrives while it waits is not admitted, and neither is the next."""
    project, owner = uuid.uuid4(), uuid.uuid4()
    manager, plumbing, resolver, _ = _suc_bench(1)
    conn = FakeConn()
    record = await _start(
        manager, project, conn, mode="real", provider="robot", owner_user_id=owner
    )
    resolver.gate = asyncio.Event()

    first, second = _suc_raw(2)
    taps = [asyncio.create_task(conn.tap(packet)) for packet in (first, second)]
    await asyncio.sleep(0.01)  # the first waits inside the ingest, the second at the cap
    in_flight = manager.raw_device_owners(project)
    resolver.gate.set()
    await asyncio.gather(*taps)
    await conn.tap(_packet("raw/2", 5.0, v=1.0))

    assert in_flight == {"raw/0": owner}
    assert manager.raw_device_owners(project) == {"raw/0": owner}
    assert plumbing.observed_device_ids(project) == ["raw/0"]
    assert manager.get(project, record.id).counts == {"ingested": 0, "unresolved": 3}
    await manager.aclose_all()


async def test_a_picked_parts_session_asks_the_cap_again_once_its_lookup_returned() -> None:
    """A session with picked parts resolves every packet before it admits it. Two unresolved
    devices that wait in that lookup with one place left do not both get it."""
    project, owner = uuid.uuid4(), uuid.uuid4()
    manager, plumbing, resolver, _ = _suc_bench(1)
    conn = FakeConn()
    await _start(
        manager,
        project,
        conn,
        mode="real",
        provider="robot",
        owner_user_id=owner,
        only_parts=[uuid.uuid4()],
    )
    resolver.gate = asyncio.Event()

    taps = [asyncio.create_task(conn.tap(packet)) for packet in _suc_raw(2)]
    await asyncio.sleep(0.01)  # both wait in the filter's lookup
    resolver.gate.set()
    await asyncio.gather(*taps)

    assert manager.raw_device_owners(project) == {"raw/0": owner}
    assert plumbing.observed_device_ids(project) == ["raw/0"]
    await manager.aclose_all()


class _SucFailingBuffer(InMemoryTelemetryBuffer):
    """A buffer whose writes fail while `down` is set: an ingest that raises after it resolved."""

    down = False

    async def append(self, *args: Any, **kwargs: Any) -> None:
        if self.down:
            raise RuntimeError("the telemetry buffer is down")
        await super().append(*args, **kwargs)


async def test_a_resolved_device_is_admitted_at_the_cap_and_remembered_until_it_is_ingested() -> (
    None
):
    """The memory is full and a device that resolves arrives: it is never held back. It is
    remembered for its ingest like any device the session does not know as resolved, so the
    memory passes the cap by it only while that ingest runs, or after it raised; the next
    packet that is ingested frees the place."""
    project, owner, part = (uuid.uuid4() for _ in range(3))
    resolver, buffer = _SucResolver(), _SucFailingBuffer()
    plumbing = TelemetryPlumbing(buffer, resolver)
    manager = SessionManager(plumbing, device_ids_kept=1, clock=fixed_arrival_clock(T0))
    conn = FakeConn()
    record = await _start(
        manager, project, conn, mode="real", provider="robot", owner_user_id=owner
    )
    resolver.known["arm/1"] = part
    await conn.drive(*_suc_raw(1))

    buffer.down = True
    with pytest.raises(RuntimeError):
        await conn.tap(_packet("arm/1", 1.0, a=1.0))
    failed = manager.raw_device_owners(project)
    buffer.down = False
    await conn.drive(_packet("arm/1", 2.0, a=2.0), _packet("raw/1", 3.0, v=1.0))

    assert failed == {"raw/0": owner, "arm/1": owner}
    assert manager.raw_device_owners(project) == {"raw/0": owner}
    out = manager.get(project, record.id)
    assert out.counts == {"ingested": 1, "unresolved": 2} and out.part_ids == [part]
    await manager.aclose_all()
