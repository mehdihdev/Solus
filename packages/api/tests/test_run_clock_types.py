"""SOLUSDEV-330 P3: a run's clock row keeps its counts safe integers (P3 spec section 1.3).

`RunClock.wraps` and `resets` are at most `MAX_SAFE_INT`, as the desktop decoder reads them
(`Number.isSafeInteger`): a version-2 manifest whose clock row counts past it is refused at
`POST /bench/runs/import`, so no stored run is one the desktop cannot open.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from pydantic import ValidationError
from solus_api.graph.packet import MAX_SAFE_INT
from solus_api.livebench.runs.models import RunManifest
from solus_api.livebench.runs.run_clock_types import RunClock
from sqlalchemy.ext.asyncio import AsyncSession
from test_run_manifest_versions import _rmv_clock
from test_runs_import_subject import _ri_import


@pytest.mark.parametrize("field", ["wraps", "resets"])
def test_a_clock_rows_count_is_at_most_the_largest_safe_integer(field: str) -> None:
    row = _rmv_clock("arm/elbow").model_dump()

    assert getattr(RunClock.model_validate({**row, field: MAX_SAFE_INT}), field) == MAX_SAFE_INT
    with pytest.raises(ValidationError):
        RunClock.model_validate({**row, field: MAX_SAFE_INT + 1})


def _rct_manifest(wraps: int) -> RunManifest:
    """A version-2 run of a robot no project holds, its one clock row counting `wraps` (set
    without validation, as a hand-written file would carry it)."""
    clock = _rmv_clock("arm/elbow").model_copy(update={"wraps": wraps})
    return RunManifest(
        robot_id=uuid.uuid4(), started_at=datetime(2026, 11, 19, tzinfo=UTC), clocks=[clock]
    )


async def test_an_import_whose_clock_row_counts_past_the_safe_range_is_refused(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    """2^60 wraps is the import's 422 `invalid_run`; at `MAX_SAFE_INT` the manifest parses and
    the import goes on to its robot check (404: the run names another robot)."""
    _, refused = await _ri_import(client, app, db, alice_headers, _rct_manifest(2**60))
    _, parsed = await _ri_import(client, app, db, alice_headers, _rct_manifest(MAX_SAFE_INT))

    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "invalid_run"
    assert parsed.status_code == 404, parsed.text
