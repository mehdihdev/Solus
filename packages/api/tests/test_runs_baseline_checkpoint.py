"""SOLUSDEV-330 P4 (a scenario raised by the independent check of the read-race fix): the baseline
route keeps its 409 for a recording run when a checkpoint lands inside the request.

`_baseline_plan` turns a refusal into "writes no band" when the run's capture (its checkpoint) is
gone, and it judges that on the record as first read: a checkpoint that replaced the manifest
meanwhile makes a live run's checkpoint look gone, so the plan step drops its 409 `run_active`.
`apply_baseline` then reads the run again under the project lock and the record's row lock and
refuses it, so a recording run is never marked the baseline. This test pins that (it passed before
any change: no defect, a regression guard).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.livebench.runs.baseline_setting import BaselinePlan, plan_baseline
from sqlalchemy.ext.asyncio import AsyncSession
from test_run_capture_v3 import _tcv_manager, _tcv_record, _tcv_start
from test_run_recording_service import _RrsRig
from test_run_recording_service import rig as rig

#: long enough that only the test's own `persist` checkpoints
_TBC_NEVER = 3600.0


async def test_a_recording_runs_baseline_is_refused_though_a_checkpoint_landed_in_the_request(
    rig: _RrsRig,
    db: AsyncSession,
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _tcv_manager(rig, tmp_path / "spool", every=_TBC_NEVER)
    run, _ = await _tcv_start(rig, db, manager)
    capture = manager.active[run.id]
    monkeypatch.setitem(app.state.bench_runs.active, run.id, capture)  # this process holds it

    async def raced(*args: object, **kw: object) -> BaselinePlan:
        await manager.persist(capture, final=False)  # a checkpoint replaces the manifest
        return await plan_baseline(*args, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr("solus_api.livebench.runs.router.plan_baseline", raced)
    url = rig.team.url("bench", "runs", str(run.id), "baseline")

    refused = await client.post(url, headers=alice_headers)

    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "run_active"
    assert (await _tcv_record(db, run.id)).attrs.get("baseline") is not True
    await manager.aclose()
