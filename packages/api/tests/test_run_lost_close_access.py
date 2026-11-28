"""SOLUSDEV-330 P4 review round 2, T1.5: who may close a lost run.

A pin, a baseline and a regenerate close a lost run before they act (`router._close_lost`: one
`bench.run_stopped`, its one write-up). That close is a data-changing side effect, so it is held
to the routes' own reach: a teammate for whom the run is hidden (it is Alice's alone), a member
of another team through their own project, a person outside the team and an unauthenticated
call all get nothing but a refusal, and the run stays as it was (still `running`, no event, no
write-up, no model call). Alice's own pin then closes it, so the run was a lost one all along.
"""

from __future__ import annotations

import uuid

import pytest
from conftest import bearer, me
from httpx import AsyncClient
from solus_api.livebench.runs.capture import RUN_STOPPED
from solus_api.models import DataEvent
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_hardware_router import _hw_project
from test_run_lost_heartbeat import stale_checkpoint
from test_write_up import _twu_attrs, _twu_file, _twu_part
from test_write_up_stop import _TwsRig, tws  # noqa: F401 — `tws` is a fixture

_TLCA_CAROL = {"sub": "00000000-0000-0000-0000-0000000000ca", "email": "carol.lost@example.com"}


@pytest.mark.parametrize("route", ["pin", "baseline", "narrate"])
async def test_nobody_out_of_reach_closes_a_lost_run(
    tws: _TwsRig,  # noqa: F811 — the imported fixture
    db: AsyncSession,
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    route: str,
) -> None:
    part = await _twu_part(tws.filing, db, "hidden lost board")
    run_id = await _twu_file(tws.filing, db, [part], status="running", only_for=tws.alice)
    await stale_checkpoint(db, run_id)
    path = f"bench/runs/{run_id}/{route}"
    theirs, _ = await _hw_project(client, bob_headers)  # Bob's own team's project
    carol = bearer(_TLCA_CAROL["sub"], _TLCA_CAROL["email"])
    await me(client, carol)

    anonymous = await client.post(tws.bench.team.url(*path.split("/")))
    hidden = await client.post(tws.bench.team.url(*path.split("/")), headers=bob_headers)
    other_team = await client.post(f"/api/v1/projects/{theirs}/{path}", headers=bob_headers)
    outsider = await client.post(tws.bench.team.url(*path.split("/")), headers=carol)

    assert anonymous.status_code == 401
    assert (hidden.status_code, hidden.json()["error"]["code"]) == (404, "not_found")
    assert (other_team.status_code, other_team.json()["error"]["code"]) == (404, "not_found")
    assert outsider.status_code == 404, outsider.text
    attrs = await _twu_attrs(db, run_id)
    assert attrs["summary"]["status"] == "running" and "write_up" not in attrs
    assert "pinned" not in attrs and "baseline" not in attrs
    events = await db.scalars(select(DataEvent).where(DataEvent.event_type == RUN_STOPPED))
    assert [event for event in events if event.payload["run_id"] == str(run_id)] == []
    assert tws.model.calls == []
    pinned = await client.post(
        tws.bench.team.url("bench", "runs", str(run_id), "pin"), headers=alice_headers
    )
    assert pinned.status_code == 200, pinned.text
    assert pinned.json()["data"]["status"] == "interrupted"
    assert uuid.UUID(pinned.json()["data"]["id"]) == run_id
