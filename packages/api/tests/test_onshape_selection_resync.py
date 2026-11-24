"""SOLUSDEV-330: changing an Onshape source's tracked documents owes a sync.

Saving a selection while a sync is already running used to leave the new
documents unsynced: the running sync read the old config, and the follow-up
`POST /sync` was refused as `sync_in_progress`. A changed selection now bumps
the source's dirty generation, which the running sync does not acknowledge, so
the recovery cron queues a follow-up once it finishes.
"""

import uuid
from typing import Any

from httpx import AsyncClient
from solus_api.models import Project, Source, SourceStatus, SourceType
from solus_api.services.onshape_webhooks import STATE_KEY, dirty, state_for
from sqlalchemy.ext.asyncio import AsyncSession
from test_hosted_routes import _onshape_source, _project

DOC_A = "48cfe61c1144861fcbfa6bdb"
DOC_B = "d6a62d881427f4261491c76c"


async def _patch(
    client: AsyncClient, headers: dict[str, str], project_id: str, source_id: str, config: Any
) -> None:
    response = await client.patch(
        f"/api/v1/projects/{project_id}/sources/{source_id}",
        json={"config": config},
        headers=headers,
    )
    assert response.status_code == 200, response.text


async def _reloaded(db: AsyncSession, source_id: uuid.UUID) -> Source:
    db.expire_all()
    fresh = await db.get(Source, source_id)
    assert fresh is not None
    return fresh


async def test_a_changed_selection_owes_a_sync_even_while_one_runs(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    project_id = await _project(client, alice_headers)
    source = await _onshape_source(db, project_id)
    source.config = {"documents": [DOC_A], STATE_KEY: {"generation": 3, "acknowledged": 3}}
    source.status = SourceStatus.SYNCING
    source_id = source.id
    await db.commit()

    await _patch(client, alice_headers, project_id, str(source_id), {"documents": [DOC_A, DOC_B]})

    state = state_for(await _reloaded(db, source_id))
    assert state["generation"] == 4
    # The running sync captured generation 3 and acknowledges only that.
    assert dirty({**state, "acknowledged": 3})


async def test_an_unchanged_selection_owes_nothing(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    project_id = await _project(client, alice_headers)
    source = await _onshape_source(db, project_id)
    source.config = {"documents": [DOC_A], STATE_KEY: {"generation": 3, "acknowledged": 3}}
    source_id = source.id
    await db.commit()

    await _patch(client, alice_headers, project_id, str(source_id), {"documents": [DOC_A]})

    assert not dirty(state_for(await _reloaded(db, source_id)))


async def test_the_sync_state_cannot_be_patched_in(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    project_id = await _project(client, alice_headers)
    source = await _onshape_source(db, project_id)
    source.config = {"documents": [DOC_A], STATE_KEY: {"generation": 3, "acknowledged": 3}}
    source_id = source.id
    await db.commit()

    await _patch(
        client,
        alice_headers,
        project_id,
        str(source_id),
        {STATE_KEY: {"generation": 99, "acknowledged": 0}},
    )

    assert state_for(await _reloaded(db, source_id)) == {"generation": 3, "acknowledged": 3}


async def test_other_connectors_get_no_onshape_sync_state(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    project_id = await _project(client, alice_headers)
    project = await db.get(Project, uuid.UUID(project_id))
    assert project is not None
    github = Source(
        project_id=project.id,
        team_id=project.team_id,
        type=SourceType.GITHUB,
        name="strider-fw",
        status=SourceStatus.CONNECTED,
        config={"repo": "octocat/strider-fw", "branch": "main"},
    )
    db.add(github)
    await db.flush()
    github_id = github.id
    await db.commit()

    await _patch(client, alice_headers, project_id, str(github_id), {"branch": "dev"})

    assert STATE_KEY not in (await _reloaded(db, github_id)).config
