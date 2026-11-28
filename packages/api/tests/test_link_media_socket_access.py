"""SOLUSDEV-330 P10-15 (P10 spec 1.13 R5, decision 17): who may open the downstream stream socket.

It is authorized like the bench stream: the token, the project (another team's reads as unknown),
the session (hidden from the caller: unknown), a member's role (a viewer: 4403), and the stream's
own part, which must be visible to the caller (a part not in the graph is its onboarder's alone).
Every refusal closes with the bench stream's code and sends NOT ONE frame: the socket subscribes to
the stream only once every check passed. The checks run again every `MEDIA_REAUTHORIZE_SECONDS`;
a part that leaves the caller's view mid-stream closes the socket and unsubscribes it.
"""

from __future__ import annotations

import pytest
from conftest import ALICE, bearer, make_token
from fixtures.camera_part import camera_part
from starlette.testclient import WebSocketTestSession
from test_link_media_socket import (
    _TLMS_BOB,
    TlmsRobot,
    tlms_closed,
    tlms_next,
    tlms_row,
    tlms_start,
    tlms_unit,
)
from test_link_media_socket import tlms as tlms
from test_media_socket import TmsRig
from test_media_socket import tms as tms
from test_media_socket_access import (
    _TMSA_CAROL,
    _tmsa_other_team,
    _tmsa_out_of_graph,
    _tmsa_viewer,
)

_TLMSA_BOUNDS = "solus_api.livebench.session_stream_types"


def _tlmsa_refused(
    robot: TlmsRobot, ws: WebSocketTestSession, headers: dict[str, str], **kw: object
) -> int | bytes | str:
    """Authenticate with `headers` while the link keeps publishing: the socket's FIRST message.
    A refusal is a close code with no frame before it."""
    robot.tms.auth(ws, headers, **kw)  # type: ignore[arg-type]
    for _ in range(3):
        robot.publish(tlms_unit(robot.row()))
    first = tlms_next(ws)
    assert robot.takers() == 0  # never subscribed
    return first


def _tlmsa_hidden_robot(tms: TmsRig) -> TlmsRobot:
    """Alice's session on her visible camera whose link streams a camera she onboarded and kept
    out of the graph: Bob may see the session, not that stream's part."""
    alice = tms.team.alice_id
    hidden, key = tms.db(
        lambda session: camera_part(
            session, tms.project_id, alice, in_graph=False, binding="LINK-FIXTURE-HIDDEN"
        )
    )
    return tlms_start(tms, tlms_row(hidden, key))


def test_an_unauthenticated_client_closes_4401_with_no_frame(tlms: TlmsRobot) -> None:
    with tlms.socket() as ws:
        assert _tlmsa_refused(tlms, ws, {"Authorization": "Bearer not-a-token"}) == 4401


def test_another_teams_member_closes_4404_with_no_frame(tlms: TlmsRobot) -> None:
    theirs = tlms.tms.call(lambda: _tmsa_other_team(tlms.tms))
    carol = bearer(**_TMSA_CAROL)

    with tlms.socket() as ws:
        assert _tlmsa_refused(tlms, ws, carol, project=theirs) == 4404
    with tlms.socket() as ws:
        assert _tlmsa_refused(tlms, ws, carol) == 4404  # on team A's project


def test_a_viewer_closes_4403_with_no_frame(tlms: TlmsRobot) -> None:
    tlms.tms.db(lambda session: _tmsa_viewer(session, tlms.tms.team.bob["id"]))

    with tlms.socket() as ws:
        assert _tlmsa_refused(tlms, ws, _TLMS_BOB) == 4403


def test_a_teammate_from_whom_the_streams_part_is_hidden_closes_4404_with_no_frame(
    tms: TmsRig,
) -> None:
    robot = _tlmsa_hidden_robot(tms)
    read = tms.client.get(tms.url("sessions", str(robot.session_id)), headers=_TLMS_BOB)
    assert read.status_code == 200, read.text  # the session itself is his to see: the part is not

    with robot.socket() as ws:
        assert _tlmsa_refused(robot, ws, _TLMS_BOB) == 4404


def test_the_parts_onboarder_reads_the_hidden_parts_stream(tms: TmsRig) -> None:
    robot = _tlmsa_hidden_robot(tms)
    unit = tlms_unit(robot.row())

    with robot.socket() as ws:
        robot.watch(ws)  # Alice, who onboarded it
        robot.publish(unit)
        assert isinstance(tlms_next(ws), bytes)


def test_a_teammate_who_may_see_the_part_reads_the_stream(tlms: TlmsRobot) -> None:
    with tlms.socket() as ws:
        tlms.watch(ws, _TLMS_BOB)
        tlms.publish(tlms_unit(tlms.row()))
        assert isinstance(tlms_next(ws), bytes)


def test_a_session_hidden_from_the_caller_closes_4404_with_no_frame(tms: TmsRig) -> None:
    alice = tms.team.alice_id
    hidden, key = tms.db(
        lambda session: camera_part(
            session, tms.project_id, alice, in_graph=False, binding="LINK-FIXTURE-ROOT"
        )
    )
    robot = tlms_start(tms, tlms_row(tms.camera, tms.key), root=hidden)

    with robot.socket() as ws:
        assert _tlmsa_refused(robot, ws, _TLMS_BOB) == 4404


def test_the_part_leaving_the_callers_view_mid_stream_closes_it_and_unsubscribes(
    tlms: TlmsRobot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(f"{_TLMSA_BOUNDS}.MEDIA_REAUTHORIZE_SECONDS", 0.2)
    monkeypatch.setattr(f"{_TLMSA_BOUNDS}.MEDIA_POLL_SECONDS", 0.05)
    tms = tlms.tms

    with tlms.socket() as ws:
        tlms.watch(ws, _TLMS_BOB)
        tms.db(lambda session: _tmsa_out_of_graph(session, tms.camera, tms.team.alice["id"]))
        assert tlms_closed(ws) == 4403  # the bench stream's code for a re-authorisation refused

    tms.until(lambda: tlms.takers() == 0, "the taker removed")


def test_a_token_that_expires_mid_stream_closes_4401(
    tlms: TlmsRobot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(f"{_TLMSA_BOUNDS}.MEDIA_POLL_SECONDS", 0.05)
    short = {"Authorization": f"Bearer {make_token(ALICE['sub'], ALICE['email'], expires_in=2)}"}

    with tlms.socket() as ws:
        tlms.watch(ws, short)
        assert tlms_closed(ws, 6.0) == 4401

    tlms.tms.until(lambda: tlms.takers() == 0, "the taker removed")
