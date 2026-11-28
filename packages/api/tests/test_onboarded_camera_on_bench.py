"""SOLUSDEV-330 P5C-02 (P5C spec 1.1, 1.9; decision 17): a camera part made by onboarding's own
card path is a camera on the bench exactly as P5's fixture part is.

The parts are built by `create_camera_parts` (never by hand-written attrs): a `usb_video` binding,
the device key `uvc:<binding>`, the five channels. This file proves the two sides agree: the
part views list the key, the camera start keys its stream row by it, its measure packets resolve
to it, the Data check lists its limits, and a camera part that is not in the graph is its
onboarder's alone on every read touched here. No camera is opened and no source file changes.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import create_project, create_team, me
from fastapi import FastAPI
from fixtures.camera_part import CAMERA_CHANNELS as FIXTURE_CHANNELS
from httpx import AsyncClient
from solus_api.hardware import camera_parts
from solus_api.hardware.store import read_entity_config
from solus_api.livebench.local_media import LOCAL_MEDIA
from solus_api.livebench.session_stream_types import MEDIA_CODEC, MediaOpen
from solus_api.models import DataEvent, User
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from test_in_graph import _team
from test_local_media import _tlm_ingested, _tlm_packet, _tlm_until, _TlmParked, _TlmRig

_TOC_SERIAL = "SNP5C0001"
_TOC_PORT = "port-7-7.7"
_TOC_STRANGER = "uvc:SNP5C0002"
_TOC_SERIAL_KEY = f"uvc:{_TOC_SERIAL}"
_TOC_PORT_KEY = f"uvc:{_TOC_PORT}"
_TOC_SECRETS = (_TOC_SERIAL, "7-7.7")
_TOC_KEY = uuid.UUID("5c000002-0000-4000-8000-000000000001")


async def _toc_make(
    db: AsyncSession, project: uuid.UUID, user: uuid.UUID, robot: uuid.UUID | None = None
) -> dict[str, uuid.UUID]:
    """Both camera parts through onboarding's own function (never by hand)."""
    created = await camera_parts.create_camera_parts(
        db,
        project,
        user,
        picks=[(_TOC_SERIAL, "serial cam"), (_TOC_PORT, "port cam")],
        robot_id=robot,
        key=_TOC_KEY,
    )
    await db.commit()
    bindings = (_TOC_SERIAL, _TOC_PORT)
    return {b: uuid.UUID(str(row["id"])) for b, row in zip(bindings, created, strict=True)}


@pytest.fixture
async def _toc_rig(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> AsyncIterator[tuple[_TlmRig, dict[str, uuid.UUID]]]:
    """A rig as `tlm` builds it, on onboarding's serial camera part, out of the graph."""
    team = await _team(client, alice_headers, bob_headers)
    await db.execute(update(User).values(data_collection_consent=True))
    await db.commit()
    ids = await _toc_make(db, team.project_id, team.alice_id)
    manager = app.state.bench_sessions
    real = manager._evaluator_factory
    assert real is not None
    rig = _TlmRig(client, app, team, alice_headers, ids[_TOC_SERIAL], _TOC_SERIAL_KEY, real)
    monkeypatch.setattr(manager, "_evaluator_factory", lambda view: _TlmParked(rig.views, view))
    monkeypatch.setattr(app.state.write_ups, "complete", None)  # no model is ever called
    monkeypatch.setattr(app.state.bench_runs, "spool_dir", tmp_path / "spool")
    yield rig, ids
    await app.state.bench_runs.aclose()
    await app.state.write_ups.aclose()
    await manager.aclose_all()


async def _toc_views(
    client: AsyncClient, rig: _TlmRig, headers: dict[str, str]
) -> dict[str, dict[str, Any]]:
    """The part views the caller sees, by entity id."""
    response = await client.get(rig.url("part-views"), headers=headers)
    assert response.status_code == 200, response.text
    return {row["entity_id"]: row for row in response.json()["data"]["parts"]}


async def _toc_payloads(db: AsyncSession) -> list[str]:
    rows = await db.scalars(select(DataEvent.payload))
    return [json.dumps(row, sort_keys=True) for row in rows]


def _toc_clean(texts: list[str]) -> bool:
    return not any(secret in text for text in texts for secret in _TOC_SECRETS)


def test_onboardings_channels_are_the_fixtures_channels() -> None:
    assert camera_parts.CAMERA_CHANNELS == FIXTURE_CHANNELS


async def test_the_stored_config_declares_the_same_channels_name_unit_and_display(
    _toc_rig: tuple[_TlmRig, dict[str, uuid.UUID]], db: AsyncSession
) -> None:
    rig, ids = _toc_rig

    _, stored = await read_entity_config(db, rig.team.project_id, ids[_TOC_SERIAL])

    assert stored is not None and stored.component is not None
    declared = [(row.name, row.unit, str(row.display)) for row in stored.component.telemetry]
    assert declared == list(FIXTURE_CHANNELS)
    view = (await _toc_views(rig.client, rig, rig.headers))[str(ids[_TOC_SERIAL])]
    listed = [(c["name"], c.get("unit"), c["display"]) for c in view["channels"]]
    assert listed == list(FIXTURE_CHANNELS)


async def test_the_part_views_list_the_uvc_key_first_to_the_onboarder_and_nothing_to_a_teammate(
    _toc_rig: tuple[_TlmRig, dict[str, uuid.UUID]], bob_headers: dict[str, str]
) -> None:
    rig, ids = _toc_rig

    mine = await _toc_views(rig.client, rig, rig.headers)
    theirs = await _toc_views(rig.client, rig, bob_headers)

    assert mine[str(ids[_TOC_SERIAL])]["device_keys"][0] == _TOC_SERIAL_KEY
    assert mine[str(ids[_TOC_PORT])]["device_keys"][0] == _TOC_PORT_KEY
    assert mine[str(ids[_TOC_SERIAL])]["in_graph"] is False
    assert not {str(p) for p in ids.values()} & set(theirs)
    assert not any(
        key.endswith(_TOC_SECRETS) for row in theirs.values() for key in row["device_keys"]
    )


async def test_the_video_channel_is_what_gives_the_part_a_camera_window(
    _toc_rig: tuple[_TlmRig, dict[str, uuid.UUID]],
) -> None:
    rig, ids = _toc_rig

    view = (await _toc_views(rig.client, rig, rig.headers))[str(ids[_TOC_SERIAL])]

    assert [c["name"] for c in view["channels"] if c["display"] == "video"] == ["frame"]


async def test_the_onboarders_start_keys_its_stream_row_by_the_uvc_key(
    _toc_rig: tuple[_TlmRig, dict[str, uuid.UUID]], bob_headers: dict[str, str]
) -> None:
    rig, ids = _toc_rig

    started = await rig.start(ids[_TOC_SERIAL])

    assert started.status_code == 201, started.text
    data = started.json()["data"]
    assert data["provider"] == LOCAL_MEDIA
    conn = rig.conn(uuid.UUID(data["id"]))
    assert conn.cameras == {ids[_TOC_SERIAL]: _TOC_SERIAL_KEY}
    row = conn.open_stream(
        MediaOpen(
            type="open",
            part_id=ids[_TOC_SERIAL],
            kind="video",
            codec=MEDIA_CODEC,
            width=640,
            height=360,
            fps=15,
        ),
        datetime.now(UTC),
    )
    assert (row.part_id, row.device_id) == (ids[_TOC_SERIAL], _TOC_SERIAL_KEY)
    record = await rig.read(uuid.UUID(data["id"]))
    assert [s["device_id"] for s in record["streams"]] == [_TOC_SERIAL_KEY]
    hidden = await rig.client.get(rig.url("sessions", data["id"]), headers=bob_headers)
    assert hidden.status_code == 404, hidden.text


async def test_a_teammate_and_another_team_get_the_answer_of_an_unknown_part(
    _toc_rig: tuple[_TlmRig, dict[str, uuid.UUID]],
    bob_headers: dict[str, str],
    client: AsyncClient,
) -> None:
    rig, ids = _toc_rig
    unknown = await client.post(
        rig.url("sessions"),
        headers=bob_headers,
        json={"mode": "real", "config": {"provider": LOCAL_MEDIA, "part_ids": [str(uuid.uuid4())]}},
    )

    for part in ids.values():
        refused = await client.post(
            rig.url("sessions"),
            headers=bob_headers,
            json={"mode": "real", "config": {"provider": LOCAL_MEDIA, "part_ids": [str(part)]}},
        )
        assert refused.status_code == 404, refused.text
        assert refused.json() == unknown.json()
    assert rig.app.state.bench_sessions.list(rig.team.project_id) == []


async def test_a_member_of_another_team_gets_404_on_either_project(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    alice = await me(client, alice_headers)
    await me(client, bob_headers)
    team_a = await create_team(client, alice_headers, "Team A")
    project_a = await create_project(client, alice_headers, team_a["id"])
    team_b = await create_team(client, bob_headers, "Team B")
    project_b = await create_project(client, bob_headers, team_b["id"])
    ids = await _toc_make(db, uuid.UUID(project_a["id"]), uuid.UUID(alice["id"]))
    body = {
        "mode": "real",
        "config": {"provider": LOCAL_MEDIA, "part_ids": [str(ids[_TOC_SERIAL])]},
    }

    answers = [
        await client.post(
            f"/api/v1/projects/{project['id']}/bench/sessions", headers=bob_headers, json=body
        )
        for project in (project_a, project_b)
    ]

    assert [a.status_code for a in answers] == [404, 404], [a.text for a in answers]
    for project in (project_a, project_b):
        assert app.state.bench_sessions.list(uuid.UUID(project["id"])) == []


async def test_a_packet_keyed_by_the_uvc_key_resolves_and_another_key_is_counted_unresolved(
    _toc_rig: tuple[_TlmRig, dict[str, uuid.UUID]],
) -> None:
    rig, ids = _toc_rig
    session_id = await rig.started()
    now = datetime.now(UTC)
    conn = rig.conn(session_id)

    refused = conn.feed(
        [
            _tlm_packet(_TOC_SERIAL_KEY, now, 0, brightness=2.0, frame_rate=15.0),
            _tlm_packet(_TOC_STRANGER, now, 0, brightness=77.5),
        ]
    )
    await _tlm_until(lambda: _tlm_ingested(rig, session_id) == 1, "the camera's packet")
    await _tlm_until(
        lambda: (
            rig.app.state.bench_sessions.get(rig.team.project_id, session_id).counts
            == {"ingested": 1, "unresolved": 1}
        ),
        "the stranger counted",
    )

    assert refused == 0
    record = await rig.read(session_id)
    assert record["counts"] == {"ingested": 1, "unresolved": 1}
    assert record["part_ids"] == [str(ids[_TOC_SERIAL])]
    # the stranger key is listed as an unresolved device, and no part of its own appears
    assert _TOC_SERIAL_KEY in record["device_ids"]
    assert _TOC_STRANGER in record["device_ids"]
    assert record["subject"]["part_ids"] == [str(ids[_TOC_SERIAL])]
    # spec P5C-02 item 4: no part's series holds the stranger's value; the camera's holds its own
    brightness = {name: await _toc_brightness(rig, part) for name, part in ids.items()}
    assert brightness[_TOC_SERIAL] == [2.0]
    assert all(77.5 not in values for values in brightness.values())


async def _toc_brightness(rig: _TlmRig, part_id: uuid.UUID) -> list[float]:
    """The part's recent brightness points, as its onboarder reads them."""
    response = await rig.client.get(rig.url("recent", str(part_id)), headers=rig.headers)
    assert response.status_code == 200, response.text
    series = response.json()["data"]["signals"]
    return [p["value"] for s in series if s["signal"] == "brightness" for p in s["points"]]


async def test_the_data_check_lists_the_limits_of_the_onboarded_cameras_measures(
    _toc_rig: tuple[_TlmRig, dict[str, uuid.UUID]],
) -> None:
    """As P5's fixture part: a bright, fast stream breaks the brightness and frame_rate limits."""
    rig, ids = _toc_rig
    session_id = await rig.started()
    at = datetime.now(UTC)

    refused = rig.conn(session_id).feed(
        [
            _tlm_packet(
                _TOC_SERIAL_KEY,
                at + timedelta(milliseconds=200 * n),
                n,
                brightness=40.0 + n,
                frame_rate=15.0,
                frame_signature=float(1000 + n),
            )
            for n in range(10)
        ]
    )
    await _tlm_until(lambda: _tlm_ingested(rig, session_id) == 10, "10 packets ingested")
    view = rig.views[-1]
    await rig.judge(view).tick(view)

    assert refused == 0
    checks = await rig.client.get(
        rig.url("sessions", str(session_id), "checks"), headers=rig.headers
    )
    assert checks.status_code == 200, checks.text
    (part,) = checks.json()["data"]["parts"]
    assert part["part_id"] == str(ids[_TOC_SERIAL])
    unmet = {(row["rule_id"], row["name"]) for row in part["unmet"]}
    assert ("sensor_out_of_range", "brightness.limit") in unmet
    assert ("sensor_out_of_range", "frame_rate.limit") in unmet


async def test_the_port_camera_resolves_by_its_own_uvc_port_key(
    _toc_rig: tuple[_TlmRig, dict[str, uuid.UUID]],
) -> None:
    rig, ids = _toc_rig
    session_id = await rig.started(ids[_TOC_PORT])

    rig.conn(session_id).feed([_tlm_packet(_TOC_PORT_KEY, datetime.now(UTC), 0, brightness=3.0)])
    await _tlm_until(lambda: _tlm_ingested(rig, session_id) == 1, "the port camera's packet")

    record = await rig.read(session_id)
    assert record["part_ids"] == [str(ids[_TOC_PORT])]
    assert record["device_ids"] == [_TOC_PORT_KEY]


# ------------------------------------------------------------------------------- 5 under a robot


async def test_under_a_robot_in_the_graph_a_teammate_sees_the_part_and_opens_a_session_of_their_own(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    robot = await client.post(
        team.url("hardware", "entities"),
        headers={**alice_headers, "Idempotency-Key": str(uuid.uuid4())},
        json={"kind": "robot", "name": "camera rig"},
    )
    assert robot.status_code == 201, robot.text
    ids = await _toc_make(
        db, team.project_id, team.alice_id, uuid.UUID(robot.json()["data"]["entity"]["id"])
    )
    manager = app.state.bench_sessions
    monkeypatch.setattr(app.state.bench_runs, "spool_dir", tmp_path / "spool")
    rig = _TlmRig(
        client,
        app,
        team,
        bob_headers,
        ids[_TOC_SERIAL],
        _TOC_SERIAL_KEY,
        manager._evaluator_factory,
    )

    try:
        seen = await _toc_views(client, rig, bob_headers)
        mine = await _TlmRig(
            client, app, team, alice_headers, ids[_TOC_SERIAL], _TOC_SERIAL_KEY, rig.judge
        ).started()
        theirs = await rig.started()
    finally:
        await app.state.bench_runs.aclose()
        await manager.aclose_all()

    assert seen[str(ids[_TOC_SERIAL])]["device_keys"][0] == _TOC_SERIAL_KEY
    assert theirs != mine


# ------------------------------------------------------------------------------- 6 no binding


async def test_no_event_and_no_log_line_carries_the_binding(
    _toc_rig: tuple[_TlmRig, dict[str, uuid.UUID]],
    db: AsyncSession,
    caplog: pytest.LogCaptureFixture,
) -> None:
    rig, ids = _toc_rig
    caplog.set_level(logging.INFO)
    session_id = await rig.started()
    conn = rig.conn(session_id)
    now = datetime.now(UTC)
    conn.feed(
        [
            _tlm_packet(_TOC_SERIAL_KEY, now, 0, brightness=2.0),
            _tlm_packet(_TOC_STRANGER, now, 0, brightness=1.0),
        ]
    )
    await _tlm_until(lambda: _tlm_ingested(rig, session_id) == 1, "the camera's packet")
    stopped = await rig.client.post(
        rig.url("sessions", str(session_id), "stop"), headers=rig.headers
    )

    assert stopped.status_code == 200, stopped.text
    payloads = await _toc_payloads(db)
    assert payloads, "the session start emits at least one event"
    assert _toc_clean(payloads)
    assert _toc_clean([record.getMessage() for record in caplog.records])
    assert set(ids) == {_TOC_SERIAL, _TOC_PORT}  # both parts were made by the card's own code
