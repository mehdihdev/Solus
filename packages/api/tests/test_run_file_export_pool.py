"""SOLUSDEV-330 P4 review round 1 (S3.2): the export never blocks a worker thread on work the
event loop must do. Each segment is fetched on the loop (the artifact stores read through the
default executor) and handed, one at a time, to the MCAP writer in a worker thread, so exports at
once by more people than the default executor has workers all finish. A fetch that does not
answer in time is a 504 `export_timeout`, and frees the person's claim.
"""

from __future__ import annotations

import asyncio
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from conftest import add_member, bearer, me
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.livebench.runs import run_file_routes
from solus_api.livebench.runs.run_signal_reader import SegmentFetch
from solus_api.models import User
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from test_in_graph import _team
from test_recorded_run_reader import _TRD_SERVO_A, _TRD_SERVO_B
from test_run_file_routes import (
    _TRF_PER_SEGMENT,
    _trf_code,
    _trf_exported,
    _trf_read,
    _trf_recorded,
)

_TFP_CAROL = {"sub": "00000000-0000-0000-0000-0000000000c5", "email": "carol.pool@example.com"}


async def test_three_exports_at_once_on_two_workers_all_finish(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    carol_headers = bearer(_TFP_CAROL["sub"], _TFP_CAROL["email"])
    await me(client, carol_headers)
    await add_member(client, alice_headers, carol_headers, _TFP_CAROL, team.team)
    run = await _trf_recorded(db, app, team, segments=3)
    loop = asyncio.get_running_loop()
    pool = ThreadPoolExecutor(max_workers=2)
    loop.set_default_executor(pool)
    try:
        answers = await asyncio.wait_for(
            asyncio.gather(
                *(
                    client.get(run.url("recording"), headers=headers)
                    for headers in (alice_headers, bob_headers, carol_headers)
                )
            ),
            timeout=20,
        )
    finally:
        loop.set_default_executor(ThreadPoolExecutor())
        pool.shutdown(wait=False)

    assert [answer.status_code for answer in answers] == [200, 200, 200]
    expected = 3 * _TRF_PER_SEGMENT
    for answer in answers[1:]:  # a teammate's: the recorder-only board is left out
        assert _trf_read(answer.content) == {_TRD_SERVO_A: expected, _TRD_SERVO_B: expected}
    assert _trf_read(answers[0].content)[_TRD_SERVO_A] == expected


async def test_a_segment_fetch_that_does_not_answer_is_an_export_timeout(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    await db.execute(update(User).values(data_collection_consent=True))
    await db.commit()
    run = await _trf_recorded(db, app, team, segments=1)

    async def hung(project_id: uuid.UUID, artifact_id: uuid.UUID) -> bytes:
        await asyncio.sleep(60)
        return b""

    def fetcher(*_args: object) -> SegmentFetch:
        return hung

    monkeypatch.setattr(run_file_routes, "_RF_FETCH_SECONDS", 0.05)
    monkeypatch.setattr(run_file_routes, "_rf_fetch", fetcher)
    timed_out = await client.get(run.url("recording"), headers=alice_headers)
    monkeypatch.undo()
    again = await client.get(run.url("recording"), headers=alice_headers)

    assert _trf_code(timed_out) == (504, "export_timeout")
    assert again.status_code == 200, again.text  # the claim was released
    assert await _trf_exported(db, team.project_id) == [
        {"run_id": str(run.run), "file": "recording"}
    ]
