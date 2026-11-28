"""SOLUSDEV-330 P4-17: who reads and regenerates a session's write-up (P4 spec 1.10, "Reading
it" and "Regenerate"; decision 17).

`POST /bench/runs/{id}/narrate` regenerates the write-up as the caller: the recorder's replaces
the stored one, a teammate's is answered and never stored. A teammate's read of the run drops
the lines about parts hidden from them and says it trimmed. Another team's run is unknown; a
second regenerate of the same person in flight, a run a capture holds, and a run that is not a
recorded session (an import, a sim run: 409 `not_a_session`) are refused.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.core.errors import APIError
from solus_api.graph import kinds
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_run_tools import _BRT_SECRET, _brt_entity
from test_run_file_routes_access import _tra_own_team
from test_run_subject import _hide
from test_write_up import (
    _TWU_REPLY,
    _twu_attrs,
    _twu_events,
    _twu_file,
    _twu_part,
    _TwuModel,
    _TwuRig,
)
from test_write_up import twu as twu


def _twa_url(rig: _TwuRig, run_id: uuid.UUID, *more: str) -> str:
    return rig.team.url("bench", "runs", str(run_id), *more)


def _twa_scripted(app: FastAPI, monkeypatch: pytest.MonkeyPatch, *replies: str) -> _TwuModel:
    """The app's writer, on a scripted model."""
    model = _TwuModel(*replies)
    monkeypatch.setattr(app.state.write_ups, "complete", model)
    return model


async def _twa_one_part_run(rig: _TwuRig, db: AsyncSession, **options: Any) -> uuid.UUID:
    return await _twu_file(rig, db, [await _twu_part(rig, db, "elbow")], **options)


async def test_the_recorders_regenerate_replaces_the_stored_write_up(
    twu: _TwuRig,
    db: AsyncSession,
    app: FastAPI,
    client: AsyncClient,
    alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_id = await _twa_one_part_run(twu, db)
    await twu.write(twu.writer(None), run_id)
    _twa_scripted(app, monkeypatch, _TWU_REPLY)

    answer = await client.post(_twa_url(twu, run_id, "narrate"), headers=alice_headers)

    assert answer.status_code == 200, answer.text
    data = answer.json()["data"]
    assert data["stored"] is True and data["write_up"]["model_made"] is True
    assert data["write_up"]["trimmed"] is False
    assert (await _twu_attrs(db, run_id))["write_up"]["model_made"] is True
    assert (await _twu_events(db))[-1] == {
        "run_id": str(run_id),
        "model_made": True,
        "sol_mode": "expert",
        "regenerated": True,
        "stored": True,
    }


async def test_a_failed_regenerate_answers_the_fixed_lines_and_stores_nothing(
    twu: _TwuRig,
    db: AsyncSession,
    app: FastAPI,
    client: AsyncClient,
    alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_id = await _twa_one_part_run(twu, db)
    await twu.write(twu.writer(_TwuModel(_TWU_REPLY)), run_id)
    _twa_scripted(app, monkeypatch, "not a JSON object")

    answer = await client.post(_twa_url(twu, run_id, "narrate"), headers=alice_headers)

    data = answer.json()["data"]
    assert data["stored"] is False and data["write_up"]["model_made"] is False
    assert (await _twu_attrs(db, run_id))["write_up"]["model_made"] is True


async def test_a_teammates_regenerate_answers_their_own_and_stores_nothing(
    twu: _TwuRig,
    db: AsyncSession,
    app: FastAPI,
    client: AsyncClient,
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_id = await _twa_one_part_run(twu, db)
    await twu.write(twu.writer(None), run_id)
    model = _twa_scripted(app, monkeypatch, _TWU_REPLY)

    answer = await client.post(_twa_url(twu, run_id, "narrate"), headers=bob_headers)

    assert answer.status_code == 200, answer.text
    data = answer.json()["data"]
    assert data["stored"] is False and data["write_up"]["model_made"] is True
    assert model.calls[0]["user_id"] == twu.bob  # metered on the caller
    assert (await _twu_attrs(db, run_id))["write_up"]["model_made"] is False
    last = (await _twu_events(db))[-1]
    assert (last["stored"], last["regenerated"]) == (False, True)


async def test_a_teammates_read_drops_the_lines_about_their_hidden_parts(
    twu: _TwuRig,
    db: AsyncSession,
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    robot = await _brt_entity(db, twu.project, "arm", kinds.PHYSICAL_ROBOT)
    elbow = await _twu_part(twu, db, "elbow", "arm/elbow")
    secret = await _twu_part(twu, db, _BRT_SECRET, "usb:SECRET")
    await _hide(db, twu.alice, secret.entity_id)
    run_id = await _twu_file(twu, db, [elbow, secret], robot=robot)
    await twu.write(twu.writer(None), run_id)

    his = await client.get(_twa_url(twu, run_id), headers=bob_headers)
    hers = await client.get(_twa_url(twu, run_id), headers=alice_headers)

    assert (his.status_code, hers.status_code) == (200, 200)
    shown, whole = his.json()["data"]["write_up"], hers.json()["data"]["write_up"]
    assert shown["trimmed"] is True and whole["trimmed"] is False
    assert _BRT_SECRET not in his.text and str(secret.entity_id) not in his.text
    assert [line["text"] for line in shown["blocks"]["what_happened"]] == [
        "elbow: 2 signals recorded.",
        "elbow supply.voltage stayed between 11.5 and 12.5 V.",
    ]
    assert len(whole["blocks"]["what_happened"]) == 4
    assert hers.json()["data"]["recording"] is None  # filed with no recorder


async def test_another_teams_run_is_unknown_to_both_routes(
    twu: _TwuRig,
    db: AsyncSession,
    client: AsyncClient,
    bob_headers: dict[str, str],
) -> None:
    run_id = await _twa_one_part_run(twu, db)
    other = await _tra_own_team(client, bob_headers, "Team B")

    url = other.url("bench", "runs", str(run_id))
    told = await client.post(f"{url}/narrate", headers=bob_headers)
    read = await client.get(url, headers=bob_headers)

    assert (told.status_code, read.status_code) == (404, 404)
    assert (await client.post(_twa_url(twu, run_id, "narrate"))).status_code == 401


async def test_a_second_regenerate_in_flight_is_busy_and_a_running_run_is_refused(
    twu: _TwuRig,
    db: AsyncSession,
    app: FastAPI,
    client: AsyncClient,
    alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_id = await _twa_one_part_run(twu, db)
    running = await _twa_one_part_run(twu, db, at=60, status="running")
    monkeypatch.setitem(app.state.bench_runs.active, running, object())  # a capture holds it
    model = _twa_scripted(app, monkeypatch, _TWU_REPLY)
    model.gate = asyncio.Event()
    url = _twa_url(twu, run_id, "narrate")

    first = asyncio.create_task(client.post(url, headers=alice_headers))
    for _ in range(500):
        if model.calls:
            break
        await asyncio.sleep(0.01)
    second = await client.post(url, headers=alice_headers)
    model.gate.set()
    done = await first
    active = await client.post(_twa_url(twu, running, "narrate"), headers=alice_headers)

    assert model.calls, "the first regenerate never reached the model"
    assert (second.status_code, second.json()["error"]["code"]) == (409, "write_up_busy")
    assert done.status_code == 200, done.text
    assert (active.status_code, active.json()["error"]["code"]) == (409, "run_active")


@pytest.mark.parametrize("origin", ["recorded", "synthetic", "sim"])
async def test_an_import_or_a_sim_run_is_never_written_up_on_regenerate(
    twu: _TwuRig,
    db: AsyncSession,
    app: FastAPI,
    client: AsyncClient,
    alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    origin: str,
) -> None:
    """Review round 1 (S4.3): only a recorded live session is written up. Its recorder's
    regenerate of an import or a sim run is 409 `not_a_session`: no call, nothing stored."""
    run_id = await _twa_one_part_run(twu, db, origin=origin)
    model = _twa_scripted(app, monkeypatch, _TWU_REPLY)

    answer = await client.post(_twa_url(twu, run_id, "narrate"), headers=alice_headers)
    detail = await client.get(_twa_url(twu, run_id), headers=alice_headers)

    assert (answer.status_code, answer.json()["error"]["code"]) == (409, "not_a_session")
    assert model.calls == []
    attrs = await _twu_attrs(db, run_id)
    assert "write_up" not in attrs and "summary" not in attrs.get("model_calls", {})
    assert await _twu_events(db) == []
    assert detail.status_code == 200 and detail.json()["data"]["write_up"] is None


async def test_the_writer_refuses_a_run_that_is_not_a_recorded_session(
    twu: _TwuRig, db: AsyncSession
) -> None:
    """Every caller of `WriteUpWriter.write` is covered, not only the route."""
    run_id = await _twa_one_part_run(twu, db, origin="sim")
    model = _TwuModel(_TWU_REPLY)

    with pytest.raises(APIError) as refused:
        await twu.write(twu.writer(model), run_id)

    assert (refused.value.status_code, refused.value.code) == (409, "not_a_session")
    assert model.calls == [] and "write_up" not in await _twu_attrs(db, run_id)
