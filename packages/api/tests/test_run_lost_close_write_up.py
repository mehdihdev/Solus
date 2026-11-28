"""SOLUSDEV-330 P4 review round 1 (S5.3): the write-up a lost run's close schedules starts only
after the close is committed. `_lost` files the run and its `bench.run_stopped` in one committed
state before `on_stopped` hands the run to the writer, so the write's first read finds the run
stopped and nothing of the close is left for the caller's commit; no write-up failure is logged.
"""

from __future__ import annotations

import asyncio
import logging
import uuid

import pytest
from httpx import AsyncClient
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.livebench.bench_subject_types import BenchActor
from solus_api.livebench.runs.capture import RUN_STOPPED
from solus_api.livebench.runs.run_recording_service import stop_recording
from solus_api.models import DataEvent, SolMode, User
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_run_lost_heartbeat import stale_checkpoint
from test_write_up import _twu_attrs, _twu_file, _twu_mode, _twu_part
from test_write_up_stop import (  # noqa: F401 — `tws` is a fixture
    _TWS_WAIT,
    _tws_lost,
    _TwsRig,
    tws,
)


async def test_a_lost_runs_close_is_committed_before_its_write_up_is_scheduled(
    tws: _TwsRig,  # noqa: F811 — the imported fixture
    db: AsyncSession,
    caplog: pytest.LogCaptureFixture,
) -> None:
    run_id = await _tws_lost(tws, db)
    user = await db.get(User, tws.alice)
    assert user is not None
    actor = BenchActor(
        project_id=tws.bench.project, team_id=uuid.UUID(tws.bench.team.team), user=user, via="bench"
    )
    pending: list[list[object]] = []
    async with tws.bench.maker() as closing:

        def scheduled(project_id: uuid.UUID, run: uuid.UUID) -> None:
            pending.append(list(closing.new))  # what the close would leave to the caller's commit
            tws.writer.schedule(project_id, run)

        tws.bench.captures.on_stopped = scheduled
        with (
            caplog.at_level(logging.WARNING),
            bind_scope(GraphReadScope(actor.project_id, viewer_id=user.id)),
        ):
            stopped = await stop_recording(tws.bench.deps, closing, actor, run_id=run_id)
            await tws.writer.settled(run_id, _TWS_WAIT)

    assert stopped.status == "interrupted"
    assert pending == [[]]
    attrs = await _twu_attrs(db, run_id)
    assert (attrs["summary"]["status"], attrs["write_up"]["state"]) == ("interrupted", "written")
    events = await db.scalars(select(DataEvent).where(DataEvent.event_type == RUN_STOPPED))
    assert [event.payload["run_id"] for event in events] == [str(run_id)]
    assert not [r for r in caplog.records if "write-up failed" in r.getMessage()]


@pytest.mark.parametrize(("route", "who"), [("pin", "alice"), ("baseline", "bob")])
async def test_a_lost_runs_close_stamps_writing_in_its_recorders_mode_before_the_write(
    tws: _TwsRig,  # noqa: F811 — the imported fixture
    db: AsyncSession,
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    route: str,
    who: str,
) -> None:
    """Review round 2, T1.4: the close's final save stamps `write_up` as `writing`, as a Stop's
    does, in the recorder's SOL mode whoever closed it, before the write-up's call lands."""
    await _twu_mode(db, tws.alice, SolMode.GUIDE)
    await _twu_mode(db, uuid.UUID(tws.bench.team.bob["id"]), SolMode.EXPERT)
    run_id = await _tws_lost(tws, db)
    await stale_checkpoint(db, run_id)
    tws.model.gate = asyncio.Event()
    url = tws.bench.team.url("bench", "runs", str(run_id), route)

    closed = await client.post(url, headers=alice_headers if who == "alice" else bob_headers)
    held = (await _twu_attrs(db, run_id)).get("write_up")
    tws.model.gate.set()
    await tws.writer.settled(run_id, _TWS_WAIT)

    assert closed.status_code == 200, closed.text
    assert held is not None and (held["state"], held["sol_mode"]) == ("writing", "guide")
    attrs = await _twu_attrs(db, run_id)
    assert (attrs["summary"]["status"], attrs["write_up"]["state"]) == ("interrupted", "written")


async def test_a_lost_sim_runs_close_stamps_no_write_up(
    tws: _TwsRig,  # noqa: F811 — the imported fixture
    db: AsyncSession,
    client: AsyncClient,
    alice_headers: dict[str, str],
) -> None:
    part = await _twu_part(tws.filing, db, "lost sim board")
    run_id = await _twu_file(tws.filing, db, [part], status="running", origin="sim")
    await stale_checkpoint(db, run_id)

    pinned = await client.post(
        tws.bench.team.url("bench", "runs", str(run_id), "pin"), headers=alice_headers
    )

    assert pinned.status_code == 200, pinned.text
    attrs = await _twu_attrs(db, run_id)
    assert attrs["summary"]["status"] == "interrupted" and "write_up" not in attrs
    assert tws.model.calls == []
