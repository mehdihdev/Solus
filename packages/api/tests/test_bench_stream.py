"""Authenticated read-only live snapshots; no hardware acquisition."""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from conftest import ALICE, BOB, bearer
from fastapi import FastAPI
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.packet import TelemetryPacket
from solus_api.graph.resolver import DictEntityResolver
from solus_api.graph.telemetry import TelemetryPlumbing
from solus_api.livebench.stream import snapshot
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from test_bridge import _setup_project


def _bs_session(device_ids: list[str] | None = None, **fields: Any) -> SimpleNamespace:
    """A session record as the stream reads it (SOLUSDEV-330 P1): the devices and status every
    frame needs, and the mode, root, subject and resolved parts `authorize` checks a viewer
    against. Nothing rooted, nothing resolved, unless a test says so."""
    shape: dict[str, Any] = {
        "device_ids": [] if device_ids is None else device_ids,
        "status": "active",
        "mode": "real",
        "robot_entity_id": None,
        "subject": None,
        "part_ids": [],
    }
    return SimpleNamespace(**{**shape, **fields})


def _bs_manager(
    session: SimpleNamespace | None = None,
    owner: uuid.UUID | None = None,
    raw: dict[str, uuid.UUID | None] | None = None,
) -> Any:
    """A session manager double holding one session. Its owner is stated (None: nobody's), and
    so is what it remembers as a real session's unresolved devices (`raw`: device id → that
    session's owner; none unless a test says so), which is all that hides a device for being
    unresolved."""
    manager = MagicMock()
    manager.get.return_value = _bs_session() if session is None else session
    manager.owner_of.return_value = owner
    manager.raw_device_owners.return_value = dict(raw or {})
    manager.channel_roles.return_value = {}
    manager.channel_display.return_value = {}
    return manager


async def test_snapshot_preserves_six_channels_and_never_resolves_on_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, session = uuid.uuid4(), uuid.uuid4()
    resolver = DictEntityResolver({})
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), resolver)
    for index in range(6):
        await plumbing.ingest(
            project,
            TelemetryPacket(
                device_id="arm",
                timestamp=datetime.now(UTC),
                values={f"j{index}": float(index)},
                units={},
            ),
        )
    resolve = MagicMock(side_effect=AssertionError("snapshot performed resolver lookup"))
    monkeypatch.setattr(resolver, "resolve", resolve)
    manager = _bs_manager(_bs_session(["arm"]))
    frame = await snapshot(plumbing, manager, project, session, set())
    assert len(frame["devices"][0]["signals"]) == 6
    assert frame["devices"][0]["resolved_entity_id"] is None
    resolve.assert_not_called()


async def test_snapshot_labels_the_configs_channel_display() -> None:
    """SOLUSDEV-326: display and display range ride the frame beside `display_role`."""
    project = uuid.uuid4()
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), DictEntityResolver({}))
    await plumbing.ingest(
        project,
        TelemetryPacket(
            device_id="arm", timestamp=datetime.now(UTC), values={"j": 1.0, "k": 2.0}, units={}
        ),
    )
    manager = _bs_manager(_bs_session(["arm"]))
    manager.channel_roles.return_value = {"j": "primary"}
    angle = {"display": "angle", "range": {"min": -90.0, "max": 90.0}}
    manager.channel_display.return_value = {"j": angle}
    frame = await snapshot(plumbing, manager, project, uuid.uuid4(), set())
    series = {row["signal"]: row for row in frame["devices"][0]["signals"]}
    assert series["j"]["display_role"] == "primary"
    assert {key: series["j"][key] for key in angle} == angle
    assert not {"display", "range", "display_role"} & set(series["k"])
    manager.channel_display.assert_called_with(project, "arm")


def test_socket_auth_and_full_snapshot(bridge_app: FastAPI) -> None:
    client = TestClient(bridge_app)
    headers = bearer(**ALICE)
    _, project = _setup_project(client, headers)
    manager = _bs_manager()
    bridge_app.state.bench_sessions = manager
    identity = str(uuid.uuid4())
    with client.websocket_connect(f"/ws/v1/bench/sessions/{identity}") as ws:
        ws.send_json(
            {"type": "authenticate", "project_id": project, "token": headers["Authorization"][7:]}
        )
        assert ws.receive_json() == {
            "type": "telemetry",
            "project_id": project,
            "session_id": identity,
            "devices": [],
        }
        ws.send_json({"type": "start"})
        with pytest.raises(WebSocketDisconnect) as caught:
            ws.receive_json()
        assert caught.value.code == 4400


@pytest.mark.parametrize("foreign", [False, True])
def test_socket_rejects_invalid_token_and_foreign_project(
    bridge_app: FastAPI, foreign: bool
) -> None:
    client = TestClient(bridge_app)
    _, project = _setup_project(client, bearer(**ALICE))
    bob = bearer(**BOB)
    client.get("/api/v1/users/me", headers=bob)
    manager = _bs_manager()
    bridge_app.state.bench_sessions = manager
    with client.websocket_connect(f"/ws/v1/bench/sessions/{uuid.uuid4()}") as ws:
        ws.send_json(
            {
                "type": "authenticate",
                "project_id": project,
                "token": bob["Authorization"][7:] if foreign else "invalid",
            }
        )
        with pytest.raises(WebSocketDisconnect) as caught:
            ws.receive_json()
        assert caught.value.code == (4404 if foreign else 4401)
    manager.get.assert_not_called()


@pytest.mark.parametrize("kind", ["binary", "malformed", "timeout", "oversize"])
def test_first_frame_bounds(
    bridge_app: FastAPI, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    from solus_api.livebench import stream

    monkeypatch.setattr(stream, "AUTH_TIMEOUT", 0.02)
    with TestClient(bridge_app).websocket_connect(f"/ws/v1/bench/sessions/{uuid.uuid4()}") as ws:
        if kind == "binary":
            ws.send_bytes(b"no")
        elif kind == "malformed":
            ws.send_text("{")
        elif kind == "oversize":
            ws.send_text("x" * 10000)
        with pytest.raises(WebSocketDisconnect) as caught:
            ws.receive_json()
        assert caught.value.code == (4413 if kind == "oversize" else 4400)
    assert bridge_app.state.bench_stream_count == 0


@pytest.mark.parametrize("expiry", [None, float("nan"), float("inf"), -1])
def test_invalid_expiry_claim_is_bounded(bridge_app: FastAPI, expiry: float | None) -> None:
    import jwt
    from conftest import TEST_JWT_SECRET

    client = TestClient(bridge_app)
    _, project = _setup_project(client, bearer(**ALICE))
    claims: dict[str, Any] = {**ALICE, "aud": "authenticated"}
    if expiry is not None:
        claims["exp"] = expiry
    token = jwt.encode(claims, TEST_JWT_SECRET, algorithm="HS256")
    bridge_app.state.bench_sessions = _bs_manager()
    with client.websocket_connect(f"/ws/v1/bench/sessions/{uuid.uuid4()}") as ws:
        ws.send_json({"type": "authenticate", "project_id": project, "token": token})
        with pytest.raises(WebSocketDisconnect) as caught:
            ws.receive_json()
        assert caught.value.code == 4401


def test_membership_revocation_closes_and_releases_slot(
    bridge_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typing import Any

    from solus_api.livebench import stream
    from solus_api.models import Membership, ProjectMembership, utcnow
    from sqlalchemy import update
    from test_bridge import _run

    monkeypatch.setattr(stream, "REAUTHORIZE_SECONDS", 0.03)
    client = TestClient(bridge_app)
    headers = bearer(**ALICE)
    _, project = _setup_project(client, headers)
    manager = _bs_manager()
    bridge_app.state.bench_sessions = manager
    with client.websocket_connect(f"/ws/v1/bench/sessions/{uuid.uuid4()}") as ws:
        ws.send_json(
            {"type": "authenticate", "project_id": project, "token": headers["Authorization"][7:]}
        )
        assert ws.receive_json()["type"] == "telemetry"

        async def revoke(db: Any) -> None:
            await db.execute(update(Membership).values(deleted_at=utcnow()))
            await db.execute(update(ProjectMembership).values(deleted_at=utcnow()))

        _run(revoke)
        with pytest.raises(WebSocketDisconnect) as caught:
            ws.receive_json()
        assert caught.value.code == 4403
    assert bridge_app.state.bench_stream_users == {}
    assert bridge_app.state.bench_stream_count == 0


async def test_resolved_snapshot_bounds_channel_reads_and_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    project, entity = uuid.uuid4(), uuid.uuid4()
    buffer = InMemoryTelemetryBuffer()
    plumbing = TelemetryPlumbing(buffer, DictEntityResolver({(project, "arm"): entity}))
    await plumbing.ingest(
        project,
        TelemetryPacket(device_id="arm", timestamp=datetime.now(UTC), values={"j": 1.0}, units={}),
    )
    names = AsyncMock(return_value=[f"j{i}" for i in range(1000)])
    recent = AsyncMock(return_value=[])
    monkeypatch.setattr(buffer, "signal_names", names)
    monkeypatch.setattr(buffer, "recent", recent)
    view = await plumbing.snapshot_device(project, "arm")
    assert len(view.signals) == 64 and recent.await_count == 64
    manager = _bs_manager(_bs_session(["arm"]))
    assert (await snapshot(plumbing, manager, project, uuid.uuid4(), set()))["devices"] == []
    assert plumbing.observed_entity_ids(uuid.uuid4(), ["arm"]) == set()


async def test_slow_consumer_is_closed_without_backlog(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    import time
    from unittest.mock import AsyncMock

    from solus_api.livebench import stream

    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), DictEntityResolver({}))
    manager = _bs_manager()

    async def blocked(data: str) -> None:
        await asyncio.Event().wait()

    socket = MagicMock()
    socket.app.state.telemetry_plumbing = plumbing
    socket.app.state.bench_sessions = manager
    socket.send_text = AsyncMock(side_effect=blocked)
    monkeypatch.setattr(stream, "SEND_TIMEOUT", 0.01)
    auth = stream.Authenticate(type="authenticate", token="unused", project_id=uuid.uuid4())
    with pytest.raises(stream.StreamClosedError) as caught:
        await stream.send_snapshots(socket, auth, uuid.uuid4(), set(), time.time() + 60)
    assert caught.value.code == 1013
    assert socket.send_text.await_count == 1


@pytest.mark.parametrize("ended", [False, True])
def test_real_session_manager_scope_and_ended_session(bridge_app: FastAPI, ended: bool) -> None:
    from solus_api.livebench.sessions import _Session

    client = TestClient(bridge_app)
    headers = bearer(**ALICE)
    _, project = _setup_project(client, headers)
    identity = uuid.uuid4()
    owner = uuid.UUID(project) if ended else uuid.uuid4()
    record = _Session(
        id=identity,
        project_id=owner,
        mode="real",
        provider="fixture",
        label="fixture",
        created_at=datetime.now(UTC),
        ended_at=datetime.now(UTC) if ended else None,
    )
    bridge_app.state.bench_sessions._active[owner] = {identity: record}
    with client.websocket_connect(f"/ws/v1/bench/sessions/{identity}") as ws:
        ws.send_json(
            {"type": "authenticate", "project_id": project, "token": headers["Authorization"][7:]}
        )
        with pytest.raises(WebSocketDisconnect) as caught:
            ws.receive_json()
        assert caught.value.code == (1000 if ended else 4404)
    assert bridge_app.state.bench_stream_users == {}


def test_stream_caps_and_cleanup(bridge_app: FastAPI) -> None:
    from test_bridge import _scope_of

    client = TestClient(bridge_app)
    headers = bearer(**ALICE)
    _, project = _setup_project(client, headers)
    user, _, _ = _scope_of(bridge_app, project)
    bridge_app.state.bench_stream_count = 64
    bridge_app.state.bench_stream_users = {}
    with pytest.raises(WebSocketDisconnect) as caught:
        with client.websocket_connect(f"/ws/v1/bench/sessions/{uuid.uuid4()}"):
            pass
    assert caught.value.code == 4429
    assert bridge_app.state.bench_stream_count == 64
    bridge_app.state.bench_stream_count = 0
    bridge_app.state.bench_stream_users = {user: 8}
    manager = _bs_manager()
    bridge_app.state.bench_sessions = manager
    with client.websocket_connect(f"/ws/v1/bench/sessions/{uuid.uuid4()}") as ws:
        ws.send_json(
            {"type": "authenticate", "project_id": project, "token": headers["Authorization"][7:]}
        )
        with pytest.raises(WebSocketDisconnect) as caught:
            ws.receive_json()
        assert caught.value.code == 4429
    assert bridge_app.state.bench_stream_count == 0
    assert bridge_app.state.bench_stream_users == {user: 8}
    bridge_app.state.bench_stream_users = {}
    with client.websocket_connect(f"/ws/v1/bench/sessions/{uuid.uuid4()}") as ws:
        ws.send_json(
            {"type": "authenticate", "project_id": project, "token": headers["Authorization"][7:]}
        )
        ws.receive_json()
    assert bridge_app.state.bench_stream_users == {}
    assert bridge_app.state.bench_stream_count == 0


async def test_new_mapping_streams_without_waiting_for_periodic_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import time
    from unittest.mock import AsyncMock

    from solus_api.livebench import stream

    project, entity, identity = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    plumbing = TelemetryPlumbing(
        InMemoryTelemetryBuffer(), DictEntityResolver({(project, "arm"): entity})
    )
    session = _bs_session()
    manager = _bs_manager(session)
    socket = MagicMock()
    socket.app.state.telemetry_plumbing = plumbing
    socket.app.state.bench_sessions = manager
    frames = []

    async def receive_frame(raw: str) -> None:
        import json

        frames.append(json.loads(raw))
        if len(frames) == 1:
            session.device_ids = ["arm"]
            await plumbing.ingest(
                project,
                TelemetryPacket(
                    device_id="arm",
                    timestamp=datetime.now(UTC),
                    values={f"j{i}": float(i) for i in range(6)},
                    units={},
                ),
            )
        else:
            raise stream.StreamClosedError(1000)

    socket.send_text = AsyncMock(side_effect=receive_frame)
    authorize = AsyncMock(return_value=(uuid.uuid4(), {entity}, time.time() + 60))
    monkeypatch.setattr(stream, "authorize", authorize)
    auth = stream.Authenticate(type="authenticate", token="unused", project_id=project)
    with pytest.raises(stream.StreamClosedError):
        await asyncio.wait_for(
            stream.send_snapshots(socket, auth, identity, set(), time.time() + 60), 1
        )
    assert authorize.await_count == 1
    assert len(frames[1]["devices"][0]["signals"]) == 6


def test_idle_stream_heartbeat_preserves_transport_liveness(
    bridge_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    from solus_api.livebench import stream

    monkeypatch.setattr(stream, "HEARTBEAT_SECONDS", 0.01)
    client = TestClient(bridge_app)
    headers = bearer(**ALICE)
    _, project = _setup_project(client, headers)
    manager = _bs_manager()
    bridge_app.state.bench_sessions = manager
    identity = str(uuid.uuid4())
    with client.websocket_connect(f"/ws/v1/bench/sessions/{identity}") as ws:
        ws.send_json(
            {"type": "authenticate", "project_id": project, "token": headers["Authorization"][7:]}
        )
        assert ws.receive_json()["type"] == "telemetry"
        assert ws.receive_json() == {
            "type": "heartbeat",
            "project_id": project,
            "session_id": identity,
        }


def test_frame_downsampling_retains_channel_identity_and_latest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    from solus_api.livebench import stream

    monkeypatch.setattr(stream, "MAX_FRAME_BYTES", 1500)
    frame = {
        "devices": [
            {"signals": [{"signal": f"j{i}", "points": list(range(128))} for i in range(6)]}
        ]
    }
    encoded = stream.encode_snapshot(frame)
    result = json.loads(encoded)
    assert len(encoded.encode()) <= 1500
    assert len(result["devices"][0]["signals"]) == 6
    assert all(series["points"][-1] == 127 for series in result["devices"][0]["signals"])


def test_pre_auth_rate_limit_is_separate_from_bridge(bridge_app: FastAPI) -> None:
    limiter = MagicMock()
    limiter.allow.return_value = False
    bridge_app.state.bench_stream_ip_limiter = limiter
    with pytest.raises(WebSocketDisconnect) as caught:
        with TestClient(bridge_app).websocket_connect(f"/ws/v1/bench/sessions/{uuid.uuid4()}"):
            pass
    assert caught.value.code == 4429
    limiter.allow.assert_called_once()
    assert bridge_app.state.bench_stream_count == 0


async def test_connected_token_expiry_stops_before_another_frame() -> None:
    import time
    from unittest.mock import AsyncMock

    from solus_api.livebench import stream

    socket = MagicMock()
    socket.app.state.telemetry_plumbing = TelemetryPlumbing(
        InMemoryTelemetryBuffer(), DictEntityResolver({})
    )
    socket.app.state.bench_sessions = _bs_manager()
    socket.send_text = AsyncMock()
    auth = stream.Authenticate(type="authenticate", token="unused", project_id=uuid.uuid4())
    with pytest.raises(stream.StreamClosedError) as caught:
        await stream.send_snapshots(socket, auth, uuid.uuid4(), set(), time.time() + 0.05)
    assert caught.value.code == 4401
    assert socket.send_text.await_count == 1


# ------------------------------------------- SOLUSDEV-330 P1: who sees a session on the socket


def _bs_teammate(client: TestClient, team: str) -> tuple[dict[str, str], dict[str, str]]:
    """Bob joins Alice's team through the invite flow (`conftest.add_member`, synchronous);
    returns both members' headers."""
    alice, bob = bearer(**ALICE), bearer(**BOB)
    assert client.get("/api/v1/users/me", headers=bob).status_code == 200
    invite = client.post(
        f"/api/v1/teams/{team}/invites",
        json={"email": BOB["email"], "role": "member"},
        headers=alice,
    )
    assert invite.status_code == 201, invite.text
    token = invite.json()["data"]["token"]
    accepted = client.post(f"/api/v1/invites/{token}/accept", headers=bob)
    assert accepted.status_code == 200, accepted.text
    return alice, bob


def _bs_part(project: str, **attrs: Any) -> uuid.UUID:
    """One part of the project, written on a private engine; `attrs` carry its visibility."""
    from solus_api.models import Domain, GraphEntity
    from test_bridge import _run

    async def add(db: Any) -> uuid.UUID:
        part = GraphEntity(
            project_id=uuid.UUID(project),
            kind="part",
            domain=Domain.ELECTRICAL,
            origin="manual",
            name="servo",
            attrs=attrs,
        )
        db.add(part)
        await db.flush()
        return part.id

    found: uuid.UUID = _run(add)
    return found


def _bs_first(client: TestClient, project: str, headers: dict[str, str], identity: str) -> Any:
    """What a member's socket on the session gets first: a frame, or the code it closes with."""
    with client.websocket_connect(f"/ws/v1/bench/sessions/{identity}") as ws:
        ws.send_json(
            {"type": "authenticate", "project_id": project, "token": headers["Authorization"][7:]}
        )
        try:
            return ws.receive_json()
        except WebSocketDisconnect as closed:
            return closed.code


@pytest.mark.parametrize("kind", ["hidden_part", "hidden_root", "picked_part", "raw_device"])
def test_a_teammates_socket_on_a_session_hidden_from_them_closes_4404(
    bridge_app: FastAPI, kind: str
) -> None:
    """Decision 17: a session follows the hardware it listens to. One whose root or any part is
    kept out of the graph by its onboarder, and a raw device session, is its owner's alone."""
    from solus_api.graph.read_scope import visibility_attrs
    from solus_api.livebench.bench_subject_types import BenchSubject
    from test_bridge import _scope_of

    client = TestClient(bridge_app)
    team, project = _setup_project(client, bearer(**ALICE))
    alice, bob = _bs_teammate(client, team)
    owner, _, _ = _scope_of(bridge_app, project)
    hidden = _bs_part(project, **visibility_attrs(in_graph=False, onboarded_by=owner))
    shown = _bs_part(project)
    picked = BenchSubject(kind="parts", root_id=shown, name="arm", part_ids=[hidden])
    session = {
        "hidden_part": _bs_session(robot_entity_id=shown, part_ids=[shown, hidden]),
        "hidden_root": _bs_session(robot_entity_id=hidden),
        "picked_part": _bs_session(robot_entity_id=shown, subject=picked),
        "raw_device": _bs_session(),
    }[kind]
    bridge_app.state.bench_sessions = _bs_manager(session, owner)
    identity = str(uuid.uuid4())

    assert _bs_first(client, project, bob, identity) == 4404
    assert _bs_first(client, project, alice, identity)["type"] == "telemetry"
    assert bridge_app.state.bench_stream_users == {}


def test_a_teammate_streams_a_session_whose_root_and_parts_are_in_the_graph(
    bridge_app: FastAPI,
) -> None:
    from test_bridge import _scope_of

    client = TestClient(bridge_app)
    team, project = _setup_project(client, bearer(**ALICE))
    _, bob = _bs_teammate(client, team)
    owner, _, _ = _scope_of(bridge_app, project)
    root, part = _bs_part(project), _bs_part(project)
    session = _bs_session(robot_entity_id=root, part_ids=[part])
    bridge_app.state.bench_sessions = _bs_manager(session, owner)

    frame = _bs_first(client, project, bob, str(uuid.uuid4()))

    assert frame["type"] == "telemetry" and frame["devices"] == []


def test_an_unresolved_device_in_a_visible_session_reaches_only_the_sessions_owner(
    bridge_app: FastAPI,
) -> None:
    """A device that resolves to no entity has no visibility of its own: it is its session
    owner's, also inside a session a teammate may see."""
    import asyncio

    from test_bridge import _scope_of

    client = TestClient(bridge_app)
    team, project = _setup_project(client, bearer(**ALICE))
    alice, bob = _bs_teammate(client, team)
    owner, _, _ = _scope_of(bridge_app, project)
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), DictEntityResolver({}))
    packet = TelemetryPacket(
        device_id="usb:RAW", timestamp=datetime.now(UTC), values={"a0": 1.0}, units={}
    )
    asyncio.run(plumbing.ingest(uuid.UUID(project), packet))
    bridge_app.state.telemetry_plumbing = plumbing
    session = _bs_session(["usb:RAW"], robot_entity_id=_bs_part(project))
    bridge_app.state.bench_sessions = _bs_manager(session, owner, raw={"usb:RAW": owner})
    identity = str(uuid.uuid4())

    theirs = _bs_first(client, project, bob, identity)
    mine = _bs_first(client, project, alice, identity)

    assert theirs["type"] == "telemetry" and theirs["devices"] == []
    assert [device["device_id"] for device in mine["devices"]] == ["usb:RAW"]
    assert mine["devices"][0]["resolved_entity_id"] is None


def test_an_unresolved_device_in_a_sim_session_reaches_every_member(bridge_app: FastAPI) -> None:
    """docs/api/bench-sessions.md §6: only a REAL session's unresolved device is its owner's
    alone. A simulator's joints that map to no part reach every member who may see the session,
    as `GET /bench/telemetry-devices` and `device-recent` show them."""
    import asyncio

    from test_bridge import _scope_of

    client = TestClient(bridge_app)
    team, project = _setup_project(client, bearer(**ALICE))
    alice, bob = _bs_teammate(client, team)
    owner, _, _ = _scope_of(bridge_app, project)
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), DictEntityResolver({}))
    packet = TelemetryPacket(
        device_id="demo/joint1", timestamp=datetime.now(UTC), values={"qpos": 1.0}, units={}
    )
    asyncio.run(plumbing.ingest(uuid.UUID(project), packet))
    bridge_app.state.telemetry_plumbing = plumbing
    # Alice's simulator session: nothing rooted, nothing resolved, no unresolved device kept.
    bridge_app.state.bench_sessions = _bs_manager(_bs_session(["demo/joint1"], mode="sim"), owner)
    identity = str(uuid.uuid4())

    theirs = _bs_first(client, project, bob, identity)
    mine = _bs_first(client, project, alice, identity)

    assert [device["device_id"] for device in theirs["devices"]] == ["demo/joint1"]
    assert [device["device_id"] for device in mine["devices"]] == ["demo/joint1"]
    assert theirs["devices"][0]["resolved_entity_id"] is None


async def test_snapshot_without_a_viewer_leaves_no_unresolved_device_out() -> None:
    """`snapshot` keeps its five positional arguments: with no `viewer_id` an unresolved device
    is still shown. With one, another member's unresolved device is left out and a resolved,
    visible one is kept; the member whose device it is, and a device nobody owns, are shown."""
    project, entity = uuid.uuid4(), uuid.uuid4()
    alice, bob = uuid.uuid4(), uuid.uuid4()
    plumbing = TelemetryPlumbing(
        InMemoryTelemetryBuffer(), DictEntityResolver({(project, "arm"): entity})
    )
    for device in ("arm", "raw", "loose"):
        await plumbing.ingest(
            project,
            TelemetryPacket(
                device_id=device, timestamp=datetime.now(UTC), values={"j": 1.0}, units={}
            ),
        )
    manager = _bs_manager(_bs_session(["arm", "raw", "loose"]), raw={"raw": alice, "loose": None})

    async def shown(**viewer: uuid.UUID) -> list[str]:
        frame = await snapshot(plumbing, manager, project, uuid.uuid4(), {entity}, **viewer)
        return [device["device_id"] for device in frame["devices"]]

    assert await shown() == ["arm", "raw", "loose"]
    assert await shown(viewer_id=bob) == ["arm", "loose"]
    assert await shown(viewer_id=alice) == ["arm", "raw", "loose"]


async def _bs_streaming(manager: Any, project: uuid.UUID, owner: uuid.UUID, mode: str) -> uuid.UUID:
    """A session of `owner`'s on a real manager that has streamed one device, named after its
    mode, that resolves to nothing."""
    from test_bench_router import TapConn

    conn = TapConn()

    async def opener() -> Any:
        return conn

    record = await manager.start(
        project,
        mode=mode,
        provider="serial" if mode == "real" else "mujoco",
        label=mode,
        open_conn=opener,
        owner_user_id=owner,
        evaluate=False,
    )
    await conn.tap(
        TelemetryPacket(
            device_id=f"{mode}/joint1", timestamp=datetime.now(UTC), values={"j": 1.0}, units={}
        )
    )
    found: uuid.UUID = record.id
    return found


async def test_the_frame_and_the_session_record_hide_the_same_unresolved_devices() -> None:
    """One rule for "this device is hidden from this viewer" (`raw_devices_of_others`), on a
    real session manager: an unresolved device of a real session is its owner's alone, in the
    frame and on the record alike; a sim session's is every viewer's."""
    from solus_api.livebench.bench_subjects import present_session, raw_devices_of_others
    from solus_api.livebench.sessions import SessionManager

    project, alice, bob = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), DictEntityResolver({}))
    manager = SessionManager(plumbing)

    async def seen(session: uuid.UUID, viewer: uuid.UUID) -> tuple[list[str], list[str]]:
        frame = await snapshot(plumbing, manager, project, session, set(), viewer_id=viewer)
        record = present_session(
            manager.get(project, session),
            viewer_id=viewer,
            owner_id=manager.owner_of(project, session),
            recording=None,
            others_raw=raw_devices_of_others(manager, project, viewer),
        )
        return [device["device_id"] for device in frame["devices"]], record.device_ids

    try:
        real = await _bs_streaming(manager, project, alice, "real")
        sim = await _bs_streaming(manager, project, alice, "sim")

        assert await seen(real, bob) == ([], [])
        assert await seen(real, alice) == (["real/joint1"], ["real/joint1"])
        assert await seen(sim, bob) == (["sim/joint1"], ["sim/joint1"])
        assert await seen(sim, alice) == (["sim/joint1"], ["sim/joint1"])
    finally:
        await manager.aclose_all()


def test_a_session_that_becomes_hidden_mid_stream_closes_4403(
    bridge_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The re-authorize maps the 4404 of a now-hidden session to 4403, like every refusal."""
    from solus_api.livebench import stream
    from test_bridge import _scope_of

    monkeypatch.setattr(stream, "REAUTHORIZE_SECONDS", 0.03)
    client = TestClient(bridge_app)
    team, project = _setup_project(client, bearer(**ALICE))
    _, bob = _bs_teammate(client, team)
    owner, _, _ = _scope_of(bridge_app, project)
    manager = _bs_manager()  # a raw device session nobody owns: every member's
    bridge_app.state.bench_sessions = manager
    with client.websocket_connect(f"/ws/v1/bench/sessions/{uuid.uuid4()}") as ws:
        ws.send_json(
            {"type": "authenticate", "project_id": project, "token": bob["Authorization"][7:]}
        )
        assert ws.receive_json()["type"] == "telemetry"
        manager.owner_of.return_value = owner  # now Alice's alone
        with pytest.raises(WebSocketDisconnect) as caught:
            ws.receive_json()
        assert caught.value.code == 4403
    assert bridge_app.state.bench_stream_users == {}
