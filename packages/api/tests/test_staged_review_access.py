"""SOLUSDEV-330 P8-30: who may start, read and apply a review (spec 1.20 and 1.22).

401 with no token; another team's caller 404 on every route; a stored review result is another
person's data to everyone but its author (404 to read and to apply); a viewer cannot start or
apply one; a teammate cannot start a review of another person's metered source (403, 0 calls,
`connector_budget.refused`, nothing recorded); a legacy per-source grant is reviewed by no one.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any, Final

import pytest
import respx
from conftest import add_member, bearer, create_project, create_team
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.graph.read_scope import visibility_attrs
from solus_api.models import GraphEntity, Job, JobKind, JobStatus, NodeSyncReview, utcnow
from solus_api.services.node_sync import staged_review
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from test_node_sync_routes import _tnsr_world, _TnsrWorld
from test_staged_review import (
    _tsr_events,
    _tsr_no_calls,
    _tsr_ready,
    _tsr_registry,
    _tsr_runner,
    _tsr_wire,
    _TsrCad,
    _TsrPlan,
)

_tsra_fixtures: Final = (_tsr_events, _tsr_no_calls, _tsr_runner)  # imported fixtures
_TSRA_CAROL: Final = {"sub": "00000000-0000-0000-0000-0000000ca401", "email": "carol@example.com"}
_TSRA_TTL: Final = timedelta(minutes=10)  # a seeded ready review's life left
_TSRA_VIEWER: Final = {"sub": "00000000-0000-0000-0000-0000000ca402", "email": "vic@example.com"}


def _tsra_routes(world: _TnsrWorld, review_id: uuid.UUID) -> list[tuple[str, str]]:
    """Every route of this card, as (method, path)."""
    node = world.nodes["dA:e1:p1"]
    return [
        ("POST", f"{world.base}/entities/{node}/sync/review"),
        ("GET", f"{world.base}/sync-reviews/{review_id}"),
        ("POST", f"{world.base}/sync-reviews/{review_id}/apply"),
    ]


async def _tsra_reviews(db: AsyncSession) -> int:
    return int(await db.scalar(select(func.count()).select_from(NodeSyncReview)) or 0)


async def _tsra_alices_review(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    runner: staged_review.ReviewRunner,
    world: _TnsrWorld,
    alice: dict[str, str],
) -> uuid.UUID:
    await _tsr_wire(app, db, _tsr_registry(cad=_TsrCad(_TsrPlan())))
    review = await _tsr_ready(client, runner, world, alice)
    assert review["state"] == "ready"
    return uuid.UUID(review["review_id"])


async def test_no_token_is_401_on_every_route(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    for method, path in _tsra_routes(world, uuid.uuid4()):
        response = await client.request(method, path)
        assert response.status_code == 401, (method, path, response.text)


async def test_another_team_is_404_on_every_route(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsr_runner: staged_review.ReviewRunner,
    _tsr_no_calls: respx.Router,
) -> None:
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    review_id = await _tsra_alices_review(client, app, db, _tsr_runner, world, alice_headers)
    carol = bearer(_TSRA_CAROL["sub"], _TSRA_CAROL["email"])
    team_b = await create_team(client, carol, name="Team B")
    project_b = await create_project(client, carol, team_b["id"])
    own = _TnsrWorld(**{**world.__dict__, "base": f"/api/v1/projects/{project_b['id']}"})

    for routes in (_tsra_routes(world, review_id), _tsra_routes(own, review_id)):
        for method, path in routes:
            response = await client.request(method, path, headers=carol)
            assert response.status_code == 404, (method, path, response.text)
    assert await _tsra_reviews(db) == 1


async def test_another_persons_review_is_404_to_read_and_to_apply(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsr_runner: staged_review.ReviewRunner,
    _tsr_no_calls: respx.Router,
) -> None:
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    review_id = await _tsra_alices_review(client, app, db, _tsr_runner, world, alice_headers)

    read = await client.get(f"{world.base}/sync-reviews/{review_id}", headers=bob_headers)
    applied = await client.post(f"{world.base}/sync-reviews/{review_id}/apply", headers=bob_headers)
    unknown = await client.get(f"{world.base}/sync-reviews/{uuid.uuid4()}", headers=alice_headers)

    assert [r.status_code for r in (read, applied, unknown)] == [404, 404, 404]
    assert read.json() == unknown.json()  # one answer for another person's and an unknown id
    row = await db.get(NodeSyncReview, review_id)
    assert row is not None and row.state == "ready" and row.result is not None


async def test_a_job_naming_a_review_is_read_only_under_its_authors_scope(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsr_runner: staged_review.ReviewRunner,
    _tsr_no_calls: respx.Router,
) -> None:
    """A job naming Alice's review that Bob made (a teammate) is not her Apply: her read names
    none, and Bob still reads 404 exactly as for an unknown id."""
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    review_id = await _tsra_alices_review(client, app, db, _tsr_runner, world, alice_headers)
    db.add(
        Job(
            project_id=world.project, team_id=uuid.UUID(world.team), kind=JobKind.SYNC,
            created_by=world.bob,
            status=JobStatus.FAILED, result_ref=staged_review.apply_ref(review_id),
        )
    )  # fmt: skip
    await db.commit()

    mine = await client.get(f"{world.base}/sync-reviews/{review_id}", headers=alice_headers)
    theirs = await client.get(f"{world.base}/sync-reviews/{review_id}", headers=bob_headers)
    unknown = await client.get(f"{world.base}/sync-reviews/{uuid.uuid4()}", headers=bob_headers)

    assert mine.json()["data"]["apply"] is None
    assert [theirs.status_code, unknown.status_code] == [404, 404]
    assert theirs.json() == unknown.json()


async def test_a_teammate_cannot_review_another_persons_metered_source(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsr_events: list[tuple[str, dict[str, Any]]],
    _tsr_no_calls: respx.Router,
) -> None:
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    plan = _TsrPlan()
    await _tsr_wire(app, db, _tsr_registry(cad=_TsrCad(plan)))

    response = await client.post(
        f"{world.base}/entities/{world.nodes['dA:e1:p1']}/sync/review", headers=bob_headers
    )

    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "not_connection_owner"
    assert plan.configs == []  # the connector never ran: 0 calls (and the catch-all saw none)
    assert await _tsra_reviews(db) == 0
    refused = ("connector_budget.refused", {"source_id": str(world.cad), "reason": "not_owner"})
    assert refused in _tsr_events
    assert not [event for event, _ in _tsr_events if event == "node.sync_reviewed"]


async def test_a_hidden_node_is_neither_reviewed_nor_applied(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsr_events: list[tuple[str, dict[str, Any]]],
    _tsr_runner: staged_review.ReviewRunner,
    _tsr_no_calls: respx.Router,
) -> None:
    """Decision 17: a node hidden from the caller answers the one 'Node not found', before the
    spend check (no 403, no call, no row); a review whose node became hidden is not applied."""
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    plan = _TsrPlan()
    await _tsr_wire(app, db, _tsr_registry(cad=_TsrCad(plan)))
    review = f"{world.base}/entities/{{}}/sync/review"

    hidden = await client.post(review.format(world.nodes["dB:e2:p2"]), headers=bob_headers)
    unknown = await client.post(review.format(uuid.uuid4()), headers=bob_headers)

    assert (hidden.status_code, hidden.json()) == (404, unknown.json())
    assert hidden.json()["error"]["code"] == "not_found"
    assert (plan.configs, await _tsra_reviews(db)) == ([], 0)
    assert not [
        e for e, _ in _tsr_events if e in ("node.sync_reviewed", "connector_budget.refused")
    ]

    review_id = uuid.UUID(
        (await _tsr_ready(client, _tsr_runner, world, alice_headers))["review_id"]
    )
    node = await db.get(GraphEntity, world.nodes["dA:e1:p1"])
    assert node is not None
    node.attrs = {**node.attrs, **visibility_attrs(in_graph=False, onboarded_by=world.bob)}
    await db.commit()

    applied = await client.post(
        f"{world.base}/sync-reviews/{review_id}/apply", headers=alice_headers
    )

    assert (applied.status_code, applied.json()) == (404, unknown.json())
    db.expire_all()
    row = await db.get(NodeSyncReview, review_id)
    assert row is not None and row.state == "ready" and row.result is not None


@pytest.mark.parametrize("who", ["owner", "teammate"])
async def test_a_legacy_grant_is_reviewed_by_no_one(
    who: str,
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsr_no_calls: respx.Router,
) -> None:
    world = await _tnsr_world(client, alice_headers, bob_headers, db, legacy=True)
    plan = _TsrPlan()
    await _tsr_wire(app, db, _tsr_registry(cad=_TsrCad(plan)))
    headers = alice_headers if who == "owner" else bob_headers

    response = await client.post(
        f"{world.base}/entities/{world.nodes['dA:e1:p1']}/sync/review", headers=headers
    )

    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "not_connection_owner"
    assert "older connection" in response.json()["error"]["message"]
    assert (plan.configs, await _tsra_reviews(db)) == ([], 0)


async def test_a_new_review_replaces_the_persons_stored_result_and_no_one_elses(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsr_runner: staged_review.ReviewRunner,
    _tsr_no_calls: respx.Router,
) -> None:
    """A23 (d): a person keeps at most one stored result; a teammate's is not touched."""
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    first = await _tsra_alices_review(client, app, db, _tsr_runner, world, alice_headers)
    bobs = NodeSyncReview(
        project_id=world.project, team_id=uuid.UUID(world.team), source_id=world.git,
        unit_key="", entity_id=world.nodes["src/main.py"], user_id=world.bob, state="ready",
        base_cursor_digest="0" * 64, result={"entities": []}, expires_at=utcnow() + _TSRA_TTL,
    )  # fmt: skip
    db.add(bobs)
    await db.flush()
    bobs_id = bobs.id
    await db.commit()

    latest = [(await _tsr_ready(client, _tsr_runner, world, alice_headers)) for _ in range(3)]

    assert [review["state"] for review in latest] == ["ready", "ready", "ready"]
    db.expire_all()
    kept = await db.scalars(select(NodeSyncReview.id).where(NodeSyncReview.result.is_not(None)))
    assert set(kept) == {uuid.UUID(latest[-1]["review_id"]), bobs_id}
    read = await client.get(f"{world.base}/sync-reviews/{first}", headers=alice_headers)
    applied = await client.post(f"{world.base}/sync-reviews/{first}/apply", headers=alice_headers)
    assert read.json()["data"]["state"] == "expired"
    assert (applied.status_code, applied.json()["error"]["code"]) == (409, "review_expired")


async def test_a_viewer_cannot_start_or_apply_a_review(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsr_runner: staged_review.ReviewRunner,
    _tsr_no_calls: respx.Router,
) -> None:
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    review_id = await _tsra_alices_review(client, app, db, _tsr_runner, world, alice_headers)
    viewer = bearer(_TSRA_VIEWER["sub"], _TSRA_VIEWER["email"])
    await add_member(client, alice_headers, viewer, _TSRA_VIEWER, world.team, role="viewer")
    start, _read, apply = _tsra_routes(world, review_id)

    started = await client.request(start[0], start[1], headers=viewer)
    applied = await client.request(apply[0], apply[1], headers=viewer)

    assert (started.status_code, applied.status_code) == (403, 403)
    assert await _tsra_reviews(db) == 1
