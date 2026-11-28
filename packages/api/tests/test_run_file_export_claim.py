"""SOLUSDEV-330 P4 review round 3 (U2.4): the export claim during the rewrite. Each segment the
rewrite adds refreshes the caller's claim, so `EXPORT_HOLD_SECONDS` bounds a stall, never the
whole rewrite: a rewrite longer than the hold that keeps progressing finishes and keeps the
person's one slot; one whose claim is no longer the caller's stops at its next segment with 503
`export_expired`, its file closed and nothing emitted.
"""

from __future__ import annotations

import tempfile
import uuid
from types import SimpleNamespace
from typing import IO, Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.core.errors import APIError
from solus_api.livebench.runs import run_file_routes
from solus_api.livebench.runs.run_file_routes import EXPORT_HOLD_SECONDS, MAX_EXPORTS, _RfExports
from solus_api.livebench.runs.run_signal_reader import SegmentFetch
from solus_api.models import User
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from test_in_graph import _Team, _team
from test_recorded_run_reader import _TRD_SERVO_A
from test_run_file_routes import (
    _TRF_PER_SEGMENT,
    _trf_code,
    _trf_exported,
    _trf_read,
    _trf_recorded,
    _TrfRun,
)

#: Four segments at five minutes each: a 20-minute rewrite, past the 15-minute hold.
_TFC_SEGMENTS = 4
_TFC_STEP = 5 * 60.0


class _TfcClock:
    """A monotonic clock the test moves."""

    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


def _tfc_busy(exports: _RfExports, user: uuid.UUID) -> bool:
    """Whether the person's second export would be refused 409 `export_busy` now."""
    try:
        exports.claim(user)
    except APIError as exc:
        assert (exc.status_code, exc.code) == (409, "export_busy")
        return True
    return False


async def _tfc_run(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    headers: tuple[dict[str, str], dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[_Team, _TrfRun, _RfExports, _TfcClock]:
    """Alice's four-segment run, the route's export claims on a clock the test moves."""
    team = await _team(client, *headers)
    await db.execute(update(User).values(data_collection_consent=True))
    await db.commit()
    run = await _trf_recorded(db, app, team, segments=_TFC_SEGMENTS)
    clock = _TfcClock()
    exports = _RfExports(MAX_EXPORTS, clock=clock)
    monkeypatch.setattr(run_file_routes, "_RF_EXPORTS", exports)
    return team, run, exports, clock


def _tfc_fetching(monkeypatch: pytest.MonkeyPatch, before: Any) -> None:
    """The route's segment fetch, with `before(artifact_id)` awaited ahead of each segment."""
    real = run_file_routes._rf_fetch

    def fetcher(*args: Any) -> SegmentFetch:
        fetch = real(*args)

        async def fetched(project_id: uuid.UUID, artifact_id: uuid.UUID) -> bytes:
            before(artifact_id)
            return await fetch(project_id, artifact_id)

        return fetched

    monkeypatch.setattr(run_file_routes, "_rf_fetch", fetcher)


async def test_a_rewrite_longer_than_the_hold_that_keeps_progressing_finishes(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team, run, exports, clock = await _tfc_run(
        client, app, db, (alice_headers, bob_headers), monkeypatch
    )
    busy: list[bool] = []

    def slow(_artifact: uuid.UUID) -> None:
        clock.now += _TFC_STEP
        busy.append(_tfc_busy(exports, team.alice_id))  # her second export, mid-rewrite

    _tfc_fetching(monkeypatch, slow)

    answer = await client.get(run.url("recording"), headers=alice_headers)

    assert answer.status_code == 200, answer.text
    assert _trf_read(answer.content)[_TRD_SERVO_A] == _TFC_SEGMENTS * _TRF_PER_SEGMENT
    assert busy == [True] * _TFC_SEGMENTS  # 20 minutes in, still one export of hers
    assert await _trf_exported(db, team.project_id) == [
        {"run_id": str(run.run), "file": "recording"}
    ]


async def test_a_rewrite_whose_claim_was_replaced_stops_at_its_next_segment(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first segment stalls past the hold and her next export takes the slot: the old
    rewrite stops after that segment, fetching no other, its file closed, nothing emitted."""
    team, run, exports, clock = await _tfc_run(
        client, app, db, (alice_headers, bob_headers), monkeypatch
    )
    fetched: list[uuid.UUID] = []
    files: list[IO[bytes]] = []

    def stalled(artifact: uuid.UUID) -> None:
        fetched.append(artifact)
        if len(fetched) == 1:
            clock.now += EXPORT_HOLD_SECONDS
            exports.claim(team.alice_id)

    def spooled(**kwargs: Any) -> IO[bytes]:
        files.append(tempfile.SpooledTemporaryFile(**kwargs))  # noqa: SIM115 — closed by the route
        return files[-1]

    _tfc_fetching(monkeypatch, stalled)
    monkeypatch.setattr(run_file_routes, "tempfile", SimpleNamespace(SpooledTemporaryFile=spooled))

    answer = await client.get(run.url("recording"), headers=alice_headers)

    assert _trf_code(answer) == (503, "export_expired")
    assert fetched == [run.segments[0].artifact_id]
    assert [file.closed for file in files] == [True]
    assert await _trf_exported(db, team.project_id) == []
