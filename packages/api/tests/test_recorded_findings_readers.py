"""SOLUSDEV-330 P6-26 (1.14a, the readers' table): every reader of open findings, route by route,
leaves a recording's findings out, as the importer (Alice) and as a teammate (Bob) alike, while
the live finding of the same rule on the same part stays. Reads by id still answer it (decision
17's residual, pinned as it is); Resolve refuses it; frames still go out, ids only; the automatic
closer never reaches it."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple

from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.checkers.matrix_runner import _standing_rows, run_matrix
from solus_api.core.db import build_sessionmaker
from solus_api.graph import kinds
from solus_api.graph.edges import write_edge
from solus_api.graph.findings import raise_finding
from solus_api.graph.recorded_findings import RECORDED_RESOLVE_REFUSED
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.capture import findings_during
from solus_api.livebench.runs.models import RunManifest, RunSummary
from solus_api.models import Domain, GraphEntity, utcnow
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from test_findings import _finding_spec
from test_in_graph import _Team, _team
from test_live_publisher import RecordingHub, commit_then_drain
from test_recorded_findings import _TRCF_RULE, _trcf_recorded
from test_run_subject import _hide
from test_runs_findings import _arm, _summary

_TRFR_LIVE = "Live chatter on the elbow servo"
_TRFR_REC = "Recorded wobble on the elbow servo"
_TRFR_START = datetime(2026, 11, 19, 10, 0, tzinfo=UTC)


class _TrfrWorld(NamedTuple):
    team: _Team
    alice: dict[str, str]
    bob: dict[str, str]
    robot: GraphEntity
    part: GraphEntity
    live: GraphEntity
    recorded: GraphEntity


async def _trfr_entity(db: AsyncSession, team: _Team, kind: str, name: str) -> GraphEntity:
    row = GraphEntity(
        project_id=team.project_id,
        kind=kind,
        domain=Domain.ELECTRICAL,
        origin="manual",
        name=name,
        attrs={},
    )
    db.add(row)
    await db.flush()
    return row


async def _trfr_live(db: AsyncSession, team: _Team, robot: GraphEntity, part: GraphEntity) -> Any:
    session = uuid.uuid4()
    spec = _finding_spec(
        [part.id],
        rule_id=_TRCF_RULE,
        source="observer",
        headline=_TRFR_LIVE,
        evidence={"session_id": str(session), "robot_id": str(robot.id)},
        bucket=str(session),
    )
    return await raise_finding(db, team.project_id, spec), session


async def _trfr_world(
    client: AsyncClient, alice: dict[str, str], bob: dict[str, str], db: AsyncSession
) -> _TrfrWorld:
    team = await _team(client, alice, bob)
    robot = await _trfr_entity(db, team, kinds.PHYSICAL_ROBOT, "Arm")
    part = await _trfr_entity(db, team, kinds.PART, "elbow servo")
    await write_edge(
        db,
        project_id=team.project_id,
        src_id=robot.id,
        dst_id=part.id,
        relation_type="contains",
        origin="manual",
        confidence=1.0,
        evidence=[],
        created_by=team.alice_id,
    )
    live, _session = await _trfr_live(db, team, robot, part)
    recorded = await _trcf_recorded(db, team.project_id, part, uuid.uuid4(), headline=_TRFR_REC)
    await db.commit()
    return _TrfrWorld(team, alice, bob, robot, part, live, recorded)


async def _trfr_text(client: AsyncClient, url: str, headers: dict[str, str]) -> str:
    resp = await client.get(url, headers=headers)
    assert resp.status_code == 200, (url, resp.text)
    return resp.text


async def _trfr_holds_live_only(client: AsyncClient, w: _TrfrWorld, url: str) -> None:
    for headers in (w.alice, w.bob):
        body = await _trfr_text(client, url, headers)
        assert str(w.recorded.id) not in body and _TRFR_REC not in body, url
        assert str(w.live.id) in body, url


async def _trfr_badges(client: AsyncClient, w: _TrfrWorld) -> dict[str, int]:
    """`useFindings.groupFindingsBySubject`'s rule: one per finding per subject."""
    resp = await client.get(w.team.url("findings?status=open"), headers=w.alice)
    counts: dict[str, int] = {}
    for finding in resp.json()["data"]:
        for subject in finding["subjects"]:
            counts[subject] = counts.get(subject, 0) + 1
    return counts


async def _trfr_entity_count(client: AsyncClient, w: _TrfrWorld, headers: dict[str, str]) -> int:
    resp = await client.get(f"/api/v1/teams/{w.team.team}/projects", headers=headers)
    (project,) = [p for p in resp.json()["data"] if p["id"] == w.team.project]
    count: int = project["stats"]["entities"]
    return count


async def test_the_findings_list_never_answers_it(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    w = await _trfr_world(client, alice_headers, bob_headers, db)
    for query in ("", f"?robot={w.robot.id}", f"?subject={w.part.id}", "?severity=warning"):
        await _trfr_holds_live_only(client, w, w.team.url(f"findings{query}"))


async def test_a_parts_card_badge_does_not_move(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    w = await _trfr_world(client, alice_headers, bob_headers, db)
    before = await _trfr_badges(client, w)
    await _trcf_recorded(db, w.team.project_id, w.part, uuid.uuid4(), headline="another take")
    await db.commit()
    assert await _trfr_badges(client, w) == before == {str(w.part.id): 1}


async def test_the_graph_reads_hold_neither_it_nor_its_edges(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    w = await _trfr_world(client, alice_headers, bob_headers, db)
    for path in (
        "entities?type=finding",
        "entities",
        f"entities/{w.part.id}/relations",
        "relations",
        f"graph?root={w.part.id}&depth=2",
    ):
        await _trfr_holds_live_only(client, w, w.team.url(path))


async def test_search_and_the_typeahead_find_the_live_one_only(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    w = await _trfr_world(client, alice_headers, bob_headers, db)
    for path in ("search?q=", "entities?q="):
        for headers in (w.alice, w.bob):
            hidden = await _trfr_text(client, w.team.url(path + _TRFR_REC), headers)
            assert str(w.recorded.id) not in hidden, path
            found = await _trfr_text(client, w.team.url(path + _TRFR_LIVE), headers)
            assert str(w.live.id) in found, path


async def test_by_id_the_entity_is_404_and_the_finding_answers_it(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    w = await _trfr_world(client, alice_headers, bob_headers, db)
    for headers in (w.alice, w.bob):
        entity = await client.get(w.team.url(f"entities/{w.recorded.id}"), headers=headers)
        assert entity.status_code == 404
        finding = await client.get(w.team.url(f"findings/{w.recorded.id}"), headers=headers)
        assert finding.status_code == 200 and finding.json()["data"]["id"] == str(w.recorded.id)


async def test_resolve_is_409_and_files_nothing_anyone_reads(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    w = await _trfr_world(client, alice_headers, bob_headers, db)
    resp = await client.post(
        w.team.url(f"findings/{w.recorded.id}/resolve"), headers=w.alice, json={"note": "done"}
    )
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"]["code"] == "conflict"
    assert resp.json()["error"]["message"] == RECORDED_RESOLVE_REFUSED
    for url in (f"/api/v1/teams/{w.team.team}/activity", w.team.url("solus")):
        body = await _trfr_text(client, url, w.alice)
        assert str(w.recorded.id) not in body and _TRFR_REC not in body, url


async def test_the_project_lists_entity_count_does_not_count_it(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    w = await _trfr_world(client, alice_headers, bob_headers, db)
    before = [await _trfr_entity_count(client, w, key) for key in (w.alice, w.bob)]
    await _trcf_recorded(db, w.team.project_id, w.part, uuid.uuid4(), headline="third take")
    await db.commit()
    assert [await _trfr_entity_count(client, w, key) for key in (w.alice, w.bob)] == before
    await _trfr_live(db, w.team, w.robot, w.part)  # a live finding is counted, for both
    await db.commit()
    after = [await _trfr_entity_count(client, w, key) for key in (w.alice, w.bob)]
    assert after == [count + 1 for count in before]


async def test_a_live_runs_findings_during_answer_the_live_finding_only(db: AsyncSession) -> None:
    project, _user, robot, part = await _arm(db)
    started = utcnow() - timedelta(minutes=1)
    session = uuid.uuid4()
    live = await raise_finding(
        db,
        project,
        _finding_spec(
            [part.id],
            rule_id=_TRCF_RULE,
            source="observer",
            headline=_TRFR_LIVE,
            evidence={"session_id": str(session)},
            bucket=str(session),
        ),
    )
    await _trcf_recorded(db, project, part, uuid.uuid4())
    await db.commit()
    found = await findings_during(db, project, _summary(robot, session, started))
    assert [item.finding_id for item in found] == [live.id]


async def _trfr_hidden_run(
    db: AsyncSession, app: FastAPI, team: _Team, part: uuid.UUID
) -> uuid.UUID:
    """A recording of Alice's whose one mapped part is hidden from Bob."""
    subject = {"kind": "parts", "part_ids": [str(part)]}
    manifest = RunManifest.model_validate(
        {
            "subject": subject,
            "started_at": _TRFR_START,
            "parts": [{"entity_id": str(part), "name": "servo", "device_id": "servo"}],
            "devices": ["servo"],
        }
    )
    info = RunSummary.model_validate(
        {
            "id": uuid.uuid4(),
            "subject": subject,
            "name": "a recording",
            "origin": "live",
            "status": "completed",
            "started_at": _TRFR_START,
            "ended_at": _TRFR_START + timedelta(seconds=10),
        }
    )
    record = run_store.new_record(team.project_id, info, team.alice_id, real=True)
    db.add(record)
    await db.flush()
    await run_store.save(
        db, app.state.artifact_store, record, info, manifest, team.alice_id, final=True
    )
    await db.commit()
    return info.id


async def test_the_by_id_residual_is_decision_17s_as_it_is(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    """A recording Bob may not read: no list, count, entity read or search of his holds its
    finding, and his read of it BY ID answers it with its subjects (decision 17's accepted
    residual; a later decision flips the last assertion)."""
    w = await _trfr_world(client, alice_headers, bob_headers, db)
    hidden = await _trfr_entity(db, w.team, kinds.PART, "private servo")
    await _hide(db, w.team.alice_id, hidden.id)
    run = await _trfr_hidden_run(db, app, w.team, hidden.id)
    finding = await _trcf_recorded(db, w.team.project_id, hidden, run, headline=_TRFR_REC)
    await db.commit()
    assert (await client.get(w.team.url(f"bench/runs/{run}"), headers=w.alice)).status_code == 200
    assert (await client.get(w.team.url(f"bench/runs/{run}"), headers=w.bob)).status_code == 404

    for path in ("findings", "entities", "relations", f"search?q={_TRFR_REC}"):
        assert str(finding.id) not in await _trfr_text(client, w.team.url(path), w.bob), path
    by_id = await client.get(w.team.url(f"findings/{finding.id}"), headers=w.bob)
    assert by_id.status_code == 200  # decision 17's residual, unchanged
    assert by_id.json()["data"]["subjects"] == [str(hidden.id)]


async def test_a_recorded_raise_still_publishes_its_frame_ids_only(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    engine: AsyncEngine,
) -> None:
    w = await _trfr_world(client, alice_headers, bob_headers, db)
    before = await _trfr_text(client, w.team.url("findings?status=open"), w.alice)
    hub = RecordingHub()
    maker = build_sessionmaker(engine, hub=hub)  # type: ignore[arg-type]
    async with maker() as session:
        row = await _trcf_recorded(session, w.team.project_id, w.part, uuid.uuid4())
        await commit_then_drain(session)

    (frame,) = hub.find("project", "finding.raised")
    assert frame["finding_id"] == str(row.id) and frame["status"] == "open"
    assert set(frame) <= {"type", "project_id", "finding_id", "status", "at"}
    after = await _trfr_text(client, w.team.url("findings?status=open"), w.alice)
    assert str(row.id) not in after and after.count('"id"') == before.count('"id"')


async def test_the_automatic_closer_never_reaches_it(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    w = await _trfr_world(client, alice_headers, bob_headers, db)
    assert await _standing_rows(db, w.team.project_id, {_TRCF_RULE}) == {}
    before = [(row.attrs["status"], row.version) for row in (w.recorded, w.live)]
    await run_matrix(db, w.team.project_id)
    await db.commit()
    for row in (w.recorded, w.live):
        await db.refresh(row)
    assert [(row.attrs["status"], row.version) for row in (w.recorded, w.live)] == before
