"""SOLUSDEV-326 P8 review M4: stopping a Run that a running routine filed stops the routine, so the
arm holds and the routine's end_reason is recorded."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi import FastAPI
from guided_rig import FakeClock
from httpx import AsyncClient
from routine_rig import FakeCallbacks, FakeRoutineHandle
from solus_api.hardware.routines import ROUTINES
from sqlalchemy.ext.asyncio import AsyncSession
from test_runs_service import _filed_record, _ids, _start, _stop, _sweep_record


class FilingCallbacks(FakeCallbacks):
    """on_end files the Run the way the real callbacks do."""

    def __init__(self, stop: Any) -> None:
        super().__init__(FakeClock())
        self._stop = stop

    async def on_end(self, op: Any, reason: str, detail: str | None) -> None:
        await super().on_end(op, reason, detail)
        await self._stop(uuid.UUID(op.run_id), reason)


async def _routine(project: uuid.UUID, user: uuid.UUID, run_id: uuid.UUID, cb: Any) -> Any:
    handle = FakeRoutineHandle()
    op = await ROUTINES.start(
        handle,
        {"duration_s": 5},
        project_id=project,
        user_id=user,
        conversation_id=uuid.uuid4(),
        robot_id=uuid.uuid4(),
        device_ref="usb:fixture",
        run_id=str(run_id),
        callbacks=cb,
    )
    return handle, op


@pytest.mark.asyncio
async def test_run_stop_route_stops_the_routine_and_records_why(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = await _ids(client, app, db, alice_headers, monkeypatch)
    try:
        info = await _start(app, db, ids, _sweep_record())
        cb = FilingCallbacks(lambda run, reason: _stop(app, db, ids, run, end_reason=reason))
        handle, op = await _routine(ids[0], ids[3], info.id, cb)

        res = await client.post(
            f"/api/v1/projects/{ids[0]}/bench/runs/{info.id}/stop", headers=alice_headers
        )

        assert res.status_code == 200, res.text
        assert handle.stops == ["stopped"]  # the arm holds
        assert cb.ends == [("stopped", None)]
        assert ROUTINES.get(op.id) is None
        filed = await _filed_record(app, db, ids, info.id)
        assert filed.end_reason == "stopped"
    finally:
        await ROUTINES.end_all("restart")
        await app.state.bench_runs.aclose()


@pytest.mark.asyncio
async def test_run_stop_route_leaves_another_projects_routine_alone(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = await _ids(client, app, db, alice_headers, monkeypatch)
    try:
        info = await _start(app, db, ids, _sweep_record())
        cb = FilingCallbacks(lambda run, reason: _stop(app, db, ids, run, end_reason=reason))
        handle, op = await _routine(uuid.uuid4(), ids[3], info.id, cb)  # other project's op

        res = await client.post(
            f"/api/v1/projects/{ids[0]}/bench/runs/{info.id}/stop", headers=alice_headers
        )

        assert res.status_code == 200
        assert handle.stops == [] and ROUTINES.get(op.id) is op
    finally:
        await ROUTINES.end_all("restart")
        await app.state.bench_runs.aclose()
