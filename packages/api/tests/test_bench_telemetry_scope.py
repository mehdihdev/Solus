"""SOLUSDEV-330 P7-25 (spec 6.D6, decided by the user): the member-posted telemetry route
(`POST .../bench/telemetry`) refuses a packet, and an observer event, whose device resolves to a
part the SENDER may not see under decision 17's view (a part kept out of the graph by another
member). Nothing of it is kept: no buffer, no capture, no observed index, no unresolved ring, no
event. It is counted `unresolved`, byte for byte the answer of a device that resolves to nothing,
so the sender learns nothing of the hidden part. The session path is unchanged.

The real app over the test database, the real `CachingEntityResolver(DbEntityResolver)`. Alice
onboards a camera kept out of the graph (its `external_ref` and one `ref_aliases` key) and a second
camera in the graph; Bob is a member, Vic a viewer, Carol a member of another team.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final

import pytest
from conftest import add_member, bearer, create_project, create_team, me
from fastapi import FastAPI
from fixtures.camera_part import camera_part
from httpx import AsyncClient, Response
from solus_api.graph.codec import to_wire
from solus_api.graph.packet import TelemetryPacket
from solus_api.graph.read_scope import visible_to
from solus_api.graph.resolver import REF_ALIASES
from solus_api.graph.telemetry import IngestedPacket, TelemetryPlumbing
from solus_api.livebench.findings.rules import SIGNAL_RULES
from solus_api.livebench.findings.window_evaluator import WindowEvaluator
from solus_api.livebench.sessions import SessionManager, SessionView
from solus_api.models import GraphEntity, utcnow
from sqlalchemy import event, not_, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from test_bench_router import TapConn
from test_in_graph import _Team, _team

_TBTSC_CAROL: Final = bearer(sub="00000000-0000-0000-0000-0000000000c5", email="carol@example.com")
_TBTSC_VIC: Final = bearer(sub="00000000-0000-0000-0000-0000000000f1", email="vic@example.com")
_TBTSC_ALIAS: Final = "tbtsc-brain/1"
_TBTSC_GHOST: Final = "ghost-device"
_TBTSC_VISIBLE_BINDING: Final = "BENCH-FIXTURE-CAMERA-0002"
_TBTSC_PERIOD: Final = timedelta(milliseconds=200)
_TBTSC_UNITS: Final = {"brightness": "%", "frame_rate": "Hz", "frame_signature": "id"}
_TBTSC_NOTHING: Final = {"accepted": 0, "unresolved": 1, "rejected": 0}


@dataclass(frozen=True)
class _TbtscBench:
    team: _Team
    camera: uuid.UUID  # Alice's, kept out of the graph
    key: str
    visible: uuid.UUID  # Alice's, in the graph
    visible_key: str


async def _tbtsc_bench(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> _TbtscBench:
    team = await _team(client, alice_headers, bob_headers)
    camera, key = await camera_part(db, team.project_id, team.alice_id, in_graph=False)
    row = await db.get(GraphEntity, camera, populate_existing=True)
    assert row is not None
    row.attrs = {**row.attrs, REF_ALIASES: [*row.attrs.get(REF_ALIASES, []), _TBTSC_ALIAS]}
    await db.commit()
    visible, visible_key = await camera_part(
        db, team.project_id, team.alice_id, name="arm_cam", binding=_TBTSC_VISIBLE_BINDING
    )
    return _TbtscBench(team, camera, key, visible, visible_key)


def _tbtsc_wire(device: str, at: datetime, brightness: float) -> dict[str, Any]:
    values = {"brightness": brightness, "frame_rate": 15.0, "frame_signature": at.timestamp()}
    packet = TelemetryPacket(device_id=device, timestamp=at, values=values, units=_TBTSC_UNITS)
    wire: dict[str, Any] = to_wire(packet)
    return wire


def _tbtsc_event(device: str, at: datetime) -> dict[str, Any]:
    return {
        "kind": "threshold_breach",
        "device_id": device,
        "signal": "brightness",
        "at": at.isoformat(),
        "value": 0.0,
    }


async def _tbtsc_post(
    client: AsyncClient,
    team: _Team,
    headers: dict[str, str],
    packets: list[dict[str, Any]],
    events: list[dict[str, Any]] | None = None,
) -> Response:
    body: dict[str, Any] = {"packets": packets, **({"events": events} if events else {})}
    return await client.post(team.url("bench", "telemetry"), json=body, headers=headers)


def _tbtsc_counts(response: Response) -> dict[str, int]:
    assert response.status_code == 200, response.text
    counts: dict[str, int] = response.json()["data"]
    return counts


async def _tbtsc_values(
    client: AsyncClient, team: _Team, headers: dict[str, str], entity: uuid.UUID
) -> list[float]:
    """Every buffered value of `entity`, as the member's `recent` read serves it."""
    response = await client.get(team.url("bench", "recent", str(entity)), headers=headers)
    assert response.status_code == 200, response.text
    signals = response.json()["data"]["signals"]
    return [point["value"] for series in signals for point in series["points"]]


async def _tbtsc_event_devices(
    client: AsyncClient, team: _Team, headers: dict[str, str]
) -> list[str]:
    response = await client.get(team.url("bench", "events"), headers=headers)
    assert response.status_code == 200, response.text
    return [row["device_id"] for row in response.json()["data"]]


async def _tbtsc_device_recent(
    client: AsyncClient, team: _Team, headers: dict[str, str], device: str
) -> list[float]:
    response = await client.get(
        team.url("bench", "device-recent"), params={"device_id": device}, headers=headers
    )
    assert response.status_code == 200, response.text
    rows = response.json()["data"]["devices"]
    return [
        point["value"] for row in rows for series in row["signals"] for point in series["points"]
    ]


async def _tbtsc_limit(
    client: AsyncClient, team: _Team, headers: dict[str, str], part: uuid.UUID, **values: float
) -> None:
    """The onboarder's limits on a part, through onboarding's config route (as P5-19's rig)."""
    url = team.url("hardware", "entities", str(part), "config")
    read = (await client.get(url, headers=headers)).json()["data"]
    config, component = read["config"], read["config"]["component"]
    held = (component.get("limits") or {}).get("values", {})
    provenance = {
        **config["provenance"],
        **{f"component.limits.values.{name}": {"by": "user"} for name in values},
    }
    limits = {"values": {**held, **values}}
    body = {**config, "component": {**component, "limits": limits}, "provenance": provenance}
    put = await client.put(
        url, headers={**headers, "If-Match": str(read["version"])}, json={"config": body}
    )
    assert put.status_code == 200, put.text


class _TbtscClock:
    """The evaluator's wall clock, moved by the test."""

    def __init__(self, at: datetime) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


async def _tbtsc_never(seconds: float) -> None:
    await asyncio.Event().wait()


@dataclass
class _TbtscSession:
    manager: SessionManager
    conn: TapConn
    judges: list[tuple[WindowEvaluator, SessionView]]


async def _tbtsc_session(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, team: _Team, clock: _TbtscClock
) -> _TbtscSession:
    """Alice's real session (a fake connection), its real evaluator kept to be ticked by hand."""
    state = app.state
    manager: SessionManager = state.bench_sessions
    judges: list[tuple[WindowEvaluator, SessionView]] = []

    def factory(view: SessionView) -> WindowEvaluator:
        judge = WindowEvaluator(
            state.telemetry_plumbing._buffer,
            state.sessionmaker,
            state.envelope_cache,
            SIGNAL_RULES,
            state.bench_events,
            now=clock,
            sleep=_tbtsc_never,
        )
        judges.append((judge, view))
        return judge

    monkeypatch.setattr(manager, "_evaluator_factory", factory)
    conn = TapConn()

    async def open_conn() -> TapConn:
        return conn

    await manager.start(
        team.project_id,
        mode="real",
        provider="robot",
        label="Camera",
        open_conn=open_conn,
        owner_user_id=team.alice_id,
    )
    return _TbtscSession(manager, conn, judges)


async def _tbtsc_tap(rig: _TbtscSession, key: str, at: datetime, brightness: float) -> None:
    packet = TelemetryPacket(
        device_id=key,
        timestamp=at,
        values={"brightness": brightness, "frame_rate": 15.0, "frame_signature": at.timestamp()},
        units=_TBTSC_UNITS,
    )
    await rig.conn.tap(packet)


def _tbtsc_stretch(start: datetime, count: int) -> list[datetime]:
    return [start + _TBTSC_PERIOD * n for n in range(count)]


# ---------------------------------------------------------------------------- the rule


async def test_a_member_posts_for_a_visible_part_and_it_is_ingested(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    bench = await _tbtsc_bench(client, db, alice_headers, bob_headers)

    answer = await _tbtsc_post(
        client, bench.team, bob_headers, [_tbtsc_wire(bench.visible_key, utcnow(), 42.0)]
    )

    assert _tbtsc_counts(answer) == {"accepted": 1, "unresolved": 0, "rejected": 0}
    assert 42.0 in await _tbtsc_values(client, bench.team, bob_headers, bench.visible)


async def test_a_member_posting_for_a_part_hidden_from_them_ingests_nothing(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bench = await _tbtsc_bench(client, db, alice_headers, bob_headers)
    team, plumbing = bench.team, app.state.telemetry_plumbing
    await _tbtsc_limit(client, team, alice_headers, bench.camera, brightness_min_pct=25)
    base = utcnow()
    clock = _TbtscClock(base + timedelta(seconds=10))
    rig = await _tbtsc_session(app, monkeypatch, team, clock)
    try:
        for at in _tbtsc_stretch(base, 3):  # Alice's own session streams a bright picture
            await _tbtsc_tap(rig, bench.key, at, 50.0)
        mine = await _tbtsc_values(client, team, alice_headers, bench.camera)
        handed: list[IngestedPacket] = []
        monkeypatch.setattr(plumbing, "capture_sink", handed.append)

        for device, start in ((bench.key, 1.0), (_TBTSC_ALIAS, 2.0)):  # Bob's "dark" values
            stretch = _tbtsc_stretch(base + timedelta(seconds=start), 5)
            packets = [_tbtsc_wire(device, at, 0.0) for at in stretch]
            answer = await _tbtsc_post(
                client, team, bob_headers, packets[:1], [_tbtsc_event(device, stretch[0])]
            )
            assert _tbtsc_counts(answer) == _TBTSC_NOTHING
            answer = await _tbtsc_post(client, team, bob_headers, packets[1:])
            assert _tbtsc_counts(answer) == {"accepted": 0, "unresolved": 4, "rejected": 0}

        assert await _tbtsc_values(client, team, alice_headers, bench.camera) == mine
        assert handed == []
        system_observed = plumbing.observed_device_ids(team.project_id)
        assert _TBTSC_ALIAS not in system_observed
        for device in (bench.key, _TBTSC_ALIAS):
            assert 0.0 not in await _tbtsc_device_recent(client, team, alice_headers, device)
            assert plumbing._device_rings.get(team.project_id, {}).get(device) is None
        snapshot = await plumbing.snapshot_device(team.project_id, _TBTSC_ALIAS)
        assert snapshot.resolved_entity_id is None and snapshot.signals == []
        events = await _tbtsc_event_devices(client, team, alice_headers)
        assert bench.key not in events and _TBTSC_ALIAS not in events

        ((judge, view),) = rig.judges
        assert await judge.tick(view) == []  # nothing of Bob's reaches Alice's judge
        # the control: the same dark values, posted by Alice herself, are judged
        later = _tbtsc_stretch(base + timedelta(seconds=11), 5)
        answer = await _tbtsc_post(
            client, team, alice_headers, [_tbtsc_wire(bench.key, at, 0.0) for at in later]
        )
        assert _tbtsc_counts(answer) == {"accepted": 5, "unresolved": 0, "rejected": 0}
        clock.at = base + timedelta(seconds=20)
        assert await judge.tick(view) != []
    finally:
        await rig.manager.aclose_all()


async def test_the_hidden_answer_equals_the_unknown_device_answer_byte_for_byte(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    bench = await _tbtsc_bench(client, db, alice_headers, bob_headers)
    now = utcnow()

    for count in (1, 3):
        stretch = _tbtsc_stretch(now, count)
        ghost = await _tbtsc_post(
            client, bench.team, bob_headers, [_tbtsc_wire(_TBTSC_GHOST, at, 0.0) for at in stretch]
        )
        hidden = await _tbtsc_post(
            client, bench.team, bob_headers, [_tbtsc_wire(bench.key, at, 0.0) for at in stretch]
        )

        assert ghost.status_code == hidden.status_code == 200
        assert hidden.content == ghost.content
        assert _tbtsc_counts(hidden) == {"accepted": 0, "unresolved": count, "rejected": 0}


async def test_the_onboarder_posting_for_their_own_hidden_part_is_ingested(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    bench = await _tbtsc_bench(client, db, alice_headers, bob_headers)

    answer = await _tbtsc_post(
        client, bench.team, alice_headers, [_tbtsc_wire(bench.key, utcnow(), 33.0)]
    )

    assert _tbtsc_counts(answer) == {"accepted": 1, "unresolved": 0, "rejected": 0}
    assert 33.0 in await _tbtsc_values(client, bench.team, alice_headers, bench.camera)


async def test_a_mixed_batch_ingests_the_visible_packets_only(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    bench = await _tbtsc_bench(client, db, alice_headers, bob_headers)
    team, now = bench.team, utcnow()
    devices = (bench.visible_key, bench.key, _TBTSC_GHOST)
    packets = [_tbtsc_wire(device, now, 7.0) for device in devices]

    answer = await _tbtsc_post(
        client,
        team,
        bob_headers,
        [*packets, {"ts_us": "garbage"}],
        [_tbtsc_event(device, now) for device in devices],
    )

    assert _tbtsc_counts(answer) == {"accepted": 1, "unresolved": 2, "rejected": 1}
    assert 7.0 in await _tbtsc_values(client, team, alice_headers, bench.visible)
    assert await _tbtsc_values(client, team, alice_headers, bench.camera) == []
    events = await _tbtsc_event_devices(client, team, alice_headers)
    assert sorted(events) == sorted([bench.visible_key, _TBTSC_GHOST])


async def test_cross_team_is_unchanged(
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    bench = await _tbtsc_bench(client, db, alice_headers, bob_headers)
    team, now = bench.team, utcnow()
    await me(client, _TBTSC_CAROL)
    carol_team = await create_team(client, _TBTSC_CAROL)
    carol_project = await create_project(client, _TBTSC_CAROL, carol_team["id"])
    await me(client, _TBTSC_VIC)
    await add_member(
        client, alice_headers, _TBTSC_VIC, {"email": "vic@example.com"}, team.team, "viewer"
    )
    packet = [_tbtsc_wire(bench.key, now, 0.0)]

    theirs = await client.post(
        f"/api/v1/projects/{carol_project['id']}/bench/telemetry",
        json={"packets": packet},
        headers=_TBTSC_CAROL,
    )

    assert _tbtsc_counts(theirs) == _TBTSC_NOTHING
    assert await _tbtsc_values(client, team, alice_headers, bench.camera) == []
    assert (await _tbtsc_post(client, team, _TBTSC_CAROL, packet)).status_code == 404
    assert (await _tbtsc_post(client, team, _TBTSC_VIC, packet)).status_code == 403
    assert (await _tbtsc_post(client, team, {}, packet)).status_code == 401
    assert await _tbtsc_values(client, team, alice_headers, bench.camera) == []


async def test_the_session_path_is_unchanged(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bench = await _tbtsc_bench(client, db, alice_headers, bob_headers)
    team, plumbing = bench.team, app.state.telemetry_plumbing
    now = utcnow()
    packet = TelemetryPacket(device_id=bench.key, timestamp=now, values={"brightness": 11.0})

    pumped = await plumbing.ingest(team.project_id, packet)  # the session pump's call
    refused = await plumbing.ingest(
        team.project_id,
        packet.model_copy(update={"values": {"brightness": 12.0}}),
        refuse=frozenset({bench.camera}),
    )

    assert (pumped.entity_id, pumped.accepted) == (bench.camera, 1)
    assert (refused.entity_id, refused.accepted, refused.signals) == (None, 0, [])
    rig = await _tbtsc_session(app, monkeypatch, team, _TbtscClock(now))
    try:
        await _tbtsc_tap(rig, bench.key, now + timedelta(seconds=1), 13.0)
        values = await _tbtsc_values(client, team, alice_headers, bench.camera)
    finally:
        await rig.manager.aclose_all()
    assert 11.0 in values and 13.0 in values and 12.0 not in values


async def test_only_lands_a_packet_on_a_part_it_names_and_keeps_nothing_else(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P10 (S1): a robot link's allow-list. `only` not naming the resolved part (or empty) is
    the unresolved answer, nothing kept (no capture, no buffer, no ring); naming it, or None
    (no link), lands as before."""
    bench = await _tbtsc_bench(client, db, alice_headers, bob_headers)
    team, plumbing = bench.team, app.state.telemetry_plumbing
    handed: list[IngestedPacket] = []
    monkeypatch.setattr(plumbing, "capture_sink", handed.append)
    now = utcnow()

    def packet(value: float) -> TelemetryPacket:
        return TelemetryPacket(device_id=bench.key, timestamp=now, values={"brightness": value})

    for value, only in ((21.0, frozenset({bench.visible})), (22.0, frozenset())):
        kept = await plumbing.ingest(team.project_id, packet(value), only=only)
        assert (kept.entity_id, kept.accepted, kept.signals) == (None, 0, [])
    assert handed == []
    assert plumbing._device_rings.get(team.project_id, {}).get(bench.key) is None
    assert await _tbtsc_values(client, team, alice_headers, bench.camera) == []

    named = await plumbing.ingest(team.project_id, packet(23.0), only=frozenset({bench.camera}))
    unlinked = await plumbing.ingest(team.project_id, packet(24.0), only=None)

    assert (named.entity_id, named.accepted) == (bench.camera, 1)
    assert (unlinked.entity_id, unlinked.accepted) == (bench.camera, 1)
    assert len(handed) == 2
    assert await _tbtsc_values(client, team, alice_headers, bench.camera) == [23.0, 24.0]


# ---------------------------------------------------------------------------- performance


class _TbtscCountingResolver:
    def __init__(self, inner: Any) -> None:
        self.inner, self.calls = inner, 0

    async def resolve(
        self, project_id: uuid.UUID, device_id: str, *, source: str | None = None
    ) -> uuid.UUID | None:
        self.calls += 1
        found: uuid.UUID | None = await self.inner.resolve(project_id, device_id, source=source)
        return found


@contextmanager
def _tbtsc_statements(engine: AsyncEngine) -> Iterator[list[str]]:
    seen: list[str] = []

    def note(*args: Any) -> None:
        seen.append(str(args[2]))

    event.listen(engine.sync_engine, "before_cursor_execute", note)
    try:
        yield seen
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", note)


async def _tbtsc_counted_post(
    client: AsyncClient,
    engine: AsyncEngine,
    plumbing: TelemetryPlumbing,
    team: _Team,
    headers: dict[str, str],
    body: tuple[list[dict[str, Any]], list[dict[str, Any]]],
) -> tuple[int, list[str]]:
    """(inner resolver calls, statements) of one post, the resolver's cache cleared first."""
    caching = plumbing._resolver
    caching._cache.clear()  # type: ignore[attr-defined]
    counting = _TbtscCountingResolver(caching._inner)  # type: ignore[attr-defined]
    caching._inner = counting  # type: ignore[attr-defined]
    try:
        with _tbtsc_statements(engine) as seen:
            answer = await _tbtsc_post(client, team, headers, *body)
    finally:
        caching._inner = counting.inner  # type: ignore[attr-defined]
    assert answer.status_code == 200, answer.text
    return counting.calls, list(seen)


async def test_the_check_adds_no_query_per_packet(
    client: AsyncClient,
    app: FastAPI,
    engine: AsyncEngine,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    bench = await _tbtsc_bench(client, db, alice_headers, bob_headers)
    devices = (bench.visible_key, bench.key, _TBTSC_GHOST)
    now = utcnow()
    packets = [
        _tbtsc_wire(devices[n % 3], now + timedelta(milliseconds=n), 1.0) for n in range(500)
    ]
    body = (packets, [_tbtsc_event(device, now) for device in devices])
    plumbing = app.state.telemetry_plumbing

    hers = await _tbtsc_counted_post(client, engine, plumbing, bench.team, alice_headers, body)
    his = await _tbtsc_counted_post(client, engine, plumbing, bench.team, bob_headers, body)

    # the `hidden_ids` read as the scope builds it (ids are bound, so one text for any viewer)
    hidden_read = select(GraphEntity.id).where(
        GraphEntity.project_id == bench.team.project_id, not_(visible_to(bench.team.alice_id))
    )
    hidden_sql = str(hidden_read.compile(dialect=engine.sync_engine.dialect))
    assert hers[0] == his[0]
    assert len(hers[1]) == len(his[1])
    assert hers[1].count(hidden_sql) == his[1].count(hidden_sql) == 1
