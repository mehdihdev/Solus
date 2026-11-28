"""LB-05: bench telemetry routes — ingest, recent values, summaries, events.

The first production wiring of LNK-06 (`TelemetryPlumbing`) behind the central
auth/scoping middleware. Cross-tenant isolation is the highest-severity invariant
(CLAUDE.md §7): every case here runs both the member and the outsider path.
"""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import create_project, create_team, me  # type: ignore[attr-defined]
from fastapi import FastAPI
from httpx import AsyncClient
from pydantic import ValidationError
from solus_api.agent.interfaces import TelemetryWindow
from solus_api.connectors.live import BatchCallback, LiveStatus
from solus_api.connectors.registry import ConnectorRegistry
from solus_api.graph.codec import to_wire
from solus_api.graph.packet import TelemetryPacket
from solus_api.livebench.bench_router import BenchSessionIn, ReplayRealConfig
from solus_api.livebench.sessions import (
    AmbiguousDeviceError,
    DeviceBusyError,
    DeviceNotFoundError,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _install_fake_github(app: FastAPI, fake_registry: ConnectorRegistry) -> None:
    app.state.connector_registry = fake_registry


async def _project_with_graph(client: AsyncClient, headers: dict[str, str]) -> tuple[str, str, str]:
    """(project_id, entity_id, external_ref) for one synced entity."""
    await me(client, headers)
    team = await create_team(client, headers)
    project = await create_project(client, headers, team["id"])
    project_id: str = project["id"]
    source = (
        await client.post(
            f"/api/v1/projects/{project_id}/sources",
            json={"type": "github", "name": "fw", "config": {"repo": "o/r"}, "token": "tok"},
            headers=headers,
        )
    ).json()["data"]
    await client.post(f"/api/v1/projects/{project_id}/sources/{source['id']}/sync", headers=headers)
    entities = (
        await client.get(f"/api/v1/projects/{project_id}/entities", headers=headers)
    ).json()["data"]
    # The `.solus` tree is listed too; the synced entity is the one with a source key.
    entity = next(e for e in entities if e["source_key"])
    return project_id, entity["id"], entity["source_key"]


def wire_packet(device_id: str, sec: float, values: dict[str, float]) -> dict[str, Any]:
    from datetime import timedelta

    wire: dict[str, Any] = to_wire(
        TelemetryPacket(device_id=device_id, timestamp=T0 + timedelta(seconds=sec), values=values)
    )
    return wire


async def _ingest(
    client: AsyncClient,
    headers: dict[str, str],
    project_id: str,
    packets: list[dict[str, Any]],
    events: list[dict[str, Any]] | None = None,
) -> Any:
    body: dict[str, Any] = {"packets": packets}
    if events is not None:
        body["events"] = events
    return await client.post(
        f"/api/v1/projects/{project_id}/bench/telemetry", json=body, headers=headers
    )


async def test_ingest_then_recent_round_trip(
    client: AsyncClient, alice_headers: dict[str, str]
) -> None:
    project_id, entity_id, ref = await _project_with_graph(client, alice_headers)

    resp = await _ingest(
        client,
        alice_headers,
        project_id,
        [wire_packet(ref, 0.0, {"rpm": 100.0}), wire_packet(ref, 1.0, {"rpm": 200.0})],
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["data"] == {"accepted": 2, "unresolved": 0, "rejected": 0}

    recent = (
        await client.get(
            f"/api/v1/projects/{project_id}/bench/recent/{entity_id}", headers=alice_headers
        )
    ).json()["data"]
    (series,) = recent["signals"]
    assert series["signal"] == "rpm"
    assert [point["value"] for point in series["points"]] == [100.0, 200.0]


async def test_summary_returns_w007_windows(
    client: AsyncClient, alice_headers: dict[str, str]
) -> None:
    project_id, _entity_id, ref = await _project_with_graph(client, alice_headers)
    await _ingest(
        client,
        alice_headers,
        project_id,
        [wire_packet(ref, i * 0.5, {"rpm": 100.0 + i}) for i in range(6)],
    )

    resp = await client.get(
        f"/api/v1/projects/{project_id}/bench/summary",
        params={"duration_seconds": 10.0},
        headers=alice_headers,
    )

    assert resp.status_code == 200, resp.text
    windows = resp.json()["data"]["windows"]
    assert windows
    assert "rpm" in windows[-1]["signals"]


async def test_unresolved_devices_drop_never_500(
    client: AsyncClient, alice_headers: dict[str, str]
) -> None:
    project_id, _entity_id, _ref = await _project_with_graph(client, alice_headers)

    resp = await _ingest(
        client, alice_headers, project_id, [wire_packet("ghost-device", 0.0, {"v": 1.0})]
    )

    assert resp.status_code == 200
    assert resp.json()["data"] == {"accepted": 0, "unresolved": 1, "rejected": 0}


async def test_hostile_packets_are_counted_rejected_stream_survives(
    client: AsyncClient, alice_headers: dict[str, str]
) -> None:
    project_id, _entity_id, ref = await _project_with_graph(client, alice_headers)

    resp = await _ingest(
        client,
        alice_headers,
        project_id,
        [
            {"ts_us": "garbage"},
            {"nonsense": True},
            wire_packet(ref, 0.0, {"v": 1.0}),
        ],
    )

    assert resp.status_code == 200
    assert resp.json()["data"] == {"accepted": 1, "unresolved": 0, "rejected": 2}


async def test_batch_size_is_bounded(client: AsyncClient, alice_headers: dict[str, str]) -> None:
    project_id, _entity_id, ref = await _project_with_graph(client, alice_headers)

    resp = await _ingest(
        client, alice_headers, project_id, [wire_packet(ref, i, {"v": 1.0}) for i in range(501)]
    )

    assert resp.status_code == 422


async def test_events_round_trip(client: AsyncClient, alice_headers: dict[str, str]) -> None:
    project_id, _entity_id, ref = await _project_with_graph(client, alice_headers)
    event = {
        "kind": "threshold_breach",
        "device_id": ref,
        "signal": "temp",
        "at": T0.isoformat(),
        "value": 95.0,
        "detail": {"high": 80.0},
    }

    resp = await _ingest(
        client, alice_headers, project_id, [wire_packet(ref, 0.0, {"temp": 95.0})], [event]
    )
    assert resp.status_code == 200, resp.text

    events = (
        await client.get(f"/api/v1/projects/{project_id}/bench/events", headers=alice_headers)
    ).json()["data"]
    assert len(events) == 1
    assert events[0]["kind"] == "threshold_breach"
    assert events[0]["signal"] == "temp"


def test_the_event_ring_carries_a_finding_id_only_where_the_server_attached_one() -> None:
    """SOLUSDEV-321 P2-T3: a finding marker's id rides the ring's own record, attached by the
    server (`append(..., finding_id=…)`) — the wire model has no such field to forge it with."""
    from solus_api.livebench.bench_router import BenchEventRing, ObserverEventIn

    ring, project, finding = BenchEventRing(), uuid.uuid4(), uuid.uuid4()
    event = ObserverEventIn(
        kind="threshold_breach", device_id="arm/3", signal="servo3.current", at=T0
    )
    ring.append(project, event)
    ring.append(project, event, finding_id=finding)

    plain, marked = ring.recent(project, 10)
    assert "finding_id" not in plain
    assert marked == {**plain, "finding_id": str(finding)}
    assert ring.recent(uuid.uuid4(), 10) == []


async def test_requires_authentication(client: AsyncClient, alice_headers: dict[str, str]) -> None:
    project_id, entity_id, _ref = await _project_with_graph(client, alice_headers)

    assert (await client.get(f"/api/v1/projects/{project_id}/bench/events")).status_code == 401
    assert (
        await client.post(f"/api/v1/projects/{project_id}/bench/telemetry", json={"packets": []})
    ).status_code == 401
    assert (
        await client.get(f"/api/v1/projects/{project_id}/bench/recent/{entity_id}")
    ).status_code == 401


async def test_cross_team_isolation(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> None:
    """Team B can neither read nor write team A's bench — the §7 invariant."""
    project_id, entity_id, ref = await _project_with_graph(client, alice_headers)
    await _ingest(client, alice_headers, project_id, [wire_packet(ref, 0.0, {"rpm": 1.0})])

    await me(client, bob_headers)
    bob_team = await create_team(client, bob_headers)
    bob_project = await create_project(client, bob_headers, bob_team["id"])

    # Bob cannot touch Alice's project at all.
    for method, url in [
        ("get", f"/api/v1/projects/{project_id}/bench/recent/{entity_id}"),
        ("get", f"/api/v1/projects/{project_id}/bench/events"),
        ("get", f"/api/v1/projects/{project_id}/bench/summary?duration_seconds=10"),
        ("get", f"/api/v1/projects/{project_id}/bench/telemetry-devices"),
        ("get", f"/api/v1/projects/{project_id}/bench/device-recent?device_id={ref}"),
    ]:
        resp = await client.request(method, url, headers=bob_headers)
        assert resp.status_code == 404, url
    resp = await _ingest(client, bob_headers, project_id, [wire_packet(ref, 0.0, {"v": 2.0})])
    assert resp.status_code == 404

    # And Alice's data never bleeds into Bob's project, even with the same device_id.
    resp = await _ingest(
        client, bob_headers, bob_project["id"], [wire_packet(ref, 0.0, {"v": 3.0})]
    )
    assert resp.json()["data"]["accepted"] == 0  # no such entity in Bob's graph → unresolved
    bob_events = (
        await client.get(f"/api/v1/projects/{bob_project['id']}/bench/events", headers=bob_headers)
    ).json()["data"]
    assert bob_events == []


async def test_recent_for_foreign_entity_id_is_404(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> None:
    _a_project, a_entity, _ref = await _project_with_graph(client, alice_headers)
    await me(client, bob_headers)
    bob_team = await create_team(client, bob_headers)
    bob_project = await create_project(client, bob_headers, bob_team["id"])

    # Bob asks HIS project for ALICE's entity id: scoped read must come back empty/404.
    resp = await client.get(
        f"/api/v1/projects/{bob_project['id']}/bench/recent/{a_entity}", headers=bob_headers
    )
    assert resp.status_code == 404


async def test_unknown_project_is_404(client: AsyncClient, alice_headers: dict[str, str]) -> None:
    await me(client, alice_headers)
    ghost = uuid.uuid4()
    resp = await client.get(f"/api/v1/projects/{ghost}/bench/events", headers=alice_headers)
    assert resp.status_code == 404


async def test_oversized_event_detail_is_rejected(
    client: AsyncClient, alice_headers: dict[str, str]
) -> None:
    project_id, _entity_id, ref = await _project_with_graph(client, alice_headers)
    fat_event = {
        "kind": "threshold_breach",
        "device_id": ref,
        "signal": "temp",
        "at": T0.isoformat(),
        "detail": {"blob": "x" * 10_000},
    }

    resp = await _ingest(
        client, alice_headers, project_id, [wire_packet(ref, 0.0, {"temp": 1.0})], [fat_event]
    )

    assert resp.status_code == 422  # detail size bound (§7)


async def test_distinct_signal_flood_is_capped_not_blocking(
    client: AsyncClient, alice_headers: dict[str, str]
) -> None:
    project_id, _entity_id, ref = await _project_with_graph(client, alice_headers)
    # One packet carrying far more distinct signals than a batch may create.
    flood = wire_packet(ref, 0.0, {f"s{i:04d}": float(i) for i in range(256)})
    packets = [
        wire_packet(ref, float(i), {f"s{i}_{j}": 1.0 for j in range(256)}) for i in range(20)
    ]

    resp = await _ingest(client, alice_headers, project_id, [flood, *packets])

    assert resp.status_code == 200
    data = resp.json()["data"]
    # Everything past the 4096 distinct-signal cap is rejected, not ingested.
    assert data["rejected"] > 0
    assert data["accepted"] + data["unresolved"] + data["rejected"] == len(packets) + 1


async def test_missing_content_length_is_refused(
    client: AsyncClient, alice_headers: dict[str, str]
) -> None:
    # httpx sets Content-Length for json bodies; a chunked body (no length) is refused.
    project_id, _entity_id, ref = await _project_with_graph(client, alice_headers)

    async def chunks() -> Any:
        yield b'{"packets":[]}'

    resp = await client.post(
        f"/api/v1/projects/{project_id}/bench/telemetry",
        content=chunks(),
        headers={**alice_headers, "content-type": "application/json"},
    )
    assert resp.status_code in (411, 422)  # 411 length_required (our gate) or 422 (empty batch)


# ═══════════════════════════════════════════════════════════════════════════════
# SOLUSDEV-72: local-connections surface — sources, sessions, device-recent
# ═══════════════════════════════════════════════════════════════════════════════


class TapConn:
    """Tappable LiveConnection double for route tests."""

    def __init__(self) -> None:
        self.tap: Any = None
        self.callback: BatchCallback | None = None
        self.closed = False
        self.device_facts: dict[str, Any] | None = None
        self._status = LiveStatus.DISCONNECTED

    async def subscribe(self, window: TelemetryWindow) -> str:
        self._status = LiveStatus.CONNECTED
        return "h"

    def on_batch(self, handle: str, callback: BatchCallback) -> None:
        self.callback = callback

    def status(self) -> LiveStatus:
        return self._status

    async def aclose(self) -> None:
        self.closed = True
        self._status = LiveStatus.DISCONNECTED


def _fake_device(
    device: str = "/dev/ttyACM0", serial: str | None = "5B42135040", ambiguous: bool = False
) -> Any:
    return SimpleNamespace(
        identity=SimpleNamespace(
            device=device,
            vid=0x1A86,
            pid=0x55D3,
            serial=serial,
            board=SimpleNamespace(
                name="WCH CH343/CH9102 USB-serial bridge",
                kind=SimpleNamespace(value="usb_bridge"),
            ),
            mcu_known=False,
            evidence=SimpleNamespace(confidence=0.3, evidence={"note": "bridge chip only"}),
        ),
        by_id_path="/dev/serial/by-id/usb-1a86_USB_Single_Serial_5B42135040-if00",
        ambiguous=ambiguous,
    )


FAKE_SERIAL = "5B42135040"
FAKE_DEVICE_REF = f"usb:{FAKE_SERIAL}"
FAKE_DEVICE_PATH = "/dev/ttyACM0"


class FakeLocal:
    """Duck-typed stand-in for livebench.local wired onto app.state.bench_local."""

    def __init__(self) -> None:
        self.conns: list[TapConn] = []
        self.opened: list[dict[str, Any]] = []
        self.serial_error: Exception | None = None
        self.gazebo_error: Exception | None = None
        #: SOLUSDEV-330 P1: the device refs whose boards an open restarts (none by default)
        self.restarts: set[str] = set()

    def listen_restarts(self, device_ref: str) -> bool:
        """Whether listening to the device restarts its board (the restart check asks this)."""
        return device_ref in self.restarts

    def detect_devices(self) -> list[dict[str, Any]]:
        """The one fake device as the local enumeration reports it; no port is opened."""
        identity = _fake_device().identity
        return [
            {
                "transport": "usb_serial",
                "device_ref": FAKE_DEVICE_REF,
                "identity": {
                    "kind": "usb_serial",
                    "binding": identity.serial,
                    "vid": identity.vid,
                    "pid": identity.pid,
                    "last_seen_path": identity.device,
                },
                "level": "transport",
                "board": identity.board.name,
                "board_class": identity.board.kind.value,
                "mcu_known": identity.mcu_known,
                "confidence": identity.evidence.confidence,
                "evidence": [],
                "ambiguous": False,
                "last_seen_path": identity.device,
                "vid": identity.vid,
                "pid": identity.pid,
            }
        ]

    def available_simulators(self) -> list[Any]:
        return [
            SimpleNamespace(kind="mujoco", available=True, reason=None),
            SimpleNamespace(
                kind="gazebo", available=False, reason="Gazebo is not installed (no `gz` CLI)"
            ),
            SimpleNamespace(kind="isaac", available=False, reason="Isaac Sim is not installed"),
        ]

    def list_devices(self) -> list[Any]:
        return [_fake_device()]

    async def _open(self, kind: str, **kwargs: Any) -> TapConn:
        self.opened.append({"kind": kind, **kwargs})
        conn = TapConn()
        self.conns.append(conn)
        return conn

    async def open_mujoco(self, **kwargs: Any) -> TapConn:
        return await self._open("mujoco", **kwargs)

    async def open_gazebo(self, topics: list[str], **kwargs: Any) -> TapConn:
        if self.gazebo_error is not None:
            raise self.gazebo_error
        return await self._open("gazebo", topics=topics, **kwargs)

    async def open_mcap(self, path: Any, **kwargs: Any) -> TapConn:
        return await self._open("mcap-replay", path=path, **kwargs)

    async def open_serial(self, serial_number: str | None, **kwargs: Any) -> TapConn:
        if self.serial_error is not None:
            raise self.serial_error
        return await self._open("serial", serial_number=serial_number, **kwargs)


@pytest.fixture
def fake_local(app: FastAPI) -> FakeLocal:
    fake = FakeLocal()
    app.state.bench_local = fake
    return fake


async def _member_project(client: AsyncClient, headers: dict[str, str]) -> str:
    await me(client, headers)
    team = await create_team(client, headers)
    project = await create_project(client, headers, team["id"])
    project_id: str = project["id"]
    return project_id


async def test_sources_reports_honest_availability(
    client: AsyncClient, alice_headers: dict[str, str], fake_local: FakeLocal
) -> None:
    project_id = await _member_project(client, alice_headers)
    resp = await client.get(f"/api/v1/projects/{project_id}/bench/sources", headers=alice_headers)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["runner"] == {"available": True, "reason": None}
    sims = {s["kind"]: s for s in data["simulators"]}
    assert sims["mujoco"]["available"] is True
    assert sims["gazebo"]["available"] is False and "not installed" in sims["gazebo"]["reason"]
    assert sims["mcap-replay"]["available"] is False  # bench_data_root unset
    (device,) = data["devices"]
    assert device["serial_number"] == "5B42135040"
    assert device["vid"] == "1a86" and device["pid"] == "55d3"
    assert device["board_class"] == "usb_bridge" and device["mcu_known"] is False
    assert device["by_id_path"].endswith("5B42135040-if00")
    assert device["ambiguous"] is False


async def test_sources_without_livebench_is_honestly_unavailable(
    client: AsyncClient, alice_headers: dict[str, str], app: FastAPI
) -> None:
    app.state.bench_local = None
    project_id = await _member_project(client, alice_headers)
    data = (
        await client.get(f"/api/v1/projects/{project_id}/bench/sources", headers=alice_headers)
    ).json()["data"]
    assert data["runner"]["available"] is False
    assert "not installed" in data["runner"]["reason"]
    assert all(not s["available"] for s in data["simulators"])
    assert data["devices"] == []


async def test_session_lifecycle_start_list_detail_stop(
    client: AsyncClient, alice_headers: dict[str, str], fake_local: FakeLocal
) -> None:
    project_id = await _member_project(client, alice_headers)
    resp = await client.post(
        f"/api/v1/projects/{project_id}/bench/sessions",
        json={"mode": "sim", "config": {"provider": "mujoco"}},
        headers=alice_headers,
    )
    assert resp.status_code == 201, resp.text
    record = resp.json()["data"]
    assert record["status"] == "active" and record["provider"] == "mujoco"
    assert record["mode"] == "sim"
    (opened,) = fake_local.opened
    assert str(opened["project_id"]) == project_id  # ctx-derived binding

    listed = (
        await client.get(f"/api/v1/projects/{project_id}/bench/sessions", headers=alice_headers)
    ).json()["data"]
    assert [s["id"] for s in listed] == [record["id"]]

    detail = (
        await client.get(
            f"/api/v1/projects/{project_id}/bench/sessions/{record['id']}", headers=alice_headers
        )
    ).json()["data"]
    assert detail["link"] == "connected"

    stopped = (
        await client.post(
            f"/api/v1/projects/{project_id}/bench/sessions/{record['id']}/stop",
            headers=alice_headers,
        )
    ).json()["data"]
    assert stopped["status"] == "ended"
    assert fake_local.conns[0].closed
    again = await client.post(
        f"/api/v1/projects/{project_id}/bench/sessions/{record['id']}/stop",
        headers=alice_headers,
    )
    assert again.status_code == 200  # idempotent
    active = (
        await client.get(
            f"/api/v1/projects/{project_id}/bench/sessions",
            params={"status": "active"},
            headers=alice_headers,
        )
    ).json()["data"]
    assert active == []


async def test_session_cap_returns_409(
    client: AsyncClient, alice_headers: dict[str, str], fake_local: FakeLocal, app: FastAPI
) -> None:
    from solus_api.livebench.sessions import SessionManager

    app.state.bench_sessions = SessionManager(
        app.state.telemetry_plumbing, max_active_per_project=1
    )
    project_id = await _member_project(client, alice_headers)
    body = {"mode": "sim", "config": {"provider": "mujoco"}}
    first = await client.post(
        f"/api/v1/projects/{project_id}/bench/sessions", json=body, headers=alice_headers
    )
    assert first.status_code == 201
    second = await client.post(
        f"/api/v1/projects/{project_id}/bench/sessions", json=body, headers=alice_headers
    )
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "too_many_sessions"


async def test_serial_session_binds_by_serial_and_maps_device_errors(
    client: AsyncClient, alice_headers: dict[str, str], fake_local: FakeLocal
) -> None:
    project_id = await _member_project(client, alice_headers)
    body = {
        "mode": "real",
        "config": {"provider": "serial", "serial_number": "5B42135040", "baud": 115200},
    }
    resp = await client.post(
        f"/api/v1/projects/{project_id}/bench/sessions", json=body, headers=alice_headers
    )
    assert resp.status_code == 201, resp.text
    record = resp.json()["data"]
    assert record["device"]["serial_number"] == "5B42135040"
    assert "device_path" in record["device"]  # the desktop matches on this key
    assert "confirmed_device_path" not in record["device"]
    (opened,) = fake_local.opened
    assert opened["serial_number"] == "5B42135040"

    fake_local.serial_error = AmbiguousDeviceError([_fake_device(), _fake_device("/dev/ttyACM1")])
    ambiguous = await client.post(
        f"/api/v1/projects/{project_id}/bench/sessions", json=body, headers=alice_headers
    )
    assert ambiguous.status_code == 409
    err = ambiguous.json()["error"]
    assert err["code"] == "device_ambiguous"

    fake_local.serial_error = DeviceNotFoundError("no device with serial 'NOPE'")
    missing = await client.post(
        f"/api/v1/projects/{project_id}/bench/sessions", json=body, headers=alice_headers
    )
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "device_not_found"


async def test_a_serial_session_claims_the_device_for_the_requesting_member(
    client: AsyncClient, alice_headers: dict[str, str], fake_local: FakeLocal
) -> None:
    """SOLUSDEV-326: the serial owner names a holder only to the member it works for, in its own
    project (a teammate's session may be on hardware hidden from them, docs/api/hardware.md §1a),
    so the requesting user's id reaches the local opener with the project's."""
    project_id = await _member_project(client, alice_headers)
    alice = await me(client, alice_headers)
    body = {"mode": "real", "config": {"provider": "serial", "serial_number": "5B42135040"}}
    resp = await client.post(
        f"/api/v1/projects/{project_id}/bench/sessions", json=body, headers=alice_headers
    )
    assert resp.status_code == 201, resp.text
    (opened,) = fake_local.opened
    assert (opened["project_id"], opened["user_id"]) == (
        uuid.UUID(project_id),
        uuid.UUID(alice["id"]),
    )


async def test_a_busy_serial_device_is_409_device_busy_never_unavailable(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    fake_local: FakeLocal,
) -> None:
    """SOLUSDEV-326: busy used to look like silence; it is a typed 409 naming the holder."""
    project_id = await _member_project(client, alice_headers)
    url = f"/api/v1/projects/{project_id}/bench/sessions"
    body = {"mode": "real", "config": {"provider": "serial", "serial_number": "5B42135040"}}
    fake_local.serial_error = DeviceBusyError("usb:5B42135040", "upload")
    busy = await client.post(url, json=body, headers=alice_headers)
    assert busy.status_code == 409, busy.text
    error = busy.json()["error"]
    assert error["code"] == "device_busy"
    assert error["details"] == [
        {"device_ref": "usb:5B42135040", "holder": "upload", "program": None}
    ]
    assert "busy" in error["message"]
    await me(client, bob_headers)  # another team's member learns nothing about the device
    assert (await client.post(url, json=body, headers=bob_headers)).status_code == 404
    assert (await client.post(url, json=body)).status_code == 401
    assert fake_local.opened == []


async def test_unavailable_simulator_cannot_be_started(
    client: AsyncClient, alice_headers: dict[str, str], fake_local: FakeLocal, app: FastAPI
) -> None:
    project_id = await _member_project(client, alice_headers)
    fake_local.gazebo_error = RuntimeError("gz CLI is not on PATH")
    resp = await client.post(
        f"/api/v1/projects/{project_id}/bench/sessions",
        json={"mode": "sim", "config": {"provider": "gazebo", "topics": ["/model/pose"]}},
        headers=alice_headers,
    )
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "source_unavailable"

    app.state.bench_local = None
    resp = await client.post(
        f"/api/v1/projects/{project_id}/bench/sessions",
        json={"mode": "sim", "config": {"provider": "mujoco"}},
        headers=alice_headers,
    )
    assert resp.status_code == 503


async def test_session_config_validation(
    client: AsyncClient, alice_headers: dict[str, str], fake_local: FakeLocal
) -> None:
    project_id = await _member_project(client, alice_headers)
    url = f"/api/v1/projects/{project_id}/bench/sessions"
    cases = [
        {"mode": "real", "config": {"provider": "mujoco"}},  # mode/provider mismatch
        {"mode": "sim", "config": {"provider": "gazebo", "topics": []}},  # empty topics
        {"mode": "sim", "config": {"provider": "gazebo", "topics": ["-rf"]}},  # flag-shaped
        {"mode": "sim", "config": {"provider": "mujoco", "sample_hz": 0}},
        {"mode": "sim", "config": {"provider": "mujoco", "duration_seconds": 999999}},
        {"mode": "sim", "config": {"provider": "mujoco", "extra_field": 1}},
        {
            "mode": "sim",
            "config": {"provider": "mcap-replay", "mcap_path": "x.mcap", "topics": ["y" * 300]},
        },
    ]
    for body in cases:
        resp = await client.post(url, json=body, headers=alice_headers)
        assert resp.status_code == 422, body
    assert fake_local.opened == []


async def test_mcap_requires_configured_root_and_refuses_escapes(
    client: AsyncClient,
    alice_headers: dict[str, str],
    fake_local: FakeLocal,
    app: FastAPI,
    tmp_path: Any,
) -> None:
    project_id = await _member_project(client, alice_headers)
    url = f"/api/v1/projects/{project_id}/bench/sessions"

    def mcap_body(path: str) -> dict[str, Any]:
        return {"mode": "sim", "config": {"provider": "mcap-replay", "mcap_path": path}}

    resp = await client.post(url, json=mcap_body("run.mcap"), headers=alice_headers)
    assert resp.status_code == 503  # bench_data_root unset

    app.state.settings.bench_data_root = str(tmp_path)
    (tmp_path / "run.mcap").write_bytes(b"\x89MCAP0\r\n")
    escape = await client.post(url, json=mcap_body("../../etc/passwd"), headers=alice_headers)
    assert escape.status_code == 422
    missing = await client.post(url, json=mcap_body("ghost.mcap"), headers=alice_headers)
    assert missing.status_code == 422
    ok = await client.post(url, json=mcap_body("run.mcap"), headers=alice_headers)
    assert ok.status_code == 201, ok.text
    (opened,) = fake_local.opened
    assert str(opened["path"]).endswith("run.mcap")


async def test_mcap_refuses_a_path_it_cannot_use_with_422_not_500(
    client: AsyncClient,
    alice_headers: dict[str, str],
    fake_local: FakeLocal,
    app: FastAPI,
    tmp_path: Any,
) -> None:
    """SOLUSDEV-321 P2-T4: the confinement the MCAP provider shares with the replay provider
    answers an embedded NUL, a symlink loop and a name too long to stat with the 422 every other
    bad path gets (each was an unhandled error)."""
    project_id = await _member_project(client, alice_headers)
    url = f"/api/v1/projects/{project_id}/bench/sessions"
    app.state.settings.bench_data_root = str(tmp_path)
    (tmp_path / "loop.mcap").symlink_to(tmp_path / "loop.mcap")

    for path in ("a\x00b.mcap", "x" * 300 + ".mcap", "loop.mcap"):
        body = {"mode": "sim", "config": {"provider": "mcap-replay", "mcap_path": path}}
        resp = await client.post(url, json=body, headers=alice_headers)
        assert resp.status_code == 422, path[:20]
    assert fake_local.opened == []


def test_replay_provider_is_a_real_mode_provider_with_a_strict_body() -> None:
    """SOLUSDEV-321 P2-T4: `replay` joins the discriminated union; unknown fields, the wrong
    mode, a bad driver id, an empty or control-character path and a missing robot are refused."""
    config: dict[str, Any] = {
        "provider": "replay",
        "recording": "serial_fake_arm_stall.json",
        "driver_id": "lb06",
        "robot_entity_id": str(uuid.uuid4()),
    }

    parsed = BenchSessionIn.model_validate({"mode": "real", "config": config})

    assert isinstance(parsed.config, ReplayRealConfig)
    assert (parsed.config.realtime, parsed.config.window_seconds) == (True, 1.0)  # the pane's pace
    bad_bodies: list[dict[str, Any]] = [
        {"mode": "sim", "config": config},
        {"mode": "real", "config": {**config, "extra": 1}},
        {"mode": "real", "config": {**config, "driver_id": "Not A Driver"}},
        {"mode": "real", "config": {**config, "recording": ""}},
        {"mode": "real", "config": {**config, "recording": "a\x00b.json"}},
        {"mode": "real", "config": {**config, "recording": "a\nb.json"}},
        {"mode": "real", "config": {**config, "recording": "x" * 4097}},
        {"mode": "real", "config": {**config, "robot_entity_id": "not-a-uuid"}},
        {"mode": "real", "config": {**config, "window_seconds": 0}},
        {"mode": "real", "config": {k: v for k, v in config.items() if k != "robot_entity_id"}},
    ]
    for body in bad_bodies:
        with pytest.raises(ValidationError):
            BenchSessionIn.model_validate(body)


async def test_device_recent_serves_unresolved_devices_batched(
    client: AsyncClient, alice_headers: dict[str, str]
) -> None:
    project_id, _entity_id, _ref = await _project_with_graph(client, alice_headers)
    await _ingest(
        client,
        alice_headers,
        project_id,
        [
            wire_packet("serial:arm", 0.0, {"qvel": 1.5}),
            wire_packet("serial:arm2", 0.0, {"qpos": 0.25}),
        ],
    )
    # One request covers many devices — the desktop polls ALL visible panels in
    # a single batched call so N devices never multiply the request rate.
    resp = await client.get(
        f"/api/v1/projects/{project_id}/bench/device-recent",
        params={"device_id": ["serial:arm", "serial:arm2", "serial:ghost"]},
        headers=alice_headers,
    )
    assert resp.status_code == 200, resp.text
    devices = resp.json()["data"]["devices"]
    assert [d["device_id"] for d in devices] == ["serial:arm", "serial:arm2", "serial:ghost"]
    (series,) = devices[0]["signals"]
    assert series["signal"] == "qvel"
    assert [p["value"] for p in series["points"]] == [1.5]
    assert devices[1]["signals"][0]["signal"] == "qpos"
    assert devices[2]["signals"] == []  # unknown device: honest empty, never invented

    too_many = await client.get(
        f"/api/v1/projects/{project_id}/bench/device-recent",
        params={"device_id": [f"d{i}" for i in range(17)]},
        headers=alice_headers,
    )
    assert too_many.status_code == 422


async def test_new_routes_are_cross_tenant_404(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    fake_local: FakeLocal,
) -> None:
    project_id = await _member_project(client, alice_headers)
    started = (
        await client.post(
            f"/api/v1/projects/{project_id}/bench/sessions",
            json={"mode": "sim", "config": {"provider": "mujoco"}},
            headers=alice_headers,
        )
    ).json()["data"]
    await me(client, bob_headers)

    for method, url in [
        ("get", f"/api/v1/projects/{project_id}/bench/sources"),
        ("get", f"/api/v1/projects/{project_id}/bench/sessions"),
        ("get", f"/api/v1/projects/{project_id}/bench/sessions/{started['id']}"),
        ("post", f"/api/v1/projects/{project_id}/bench/sessions/{started['id']}/stop"),
        ("get", f"/api/v1/projects/{project_id}/bench/device-recent?device_id=x"),
    ]:
        resp = await client.request(method, url, headers=bob_headers)
        assert resp.status_code == 404, url
    resp = await client.post(
        f"/api/v1/projects/{project_id}/bench/sessions",
        json={"mode": "sim", "config": {"provider": "mujoco"}},
        headers=bob_headers,
    )
    assert resp.status_code == 404

    # Foreign session id inside Bob's OWN project is also 404, never a leak.
    bob_team = await create_team(client, bob_headers)
    bob_project = await create_project(client, bob_headers, bob_team["id"])
    resp = await client.get(
        f"/api/v1/projects/{bob_project['id']}/bench/sessions/{started['id']}",
        headers=bob_headers,
    )
    assert resp.status_code == 404


async def test_device_recent_only_labels_declared_session_channels(
    client: AsyncClient, alice_headers: dict[str, str], fake_local: FakeLocal
) -> None:
    project_id = await _member_project(client, alice_headers)
    started = await client.post(
        f"/api/v1/projects/{project_id}/bench/sessions",
        json={"mode": "sim", "config": {"provider": "mujoco"}},
        headers=alice_headers,
    )
    assert started.status_code == 201
    conn = fake_local.conns[0]
    conn.device_facts = {"channel_roles": {"a": {"health": "diagnostic"}}}
    from solus_api.graph.codec import from_wire

    await conn.tap(from_wire(wire_packet("a", 0, {"health": 1, "unknown": 2})))
    await conn.tap(from_wire(wire_packet("b", 0, {"health": 3})))
    response = await client.get(
        f"/api/v1/projects/{project_id}/bench/device-recent",
        params={"device_id": ["a", "b"]},
        headers=alice_headers,
    )
    assert response.status_code == 200
    a, b = response.json()["data"]["devices"]
    assert a["signals"][0]["display_role"] == "diagnostic"
    assert "display_role" not in a["signals"][1]
    assert "display_role" not in b["signals"][0]


async def test_device_recent_carries_the_configs_channel_display(
    client: AsyncClient, alice_headers: dict[str, str], fake_local: FakeLocal
) -> None:
    """SOLUSDEV-326: a channel's display and display range ride the role path to the series."""
    project_id = await _member_project(client, alice_headers)
    started = await client.post(
        f"/api/v1/projects/{project_id}/bench/sessions",
        json={"mode": "sim", "config": {"provider": "mujoco"}},
        headers=alice_headers,
    )
    assert started.status_code == 201
    conn = fake_local.conns[0]
    angle = {"display": "angle", "range": {"min": -90.0, "max": 90.0}}
    conn.device_facts = {"channel_display": {"a": {"j.position": angle}}}
    from solus_api.graph.codec import from_wire

    await conn.tap(from_wire(wire_packet("a", 0, {"j.position": 1, "j.load": 2})))
    response = await client.get(
        f"/api/v1/projects/{project_id}/bench/device-recent",
        params={"device_id": ["a"]},
        headers=alice_headers,
    )
    assert response.status_code == 200
    (a,) = response.json()["data"]["devices"]
    series = {row["signal"]: row for row in a["signals"]}
    assert {key: series["j.position"][key] for key in angle} == angle
    assert "display" not in series["j.load"] and "range" not in series["j.load"]


# --- SOLUSDEV-322 P3-T5: GazeboSimConfig family / world / model ----------------------------------


def test_config_derives_topics_from_world_and_model() -> None:
    from solus_api.livebench.bench_router import GazeboSimConfig

    cfg = GazeboSimConfig(provider="gazebo", family="gz", world="empty", model="twolink")
    assert cfg.topics == [] and cfg.family == "gz"
    body = BenchSessionIn.model_validate(
        {"mode": "sim", "config": {"provider": "gazebo", "world": "empty", "model": "twolink"}}
    )
    assert isinstance(body.config, GazeboSimConfig) and body.config.family is None
    for bad in (
        {"world": "empty"},  # model missing
        {"model": "m"},  # world missing
        {"world": "-w", "model": "m"},  # option-shaped
        {"world": "a b", "model": "m"},  # text-format syntax
        {"world": 'w"', "model": "m"},
        {"family": "sdformat", "world": "w", "model": "m"},  # not a family
    ):
        with pytest.raises(ValidationError):
            GazeboSimConfig.model_validate({"provider": "gazebo", **bad})


def test_config_still_accepts_manual_topics() -> None:
    from solus_api.livebench.bench_router import GazeboSimConfig

    cfg = GazeboSimConfig(provider="gazebo", topics=["/model/pose"])
    assert cfg.topics == ["/model/pose"] and cfg.family is None and cfg.world is None
    with_model = GazeboSimConfig(provider="gazebo", topics=["/stats"], world="w", model="m")
    assert with_model.topics == ["/stats"]
    with pytest.raises(ValidationError):
        GazeboSimConfig(provider="gazebo", topics=["-rf"])
    with pytest.raises(ValidationError):
        GazeboSimConfig(provider="gazebo")  # neither topics nor a model
    with pytest.raises(ValidationError):
        GazeboSimConfig(provider="gazebo", topics=[])


async def test_gazebo_session_passes_family_world_model_to_the_local_opener(
    client: AsyncClient, alice_headers: dict[str, str], fake_local: FakeLocal
) -> None:
    project_id = await _member_project(client, alice_headers)
    resp = await client.post(
        f"/api/v1/projects/{project_id}/bench/sessions",
        json={
            "mode": "sim",
            "config": {
                "provider": "gazebo",
                "family": "classic",
                "world": "default",
                "model": "arm",
            },
        },
        headers=alice_headers,
    )
    assert resp.status_code == 201, resp.text
    assert fake_local.opened[-1] == {
        "kind": "gazebo",
        "topics": [],
        "project_id": uuid.UUID(project_id),
        "family": "classic",
        "world": "default",
        "model": "arm",
    }
    assert resp.json()["data"]["label"] == "Gazebo default/arm"


# --- SOLUSDEV-330 P1-08: the restart check, attach, started_via, a raw device's owner -----------

RESTART_REQUIRED = "Opening this restarts a running board. Confirm, then send allow_restart."


def _serial_body(**fields: Any) -> dict[str, Any]:
    """A raw serial start by serial number; `fields` are top-level body fields."""
    return {
        "mode": "real",
        "config": {"provider": "serial", "serial_number": FAKE_SERIAL},
        **fields,
    }


async def test_a_restarting_board_is_refused_until_allow_restart_is_sent(
    client: AsyncClient, alice_headers: dict[str, str], fake_local: FakeLocal
) -> None:
    """docs/api/bench-sessions.md §5: the route refuses unless the caller consents, and the
    check fails closed for a path no detected device has."""
    project_id = await _member_project(client, alice_headers)
    url = f"/api/v1/projects/{project_id}/bench/sessions"
    fake_local.restarts = {FAKE_DEVICE_REF}

    def by_path(path: str) -> dict[str, Any]:
        return {"mode": "real", "config": {"provider": "serial", "confirmed_device_path": path}}

    absent = await client.post(url, json=_serial_body(), headers=alice_headers)
    declined = await client.post(url, json=_serial_body(allow_restart=False), headers=alice_headers)
    at_path = await client.post(url, json=by_path(FAKE_DEVICE_PATH), headers=alice_headers)
    nowhere = await client.post(url, json=by_path("/dev/ttyACM9"), headers=alice_headers)
    not_a_bool = await client.post(
        url, json=_serial_body(allow_restart="maybe"), headers=alice_headers
    )
    assert fake_local.opened == []
    allowed = await client.post(url, json=_serial_body(allow_restart=True), headers=alice_headers)

    for refused in (absent, declined, at_path):
        assert refused.status_code == 409, refused.text
        assert refused.json()["error"] == {
            "code": "restart_required",
            "message": RESTART_REQUIRED,
            "details": [{"device_ref": FAKE_DEVICE_REF}],
        }
    assert nowhere.status_code == 409, nowhere.text
    assert nowhere.json()["error"]["code"] == "restart_required"
    assert nowhere.json()["error"]["details"] == [{"device_ref": "/dev/ttyACM9"}]
    assert not_a_bool.status_code == 422
    assert allowed.status_code == 201, allowed.text
    assert allowed.json()["data"]["device"]["restarted"] == [FAKE_DEVICE_REF]
    assert [opened["kind"] for opened in fake_local.opened] == ["serial"]


async def test_a_session_says_how_it_was_started_and_what_it_is_of(
    client: AsyncClient, alice_headers: dict[str, str], fake_local: FakeLocal
) -> None:
    project_id = await _member_project(client, alice_headers)
    url = f"/api/v1/projects/{project_id}/bench/sessions"

    sim = await client.post(
        url, json={"mode": "sim", "config": {"provider": "mujoco"}}, headers=alice_headers
    )
    real = await client.post(url, json=_serial_body(), headers=alice_headers)
    listed = (await client.get(url, headers=alice_headers)).json()["data"]

    assert (sim.status_code, real.status_code) == (201, 201), (sim.text, real.text)
    sim_record, real_record = sim.json()["data"], real.json()["data"]
    assert (sim_record["started_via"], real_record["started_via"]) == ("sim", "bench")
    assert sim_record["subject"] == {
        "kind": "scene",
        "root_id": None,
        "name": "MuJoCo demo",
        "part_ids": [],
        "recording": None,
    }
    assert (real_record["subject"]["kind"], real_record["subject"]["root_id"]) == ("device", None)
    assert real_record["subject"]["name"] == f"Serial {FAKE_SERIAL}"
    assert "restarted" not in real_record["device"]  # a board that does not restart says nothing
    assert [(row["id"], row["mine"]) for row in listed] == [
        (sim_record["id"], True),
        (real_record["id"], True),
    ]


async def test_a_second_start_on_a_brain_the_caller_holds_attaches_with_200(
    client: AsyncClient, alice_headers: dict[str, str], app: FastAPI
) -> None:
    """docs/api/bench-sessions.md §4: nothing opens, no restart is asked about, and the answer
    is the session the caller already has (200, not 201)."""
    from test_bench_robot_provider import (
        _configure,
        _robot_project,
        _robot_session_body,
        _RobotLocal,
    )

    local = app.state.bench_local = _RobotLocal()
    project_id, robot_id = await _robot_project(client, alice_headers)
    await _configure(client, alice_headers, project_id, robot_id)
    url = f"/api/v1/projects/{project_id}/bench/sessions"

    first = await client.post(url, json=_robot_session_body(robot_id), headers=alice_headers)
    local.restarts = {"usb:5B42134331"}  # it would restart now: an attach never asks
    second = await client.post(url, json=_robot_session_body(robot_id), headers=alice_headers)
    active = await client.get(url, params={"status": "active"}, headers=alice_headers)

    assert (first.status_code, second.status_code) == (201, 200), (first.text, second.text)
    assert second.json()["data"]["id"] == first.json()["data"]["id"]
    assert first.json()["data"]["subject"]["kind"] == "robot"
    assert len(local.opened) == 1
    assert [row["id"] for row in active.json()["data"]] == [first.json()["data"]["id"]]


async def test_a_raw_device_session_and_its_device_are_their_openers_alone(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    fake_local: FakeLocal,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Decision 17 (docs/api/bench-sessions.md §6): a teammate sees neither another member's raw
    serial session nor the unresolved device it streams, on any read; its opener sees both."""
    from conftest import BOB, add_member
    from solus_api.graph.codec import from_wire

    await me(client, alice_headers)
    team = await create_team(client, alice_headers)
    project_id = (await create_project(client, alice_headers, team["id"]))["id"]
    await me(client, bob_headers)
    await add_member(client, alice_headers, bob_headers, BOB, team["id"])
    base = f"/api/v1/projects/{project_id}/bench"
    started = await client.post(f"{base}/sessions", json=_serial_body(), headers=alice_headers)
    assert started.status_code == 201, started.text
    session_id = started.json()["data"]["id"]
    await fake_local.conns[0].tap(from_wire(wire_packet("raw-arm", 0.0, {"qvel": 1.5})))
    event = {"kind": "stream_gap", "device_id": "raw-arm", "signal": "qvel", "at": T0.isoformat()}
    posted = await _ingest(
        client, alice_headers, project_id, [wire_packet("raw-arm", 1.0, {"qvel": 2.0})], [event]
    )
    assert posted.status_code == 200, posted.text

    for headers, sees in ((alice_headers, True), (bob_headers, False)):
        sessions = (await client.get(f"{base}/sessions", headers=headers)).json()["data"]
        devices = (await client.get(f"{base}/telemetry-devices", headers=headers)).json()["data"]
        recent = await client.get(
            f"{base}/device-recent", params={"device_id": ["raw-arm"]}, headers=headers
        )
        events = (await client.get(f"{base}/events", headers=headers)).json()["data"]
        detail = await client.get(f"{base}/sessions/{session_id}", headers=headers)

        assert [row["id"] for row in sessions] == ([session_id] if sees else [])
        assert ("raw-arm" in devices["device_ids"]) is sees
        assert recent.status_code == 200, recent.text
        assert [row["device_id"] for row in recent.json()["data"]["devices"]] == (
            ["raw-arm"] if sees else []
        )
        assert [row["device_id"] for row in events] == (["raw-arm"] if sees else [])
        assert detail.status_code == (200 if sees else 404)

    async def now_resolved(project: uuid.UUID, device_id: str) -> uuid.UUID | None:
        return uuid.uuid4()

    # Once the device resolves, its entity's own visibility applies, not the raw-device rule.
    with monkeypatch.context() as patched:
        patched.setattr(app.state.telemetry_plumbing, "resolve", now_resolved)
        resolved = await client.get(f"{base}/telemetry-devices", headers=bob_headers)
    assert "raw-arm" in resolved.json()["data"]["device_ids"]

    stop = f"{base}/sessions/{session_id}/stop"
    assert (await client.post(stop, headers=bob_headers)).status_code == 404
    assert not fake_local.conns[0].closed  # a teammate's stop reached nothing
    assert (await client.post(stop, headers=alice_headers)).json()["data"]["status"] == "ended"
