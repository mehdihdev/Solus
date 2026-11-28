"""SOLUSDEV-330 P5-15 (P5 spec 1.2, decision 17): who may open the media socket.

The socket authenticates by its first frame at connect (a token in the URL is never read), then
asks what the bench stream asks (the user, the project, the session, whether it is hidden from
the caller) and more: a member's role, the session's owner, a live `local_media` session, a local
API. Every check runs again every `MEDIA_REAUTHORIZE_SECONDS`. One user's sockets and the
process's are bounded.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from conftest import ALICE, BOB, bearer, create_project, create_team, make_token, me
from fixtures.camera_part import camera_part
from httpx import ASGITransport, AsyncClient
from solus_api.graph.read_scope import IN_GRAPH, ONBOARDED_BY
from solus_api.livebench import sessions as sessions_module
from solus_api.livebench.sessions import SessionManager
from solus_api.models import GraphEntity, Membership, ProjectMembership, Role
from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.testclient import WebSocketTestSession
from starlette.websockets import WebSocketDisconnect
from test_bench_router import TapConn
from test_media_socket import TmsRig, _tms_open, tms_closed, tms_next, tms_quiet
from test_media_socket import tms as tms

#: Minted at import, so they must outlive the whole test session (a full run can pass the hour).
_TMSA_ALICE = bearer(**ALICE, expires_in=86_400)
_TMSA_BOB = bearer(**BOB, expires_in=86_400)
_TMSA_CAROL = {"sub": "00000000-0000-0000-0000-0000000000c4", "email": "carol@example.com"}
#: the socket reads its bounds from this module at each use, so a test patches them there
_TMSA_BOUNDS = "solus_api.livebench.session_stream_types"


def _tmsa_refused(tms: TmsRig, session_id: uuid.UUID, headers: dict[str, str], **kw: Any) -> int:
    """Authenticate with `headers` on the session's socket: the close code it ends with."""
    with tms.socket(session_id) as ws:
        tms.auth(ws, headers, **kw)
        return tms_closed(ws)


# ------------------------------------------------------------------------------- the first frame


def test_no_first_frame_within_the_timeout_closes(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(f"{_TMSA_BOUNDS}.MEDIA_AUTH_TIMEOUT_SECONDS", 0.05)
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        assert tms_closed(ws) == 4401

    assert tms.app.state.bench_media_count == 0


def test_an_auth_frame_over_its_bound_closes_4413(tms: TmsRig) -> None:
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        ws.send_text("x" * 9217)
        assert tms_closed(ws) == 4413


def test_a_binary_first_frame_closes_4400(tms: TmsRig) -> None:
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        ws.send_bytes(b"\x01\x00")
        assert tms_closed(ws) == 4400


def test_a_token_in_the_url_is_never_read(tms: TmsRig) -> None:
    session_id = tms.start()
    token = _TMSA_ALICE["Authorization"].removeprefix("Bearer ")

    with tms.socket(session_id, f"?token={token}") as ws:
        ws.send_json(
            {"type": "authenticate", "token": "not-a-token", "project_id": str(tms.project_id)}
        )
        assert tms_closed(ws) == 4401


def test_an_expired_token_closes_4401(tms: TmsRig) -> None:
    session_id = tms.start()
    expired = {
        "Authorization": f"Bearer {make_token(ALICE['sub'], ALICE['email'], expires_in=-30)}"
    }

    assert _tmsa_refused(tms, session_id, expired) == 4401


# ------------------------------------------------------------------------------- who


async def _tmsa_viewer(session: AsyncSession, user_id: str) -> None:
    await session.execute(
        update(Membership).where(Membership.user_id == uuid.UUID(user_id)).values(role=Role.VIEWER)
    )


def test_a_viewer_role_closes_4403_even_on_their_own_session(tms: TmsRig) -> None:
    session_id = tms.start(headers=_TMSA_BOB)  # Bob's own session, while a member
    tms.db(lambda session: _tmsa_viewer(session, tms.team.bob["id"]))

    assert _tmsa_refused(tms, session_id, _TMSA_BOB) == 4403


def test_a_teammate_who_is_not_the_owner_closes_4403(tms: TmsRig) -> None:
    session_id = tms.start()

    assert _tmsa_refused(tms, session_id, _TMSA_BOB) == 4403
    assert tms.events() == []  # no stream, no refusal event before authentication passed


async def _tmsa_other_team(tms: TmsRig) -> uuid.UUID:
    carol = bearer(**_TMSA_CAROL)
    async with AsyncClient(transport=ASGITransport(app=tms.app), base_url="http://test") as client:
        await me(client, carol)
        team = await create_team(client, carol, "Team C")
        project = await create_project(client, carol, team["id"])
    return uuid.UUID(project["id"])


def test_another_teams_token_and_an_unknown_session_both_close_4404(tms: TmsRig) -> None:
    session_id = tms.start()
    theirs = tms.call(lambda: _tmsa_other_team(tms))
    carol = bearer(**_TMSA_CAROL)

    assert _tmsa_refused(tms, session_id, carol, project=theirs) == 4404
    assert _tmsa_refused(tms, session_id, carol) == 4404  # on team A's project
    assert _tmsa_refused(tms, uuid.uuid4(), _TMSA_ALICE) == 4404


def test_a_session_whose_camera_is_hidden_from_the_caller_closes_4404(tms: TmsRig) -> None:
    alice = uuid.UUID(tms.team.alice["id"])
    hidden, _ = tms.db(
        lambda session: camera_part(
            session, tms.project_id, alice, in_graph=False, binding="BENCH-FIXTURE-HIDDEN"
        )
    )
    session_id = tms.start(hidden)

    assert _tmsa_refused(tms, session_id, _TMSA_BOB) == 4404  # hidden comes before the owner


async def _tmsa_out_of_graph(session: AsyncSession, part_id: uuid.UUID, onboarder: str) -> None:
    part = await session.get(GraphEntity, part_id)
    assert part is not None
    part.attrs = {**part.attrs, IN_GRAPH: False, ONBOARDED_BY: onboarder}


def test_the_camera_moved_out_of_the_graph_closes_4404_at_the_next_reauthorisation(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(f"{_TMSA_BOUNDS}.MEDIA_REAUTHORIZE_SECONDS", 0.2)
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        tms.opened(ws)
        assert tms_quiet(ws, 0.5)  # re-authorised and still open
        tms.db(lambda session: _tmsa_out_of_graph(session, tms.camera, tms.team.bob["id"]))
        assert tms_closed(ws, 2.0) == 4404


def _tmsa_opened_as(tms: TmsRig, ws: WebSocketTestSession, headers: dict[str, str]) -> None:
    tms.auth(ws, headers)
    ws.send_json(_tms_open(tms.camera))
    answer = tms_next(ws)
    assert isinstance(answer, dict) and answer["type"] == "opened", answer


def test_a_token_that_expires_mid_socket_closes_4401(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(f"{_TMSA_BOUNDS}.MEDIA_REAUTHORIZE_SECONDS", 60.0)  # only the expiry
    session_id = tms.start()
    short = {"Authorization": f"Bearer {make_token(ALICE['sub'], ALICE['email'], expires_in=2)}"}

    with tms.socket(session_id) as ws:
        _tmsa_opened_as(tms, ws, short)
        assert tms_closed(ws, 4.0) == 4401


def test_the_owner_demoted_to_viewer_mid_socket_closes_4403_at_the_next_reauthorisation(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(f"{_TMSA_BOUNDS}.MEDIA_REAUTHORIZE_SECONDS", 0.2)
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        tms.opened(ws)
        assert tms_quiet(ws, 0.5)  # re-authorised and still open
        tms.db(lambda session: _tmsa_viewer(session, tms.team.alice["id"]))
        assert tms_closed(ws, 2.0) == 4403


async def _tmsa_leave(session: AsyncSession, user_id: str) -> None:
    """Out of the team and of every direct project share (a share alone is the role, 4403)."""
    for model in (Membership, ProjectMembership):
        await session.execute(delete(model).where(model.user_id == uuid.UUID(user_id)))


def test_the_owner_out_of_the_team_mid_socket_closes_4404_at_the_next_reauthorisation(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(f"{_TMSA_BOUNDS}.MEDIA_REAUTHORIZE_SECONDS", 0.2)
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        tms.opened(ws)
        assert tms_quiet(ws, 0.5)
        tms.db(lambda session: _tmsa_leave(session, tms.team.alice["id"]))
        assert tms_closed(ws, 2.0) == 4404  # the doc's table: another team's project


def test_a_reauthorisation_during_the_sessions_stop_closes_1000_and_refuses_nothing(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(f"{_TMSA_BOUNDS}.MEDIA_REAUTHORIZE_SECONDS", 0.2)
    manager: SessionManager = tms.app.state.bench_sessions
    held, real = asyncio.Event(), sessions_module._stop_evaluator

    async def slow_stop(session: Any) -> None:
        await held.wait()
        await real(session)

    async def release() -> None:
        held.set()

    monkeypatch.setattr(sessions_module, "_stop_evaluator", slow_stop)
    session_id = tms.start()

    with tms.socket(session_id) as ws:
        stream_id = tms.opened(ws)["stream_id"]
        stopping = tms.portal.start_task_soon(manager.stop, tms.project_id, session_id)
        try:
            assert tms_closed(ws, 2.0) == 1000  # ended, still within its stop
        finally:
            tms.call(release)
            stopping.result(timeout=10.0)

    row = tms.row(session_id, stream_id)
    assert (row["status"], row["end_reason"]) == ("ended", "session_ended")
    assert tms.events("bench.stream_refused") == []


def test_a_production_api_closes_4404(tms: TmsRig, monkeypatch: pytest.MonkeyPatch) -> None:
    session_id = tms.start()
    monkeypatch.setattr(tms.app.state.settings, "app_env", "production")

    assert _tmsa_refused(tms, session_id, _TMSA_ALICE) == 4404


def test_no_media_registry_closes_4404(tms: TmsRig, monkeypatch: pytest.MonkeyPatch) -> None:
    session_id = tms.start()
    monkeypatch.setattr(tms.app.state, "bench_media", None)

    assert _tmsa_refused(tms, session_id, _TMSA_ALICE) == 4404


async def _tmsa_hardware_session(tms: TmsRig) -> uuid.UUID:
    async def open_tap() -> TapConn:
        return TapConn()

    manager: SessionManager = tms.app.state.bench_sessions
    record = await manager.start(
        tms.project_id,
        mode="real",
        provider="robot",
        label="arm",
        open_conn=open_tap,
        owner_user_id=uuid.UUID(tms.team.alice["id"]),
    )
    return record.id


def test_a_session_of_another_provider_closes_4409(tms: TmsRig) -> None:
    session_id = tms.call(lambda: _tmsa_hardware_session(tms))

    assert _tmsa_refused(tms, session_id, _TMSA_ALICE) == 4409


def test_an_ended_session_closes_4409(tms: TmsRig) -> None:
    session_id = tms.start()
    tms.stop(session_id)

    assert _tmsa_refused(tms, session_id, _TMSA_ALICE) == 4409


# ------------------------------------------------------------------------------- counts


def test_a_users_and_the_processs_sockets_are_bounded(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(f"{_TMSA_BOUNDS}.MEDIA_SOCKETS_PER_USER", 2)
    monkeypatch.setattr(f"{_TMSA_BOUNDS}.MEDIA_SOCKETS_TOTAL", 3)
    mine, his = tms.start(), tms.start(headers=_TMSA_BOB)
    alice, bob = uuid.UUID(tms.team.alice["id"]), uuid.UUID(tms.team.bob["id"])

    def users(user_id: uuid.UUID) -> int | None:
        counts: dict[uuid.UUID, int] = getattr(tms.app.state, "bench_media_users", {})
        return counts.get(user_id)

    with tms.socket(mine) as first, tms.socket(mine) as second:
        tms.auth(first)
        tms.auth(second)
        tms.until(lambda: users(alice) == 2, "two of hers")
        assert _tmsa_refused(tms, mine, _TMSA_ALICE) == 4429  # her 3rd
        with tms.socket(his) as theirs:
            tms.auth(theirs, _TMSA_BOB)
            tms.until(lambda: users(bob) == 1, "his first")
            with pytest.raises(WebSocketDisconnect) as caught:
                with tms.socket(his):
                    pass  # the process's 4th: refused before accept
            assert caught.value.code == 4429
            theirs.close()
        first.close()
        second.close()
        tms.until(lambda: not tms.app.state.bench_media_count, "every counter down")

    assert tms.app.state.bench_media_users == {}
    assert [payload["code"] for _, payload in tms.events("bench.stream_refused")] == [4429]


def test_a_connect_past_the_hosts_rate_closes_4429(
    tms: TmsRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    session_id = tms.start()

    class _Never:
        def allow(self, key: str) -> bool:
            return False

    monkeypatch.setattr(tms.app.state, "bench_media_ip_limiter", _Never(), raising=False)
    with pytest.raises(WebSocketDisconnect) as caught:
        with tms.socket(session_id):
            pass
    assert caught.value.code == 4429
    assert tms.app.state.bench_media_count == 0
