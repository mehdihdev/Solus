"""SOLUSDEV-330 P7-10: who reaches the look routes (P7 spec 1.11; decisions 17, 38, 43, 45).

Every route needs a token (401), a verified email (403) and the member role (a viewer 403), and
another team's project is 404. Only the person whose app holds the camera sets how SOL looks (a
teammate's PUT is 403 `forbidden`). A camera kept out of the graph by its onboarder gives a
teammate no note and no still, the same 404 as an unknown look; a recorded look follows its run;
an unknown finding, another project's and a finding of another rule answer byte-equal 404s (no
existence oracle).
"""

from __future__ import annotations

import uuid

import pytest
from conftest import bearer
from fastapi import FastAPI
from httpx import Response
from solus_api.graph import kinds
from solus_api.graph.read_scope import IN_GRAPH, visibility_attrs
from solus_api.livebench.looks.look_routes import LOOKS_OWNER_ONLY
from solus_api.models import Domain, GraphEntity, Membership, Role
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from test_look_notes import _tln_kept, _tln_request, _tln_run, _TlnLook
from test_look_routes import _tlr_look, _TlrRig
from test_look_routes import tlr as tlr
from test_run_file_routes_access import _tra_own_team
from test_run_subject import _hide

#: Minted at import, so it must outlive the whole test session (a full run can pass the hour).
_TLRA_CAROL = bearer(
    sub="00000000-0000-0000-0000-0000000000c7", email="carol.looks@example.com", expires_in=86_400
)


async def _tlra_three(
    rig: _TlrRig, session: uuid.UUID, look: _TlnLook, headers: dict[str, str]
) -> list[Response]:
    """The PUT, the note read and a still read, as `headers`."""
    return [
        await rig.put(session, {"cadence_s": 10}, headers),
        await rig.note(look.finding, headers),
        await rig.still(look.finding, look.stills[0], headers),
    ]


async def _tlra_setup(rig: _TlrRig, db: AsyncSession) -> tuple[uuid.UUID, _TlnLook]:
    return await rig.started(rig.alice), await _tlr_look(db, rig)


async def test_no_token_is_401_for_all_three_routes(tlr: _TlrRig, db: AsyncSession) -> None:
    session, look = await _tlra_setup(tlr, db)

    answers = await _tlra_three(tlr, session, look, {})

    assert [r.status_code for r in answers] == [401, 401, 401]


async def test_an_unverified_email_is_403_for_all_three_routes(
    tlr: _TlrRig, db: AsyncSession, unverified_headers: dict[str, str]
) -> None:
    session, look = await _tlra_setup(tlr, db)

    answers = await _tlra_three(tlr, session, look, unverified_headers)

    assert [r.status_code for r in answers] == [403, 403, 403]


async def test_a_viewer_role_is_403_for_all_three_routes(tlr: _TlrRig, db: AsyncSession) -> None:
    session, look = await _tlra_setup(tlr, db)
    bob = uuid.UUID(tlr.team.bob["id"])
    await db.execute(update(Membership).where(Membership.user_id == bob).values(role=Role.VIEWER))
    await db.commit()

    answers = await _tlra_three(tlr, session, look, tlr.bob)

    assert [r.status_code for r in answers] == [403, 403, 403]
    assert all(r.json()["error"]["code"] == "forbidden" for r in answers)


async def test_another_team_is_404_for_all_three_routes_under_either_project(
    tlr: _TlrRig, db: AsyncSession
) -> None:
    session, look = await _tlra_setup(tlr, db)
    team_b = await _tra_own_team(tlr.client, _TLRA_CAROL, "Team B looks")

    on_a = await _tlra_three(tlr, session, look, _TLRA_CAROL)
    path = ("bench", "looks", str(look.finding))
    on_b = [
        await tlr.client.put(
            team_b.url("bench", "sessions", str(session), "looks"),
            headers=_TLRA_CAROL, json={"cadence_s": 10},
        ),
        await tlr.client.get(team_b.url(*path), headers=_TLRA_CAROL),
        await tlr.client.get(team_b.url(*path, "stills", str(look.stills[0])), headers=_TLRA_CAROL),
    ]  # fmt: skip

    assert [r.status_code for r in on_a + on_b] == [404] * 6
    note, still = on_b[1:]
    assert note.json() == still.json()
    mine = await _tlra_three(tlr, session, look, tlr.alice)
    assert [r.status_code for r in mine] == [200, 200, 200]


async def test_a_teammate_may_not_change_how_sol_looks_at_the_owners_camera(
    tlr: _TlrRig,
) -> None:
    session = await tlr.started(tlr.alice)

    response = await tlr.put(session, {"cadence_s": 10}, tlr.bob)

    assert response.status_code == 403, response.text
    error = response.json()["error"]
    assert (error["code"], error["message"]) == ("forbidden", LOOKS_OWNER_ONLY)
    status = tlr.scheduler.status(tlr.project, session)
    assert status is not None and status.cadence_s == 5


async def test_a_camera_kept_out_of_the_graph_is_the_onboarders_alone(
    tlr: _TlrRig, db: AsyncSession
) -> None:
    """Alice keeps her camera (and its robot) out of the graph: Bob's PUT, note and still are
    the 404 of an unknown look; hers are 200. Back in the graph, Bob reads the note."""
    session, look = await _tlra_setup(tlr, db)
    await _hide(db, tlr.team.alice_id, tlr.robot, tlr.camera)

    his = await _tlra_three(tlr, session, look, tlr.bob)
    hers = await _tlra_three(tlr, session, look, tlr.alice)
    unknown = await tlr.note(uuid.uuid4(), tlr.bob)
    await _tlra_show(db, tlr.robot, tlr.camera)
    shown = await tlr.note(look.finding, tlr.bob)

    assert [r.status_code for r in his] == [404, 404, 404]
    assert his[1].json() == his[2].json() == unknown.json()
    assert [r.status_code for r in hers] == [200, 200, 200]
    assert shown.status_code == 200 and shown.json() == hers[1].json()


async def test_a_look_that_offered_a_part_kept_out_of_the_graph_is_the_onboarders_alone(
    tlr: _TlrRig, db: AsyncSession
) -> None:
    """The camera stays in the graph; the motor the look offered (and was concerned with) is
    Alice's alone: Bob's note and still are the 404 of an unknown look, byte for byte."""
    await _hide(db, tlr.team.alice_id, tlr.bench.motor)
    look = await _tlr_look(db, tlr)

    his = [
        await tlr.note(look.finding, tlr.bob),
        await tlr.still(look.finding, look.stills[0], tlr.bob),
    ]
    hers = [
        await tlr.note(look.finding, tlr.alice),
        await tlr.still(look.finding, look.stills[0], tlr.alice),
    ]
    unknown = await tlr.note(uuid.uuid4(), tlr.bob)

    assert [r.status_code for r in his] == [404, 404]
    assert his[0].content == his[1].content == unknown.content
    assert [r.status_code for r in hers] == [200, 200]


async def test_a_look_asked_with_a_question_is_the_askers_alone(
    tlr: _TlrRig, db: AsyncSession
) -> None:
    """Every offered part is visible to Bob, but Alice's look carried a question (it can name
    what only she sees): Bob's note and still are the 404 of an unknown look, byte for byte."""
    request = _tln_request(tlr.bench, uuid.uuid4(), question="is the hidden harness rubbing?")
    look = await _tln_kept(db, tlr.bench, request)

    his = [
        await tlr.note(look.finding, tlr.bob),
        await tlr.still(look.finding, look.stills[0], tlr.bob),
    ]
    hers = [
        await tlr.note(look.finding, tlr.alice),
        await tlr.still(look.finding, look.stills[0], tlr.alice),
    ]
    unknown = await tlr.note(uuid.uuid4(), tlr.bob)

    assert [r.status_code for r in his] == [404, 404]
    assert his[0].content == his[1].content == unknown.content
    assert [r.status_code for r in hers] == [200, 200]


async def _tlra_show(db: AsyncSession, *ids: uuid.UUID) -> None:
    for entity_id in ids:
        row = await db.get(GraphEntity, entity_id, populate_existing=True)
        assert row is not None
        kept = {key: value for key, value in row.attrs.items() if key != IN_GRAPH}
        row.attrs = {**kept, **visibility_attrs(in_graph=True, onboarded_by=None)}
    await db.commit()


async def test_a_recorded_look_follows_its_run(
    tlr: _TlrRig, db: AsyncSession, app: FastAPI
) -> None:
    """The camera stays in the graph; the run's robot goes out of it: Bob reads neither the
    recorded look's note nor its still, Alice reads both."""
    run = await _tln_run(db, app, tlr.bench)
    look = await _tln_kept(db, tlr.bench, _tln_request(tlr.bench, run, recorded=True))
    seen = await tlr.note(look.finding, tlr.bob)
    await _hide(db, tlr.team.alice_id, tlr.robot)

    his = [
        await tlr.note(look.finding, tlr.bob),
        await tlr.still(look.finding, look.stills[0], tlr.bob),
    ]
    hers = [
        await tlr.note(look.finding, tlr.alice),
        await tlr.still(look.finding, look.stills[0], tlr.alice),
    ]

    assert seen.status_code == 200, seen.text
    assert [r.status_code for r in his] == [404, 404]
    assert [r.status_code for r in hers] == [200, 200]


async def _tlra_other_rule(db: AsyncSession, tlr: _TlrRig) -> uuid.UUID:
    look = await _tlr_look(db, tlr)
    row = await db.get(GraphEntity, look.finding, populate_existing=True)
    assert row is not None
    row.attrs = {**row.attrs, "rule_id": "stream_gap"}
    await db.commit()
    return look.finding


async def _tlra_foreign(db: AsyncSession, tlr: _TlrRig) -> uuid.UUID:
    """A `sol_look` finding of Carol's own project."""
    team_b = await _tra_own_team(tlr.client, _TLRA_CAROL, "Team B foreign")
    row = GraphEntity(
        project_id=team_b.project_id, kind=kinds.FINDING, domain=Domain.ELECTRICAL,
        origin="system", name="finding",
        attrs={"rule_id": "sol_look", "evidence": {"camera_id": str(tlr.camera)}},
    )  # fmt: skip
    db.add(row)
    await db.commit()
    return row.id


@pytest.mark.parametrize("which", ["unknown", "foreign", "other_rule"])
async def test_an_unknown_a_foreign_and_another_rules_finding_answer_the_same_404(
    tlr: _TlrRig, db: AsyncSession, which: str
) -> None:
    look = await _tlr_look(db, tlr)
    makers = {"foreign": _tlra_foreign, "other_rule": _tlra_other_rule}
    finding = uuid.uuid4() if which == "unknown" else await makers[which](db, tlr)
    unknown = await tlr.note(uuid.uuid4(), tlr.alice)

    note = await tlr.note(finding, tlr.alice)
    still = await tlr.still(finding, look.stills[0], tlr.alice)

    assert (note.status_code, still.status_code) == (404, 404)
    assert note.json() == still.json() == unknown.json()
    assert note.json()["error"] == {"code": "not_found", "message": "Look not found", "details": []}
