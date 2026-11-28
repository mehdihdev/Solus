"""SOLUSDEV-330 P10-14: `POST /bench/sessions` for a robot with a robot computer (P10 spec 1.13,
1.14, 1.16; decision 17).

No route changes: a robot with a robot computer starts like any robot. Its gates refuse before
anything reaches the computer: another team 404, a viewer 403, a teammate who may see the robot
but did not connect the computer reads onboarding's sentence on the computer and every brain
behind it (and no ssh is spawned), a root login and a production API are refused (no socket),
and with no approved install card the computer is `streamer_missing`: the answer itself when it
is the robot's only brain, an unreachable row beside a laptop board. The seventh start in a
minute is 429 with `Retry-After`, its `rate_limit.exceeded` committed first. A robot of one laptop
board and one robot computer opens as one session; stopping it ends the link (`bye`).
"""

# ruff: noqa: F401, F811 — the rig's fixtures are imported into this namespace for pytest to find
from __future__ import annotations

import uuid
from typing import Any

import pytest
from conftest import bearer
from fastapi import FastAPI
from hardware_host_rig import HcKey, hc_identity, hc_keys, hc_room
from httpx import AsyncClient, Response
from livebench.stream.spawn import StreamerStartError
from solus_api.livebench.robot_link import link_connection
from solus_api.livebench.robot_link import link_planning as lp
from solus_api.livebench.robot_link.link_types import LINK_STARTS_PER_MINUTE
from solus_api.models import DataEvent, GraphEntity, Membership, Role, User
from solus_api.services.machines import MachineIn, upsert_machine
from sqlalchemy import select
from test_link_planning import (
    CONNECT_FIRST,
    LAPTOP,
    TlpHosts,
    TlpLocal,
    TlpRobot,
    TlpStreams,
    tlp_behind,
    tlp_bound,
    tlp_card,
    tlp_hosts,
    tlp_local,
    tlp_peer,
    tlp_robot,
    tlp_streams,
)
from test_ssh_hosts import World, _team_project

pytestmark = pytest.mark.skipif(
    __import__("shutil").which("ssh-keygen") is None, reason="ssh-keygen missing"
)

WAIT_S = 5.0


@pytest.fixture
def tbc_app(app: FastAPI, tlp_bound: Any, tlp_local: TlpLocal) -> FastAPI:
    """The real app with the fake runner, bound for the link runner as its startup binds it."""
    app.state.bench_local = tlp_local
    lp.bind_link_app(app.state)
    return app


def _tbc_headers(user: User) -> dict[str, str]:
    headers: dict[str, str] = bearer(user.supabase_user_id, user.email)
    return headers


async def _tbc_start(client: AsyncClient, w: World, user: User, robot: uuid.UUID) -> Response:
    return await client.post(
        f"/api/v1/projects/{w.project.id}/bench/sessions",
        headers=_tbc_headers(user),
        json={"mode": "real", "config": {"provider": "robot", "robot_entity_id": str(robot)}},
    )


def _tbc_error(response: Response) -> tuple[int, str, str]:
    error = response.json()["error"]
    return response.status_code, error["code"], error["message"]


async def _tbc_user(w: World, tag: str) -> User:
    unique = f"{tag}-{uuid.uuid4().hex[:8]}"
    user = User(
        supabase_user_id=f"sub-{unique}",
        email=f"{unique}@example.com",
        data_collection_consent=True,
    )
    w.db.add(user)
    await w.db.flush()
    return user


async def _tbc_visible(w: World, rover: TlpRobot) -> None:
    """The robot and its computer in the graph: every teammate may see them."""
    for entity_id in (rover.robot, rover.brain):
        entity = await w.db.get(GraphEntity, entity_id)
        assert entity is not None
        entity.attrs = {
            k: v for k, v in entity.attrs.items() if k not in ("in_graph", "onboarded_by")
        }
    await w.db.commit()


async def test_another_team_gets_404_and_a_viewer_403_and_nothing_is_spawned(
    tbc_app: FastAPI, client: AsyncClient, hc_room: World, hc_keys: dict[str, HcKey],
    tlp_hosts: TlpHosts, tlp_streams: TlpStreams,
) -> None:  # fmt: skip
    rover = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts)
    await tlp_card(hc_room, rover.brain)
    outsider = await _tbc_user(hc_room, "b")
    await _team_project(hc_room.db, "team-b", outsider)
    viewer = await _tbc_user(hc_room, "v")
    hc_room.db.add(Membership(team_id=hc_room.project.team_id, user_id=viewer.id, role=Role.VIEWER))
    await hc_room.db.commit()

    foreign = await _tbc_start(client, hc_room, outsider, rover.robot)
    viewed = await _tbc_start(client, hc_room, viewer, rover.robot)

    assert foreign.status_code == 404, foreign.text
    assert viewed.status_code == 403, viewed.text
    assert tlp_streams.calls == [] and "host" not in tlp_hosts.names()


async def test_a_teammate_who_did_not_connect_the_computer_reads_onboardings_sentence(
    tbc_app: FastAPI, client: AsyncClient, hc_room: World, hc_keys: dict[str, HcKey],
    tlp_hosts: TlpHosts, tlp_local: TlpLocal, tlp_streams: TlpStreams,
) -> None:  # fmt: skip
    rover = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts, LAPTOP,
                            tlp_behind("usb_serial", "RELAY1"))  # fmt: skip
    await tlp_card(hc_room, rover.brain)
    await tlp_card(hc_room, rover.brain, user=hc_room.mate)  # a card is no connection
    await _tbc_visible(hc_room, rover)
    await upsert_machine(hc_room.db, hc_room.project.id, hc_room.mate.id, "mate-box",
                         MachineIn(hostname="mate", os="linux", arch="x86_64"))  # fmt: skip
    await hc_room.db.commit()
    tlp_local.host_id = "mate-box"  # the teammate's own local API

    response = await _tbc_start(client, hc_room, hc_room.mate, rover.robot)

    assert response.status_code == 201, response.text
    assert response.json()["data"]["device"]["unreachable"] == [
        {"device_ref": rover.ref, "error": CONNECT_FIRST},
        {"device_ref": "usb:RELAY1", "error": CONNECT_FIRST},
    ]
    assert [opened["config"]["identity"]["binding"] for opened in tlp_local.opened] == ["AAA"]
    assert "spawn" not in tlp_streams.names() and "open_relayed" not in tlp_streams.names()
    assert "host" not in tlp_hosts.names()


@pytest.mark.parametrize("case", ["root", "production"])
async def test_a_root_login_and_a_production_api_are_refused_with_no_socket(
    case: str, tbc_app: FastAPI, client: AsyncClient, hc_room: World,
    hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, tlp_streams: TlpStreams,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    def no_socket(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("no link connection is made")

    monkeypatch.setattr(link_connection, "RobotLinkConnection", no_socket)
    rover = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts,
                            user="root" if case == "root" else "rover_ops")  # fmt: skip
    await tlp_card(hc_room, rover.brain)
    if case == "production":
        tbc_app.state.settings = tbc_app.state.settings.model_copy(update={"app_env": "production"})

    response = await _tbc_start(client, hc_room, hc_room.owner, rover.robot)

    expected = (
        (409, "conflict", lp.NOT_AS_ROOT)
        if case == "root"
        else (503, "source_unavailable", lp.LOCAL_ONLY)
    )
    assert _tbc_error(response) == expected
    assert "spawn" not in tlp_streams.names() and "host" not in tlp_hosts.names()
    assert tbc_app.state.bench_sessions.list(hc_room.project.id) == []


async def test_streamer_missing_is_the_answer_alone_and_a_row_beside_a_laptop_board(
    tbc_app: FastAPI, client: AsyncClient, hc_room: World, hc_keys: dict[str, HcKey],
    tlp_hosts: TlpHosts, tlp_local: TlpLocal, tlp_streams: TlpStreams,
) -> None:  # fmt: skip
    alone = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts)
    beside = await tlp_robot(hc_room, hc_keys["b"], tlp_hosts, LAPTOP)

    refused = await _tbc_start(client, hc_room, hc_room.owner, alone.robot)
    opened = await _tbc_start(client, hc_room, hc_room.owner, beside.robot)

    assert _tbc_error(refused) == (409, "streamer_missing", lp.STREAMER_MISSING)
    assert opened.status_code == 201, opened.text
    assert opened.json()["data"]["device"]["unreachable"] == [
        {"device_ref": beside.ref, "error": lp.STREAMER_MISSING}
    ]
    assert "spawn" not in tlp_streams.names()


async def test_the_seventh_start_in_a_minute_is_429_with_its_event_committed(
    tbc_app: FastAPI, client: AsyncClient, hc_room: World, hc_keys: dict[str, HcKey],
    tlp_hosts: TlpHosts, tlp_streams: TlpStreams,
) -> None:  # fmt: skip
    rover = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts)
    await tlp_card(hc_room, rover.brain)
    tlp_streams.spawn_error = StreamerStartError("timeout")  # each start fails after its spawn

    answers = [
        (await _tbc_start(client, hc_room, hc_room.owner, rover.robot))
        for _ in range(LINK_STARTS_PER_MINUTE + 1)
    ]

    assert [a.status_code for a in answers] == [503] * LINK_STARTS_PER_MINUTE + [429]
    limited = answers[-1]
    assert _tbc_error(limited) == (429, "rate_limited", lp.LINK_TOO_OFTEN)
    retry = int(limited.headers["Retry-After"])
    assert 1 <= retry <= 60
    assert tlp_streams.names().count("spawn") == LINK_STARTS_PER_MINUTE
    async with tbc_app.state.sessionmaker() as session:
        events = await session.scalars(
            select(DataEvent).where(DataEvent.event_type == "rate_limit.exceeded")
        )
        payloads = [event.payload for event in events]
    assert payloads == [{"budget": "robot_link_start", "retry_after_seconds": retry}]


async def test_a_laptop_board_and_a_robot_computer_open_as_one_session_and_stop_ends_the_link(
    tbc_app: FastAPI, client: AsyncClient, hc_room: World, hc_keys: dict[str, HcKey],
    tlp_hosts: TlpHosts, tlp_local: TlpLocal, tlp_streams: TlpStreams,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    rover = await tlp_robot(hc_room, hc_keys["a"], tlp_hosts, LAPTOP)
    await tlp_card(hc_room, rover.brain)

    async with tlp_peer(monkeypatch) as peer:
        response = await _tbc_start(client, hc_room, hc_room.owner, rover.robot)
        assert response.status_code == 201, response.text
        record = response.json()["data"]
        url = f"/api/v1/projects/{hc_room.project.id}/bench/sessions/{record['id']}"
        try:
            assert "unreachable" not in record["device"]
            assert record["device"]["device_ref"] == rover.ref
            assert record["label"] == f"Robot Rover ({rover.ref}, usb:AAA)"
            assert tlp_streams.names().count("spawn") == 1 and len(tlp_local.opened) == 1
            assert len(tbc_app.state.bench_sessions.list(hc_room.project.id)) == 1
        finally:
            stopped = await client.post(f"{url}/stop", headers=_tbc_headers(hc_room.owner))
        assert stopped.status_code == 200, stopped.text
        assert (await peer.wait_line("bye", WAIT_S)).op == "bye"
        assert tlp_local.conns[0].closed
