"""SOLUSDEV-330 P6-15: the upload of a recording file and the job read, end to end (P6 spec 1.5,
1.6, 1.18): the committed fixtures as bodies, through the real converter, filing and judging."""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from solus_api.core.config import Settings
from solus_api.livebench.recordings import import_filing, intake_route, recording_judge
from solus_api.livebench.recordings import import_jobs as ij
from solus_api.livebench.recordings import import_types as it
from solus_api.livebench.recordings.converter import Converted, ImportFailure, run_converter
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs import store as run_store
from solus_api.models import DataEvent
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession
from test_in_graph import _Team, _team

_TIR_FIXTURES = Path(__file__).parent / "fixtures" / "recordings"
_TIR_MCAP = _TIR_FIXTURES / "bench_mcap_zstd.mcap"
_TIR_DB3 = _TIR_FIXTURES / "bench_sqlite.db3"
_TIR_WAIT_S = 120.0
_TIR_OCTET = "application/octet-stream"


class _TirHeld:
    """A converter double that holds every job in `converting` until its runner closes."""

    async def __call__(
        self, bag: Path, *, run_id: uuid.UUID, format: it.BagFormat, work: Path, out: Path
    ) -> Converted | ImportFailure:
        work.mkdir(mode=0o700, exist_ok=True)
        os.mkdir(out, 0o700)
        await asyncio.Event().wait()
        raise AssertionError("a held conversion never ends by itself")


def _tir_hold(app: FastAPI) -> ij.RecordingImports:
    """The app's runner, replaced by one whose conversions never end (the test closes it)."""
    state = app.state
    held = ij.RecordingImports(
        state.sessionmaker, state.artifact_store, state.envelope_cache, state.settings,
        converter=_TirHeld(),
    )  # fmt: skip
    state.bench_recordings = held
    return held


def _tir_spool(app: FastAPI) -> Path:
    return ij.import_spool_dir(app.state.settings)


async def _tir_post(
    client: AsyncClient, team: _Team, headers: dict[str, str], body: Any, *,
    name: str = "run.mcap", length: int | None = None, content_type: str = _TIR_OCTET,
    robot_id: uuid.UUID | None = None,
) -> Response:  # fmt: skip
    """One upload: `body` bytes or an async iterator; `length` the declared Content-Length."""
    sent = {"content-type": content_type, **headers}
    if length is not None:
        sent["content-length"] = str(length)
    params = {"name": name} | ({} if robot_id is None else {"robot_id": str(robot_id)})
    url = team.url("bench", "recordings")
    return await client.post(url, params=params, content=body, headers=sent)


async def _tir_consent(client: AsyncClient, headers: dict[str, str]) -> None:
    consent = await client.patch(
        "/api/v1/users/me/settings", json={"data_collection_consent": True}, headers=headers
    )
    assert consent.status_code == 200, consent.text


async def _tir_events(app: FastAPI, event_type: str) -> list[dict[str, Any]]:
    async with app.state.sessionmaker() as db:
        rows = await db.scalars(select(DataEvent).where(DataEvent.event_type == event_type))
        return [dict(row.payload) for row in rows]


async def _tir_read(
    client: AsyncClient, team: _Team, headers: dict[str, str], import_id: str
) -> Response:
    return await client.get(team.url("bench", "recordings", import_id), headers=headers)


@pytest.fixture
def settings(settings: Settings, tmp_path: Path) -> Settings:
    return settings.model_copy(update={"bench_recording_import_spool_dir": tmp_path / "imports"})


@pytest.fixture
async def team(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> _Team:
    made = await _team(client, alice_headers, bob_headers)
    await _tir_consent(client, alice_headers)
    return made


@pytest.fixture(autouse=True)
async def _tir_closed(app: FastAPI) -> AsyncIterator[None]:
    yield
    await app.state.bench_recordings.aclose()


class _TirSeen:
    """Reads the job through the route at the start of each stage, then runs the real stage."""

    def __init__(self, client: AsyncClient, team: _Team, headers: dict[str, str]) -> None:
        self.client, self.team, self.headers = client, team, headers
        self.current = ""
        self.read: list[tuple[str, str | None]] = []

    async def _seen(self) -> None:
        answer = await _tir_read(self.client, self.team, self.headers, self.current)
        data = answer.json()["data"]
        self.read.append((data["state"], data["run_id"]))

    async def convert(self, bag: Path, **kwargs: Any) -> Converted | ImportFailure:
        self.current = bag.stem
        await self._seen()
        return await run_converter(bag, **kwargs)

    async def file(self, *args: Any, **kwargs: Any) -> import_filing.FiledRun:
        await self._seen()
        return await import_filing.file_recording(*args, **kwargs)

    async def judge(self, *args: Any, **kwargs: Any) -> recording_judge.JudgeOutcome:
        await self._seen()
        return await recording_judge.judge_recording(*args, **kwargs)


async def _tir_done(
    client: AsyncClient, team: _Team, headers: dict[str, str], import_id: str
) -> dict[str, Any]:
    async with asyncio.timeout(_TIR_WAIT_S):
        while True:
            data: dict[str, Any] = (await _tir_read(client, team, headers, import_id)).json()[
                "data"
            ]
            if data["state"] in ("done", "failed"):
                return data
            await asyncio.sleep(0.05)


@pytest.mark.parametrize(
    ("fixture", "fmt"), [("bench_mcap_zstd.mcap", "mcap"), ("bench_sqlite.db3", "ros2_db3")]
)
async def test_an_upload_answers_202_queued_and_its_job_reads_each_stage_to_done(
    app: FastAPI, client: AsyncClient, team: _Team, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch, fixture: str, fmt: str,
) -> None:  # fmt: skip
    seen = _TirSeen(client, team, alice_headers)
    state = app.state
    state.bench_recordings = ij.RecordingImports(
        state.sessionmaker, state.artifact_store, state.envelope_cache, state.settings,
        converter=seen.convert,
    )  # fmt: skip
    monkeypatch.setattr(ij, "file_recording", seen.file)
    monkeypatch.setattr(ij, "judge_recording", seen.judge)
    body = (_TIR_FIXTURES / fixture).read_bytes()
    answer = await _tir_post(client, team, alice_headers, body, name=fixture)
    assert answer.status_code == 202, answer.text
    job = answer.json()["data"]
    assert (job["state"], job["name"], job["format"], job["bytes"]) == (
        "queued",
        fixture,
        fmt,
        len(body),
    )
    assert job["run_id"] is None and job["reason"] is None and job["limit"] is None
    done = await _tir_done(client, team, alice_headers, job["import_id"])
    assert done["state"] == "done", done
    run_id = done["run_id"]
    assert seen.read == [("converting", None), ("filing", run_id), ("judging", run_id)]
    async with state.sessionmaker() as db:
        entity = await run_store.record(db, team.project_id, uuid.UUID(run_id))
        source = rt.RunRecording.model_validate(entity.attrs[run_store.RECORDING]).source
    assert source is not None and (source.format, source.file_name) == (fmt, fixture)
    assert source.judged == "done"
    assert os.listdir(_tir_spool(app)) == []
    started = await _tir_events(app, "bench.recording_import_started")
    assert started == [{"import_id": job["import_id"], "format": fmt, "bytes": len(body)}]
    (imported,) = await _tir_events(app, "bench.recording_imported")
    assert set(imported) == {
        "import_id", "run_id", "format", "channels", "mapped", "findings", "duration_ms"
    }  # fmt: skip
    assert (imported["import_id"], imported["run_id"], imported["format"]) == (
        job["import_id"],
        run_id,
        fmt,
    )
    counts = [imported[key] for key in ("channels", "mapped", "findings", "duration_ms")]
    assert all(type(count) is int and count >= 0 for count in counts)


async def test_a_queued_job_whose_started_event_is_not_stored_still_answers_202(
    app: FastAPI, client: AsyncClient, team: _Team, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """The job is queued before its started event commits: a failing commit there is logged and
    the answer is still the 202 of the job that runs, readable, and one in flight for the person."""
    _tir_hold(app)
    real = AsyncSession.commit

    async def commit(session: AsyncSession) -> None:
        started = [row for row in session.new if isinstance(row, DataEvent)
                   and row.event_type == "bench.recording_import_started"]  # fmt: skip
        if started:
            raise OperationalError("COMMIT", {}, Exception("the database went away"))
        await real(session)

    monkeypatch.setattr(AsyncSession, "commit", commit)
    body = _TIR_MCAP.read_bytes()
    with caplog.at_level(logging.INFO, logger=intake_route.__name__):
        answer = await _tir_post(client, team, alice_headers, body)
    assert answer.status_code == 202, answer.text
    import_id = answer.json()["data"]["import_id"]
    said = [record.getMessage() for record in caplog.records]  # round 7: ids in the message
    lost = f"recording import started event not stored: import={import_id} error=OperationalError"
    accepted = (
        f"recording upload accepted: import={import_id} format=mcap bytes={len(body)}"
        f" user={team.alice_id}"
    )
    assert lost in said and accepted in said
    read = await _tir_read(client, team, alice_headers, import_id)
    assert read.status_code == 200 and read.json()["data"]["import_id"] == import_id
    again = await _tir_post(client, team, alice_headers, _TIR_MCAP.read_bytes())
    assert again.status_code == 409 and again.json()["error"]["code"] == "import_in_flight"
    assert await _tir_events(app, "bench.recording_import_started") == []


async def test_a_file_is_read_by_its_magic_never_by_its_name(
    app: FastAPI, client: AsyncClient, team: _Team, alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:  # fmt: skip
    _tir_hold(app)
    mcap = await _tir_post(client, team, alice_headers, _TIR_MCAP.read_bytes(), name="x.db3")
    db3 = await _tir_post(client, team, bob_headers, _TIR_DB3.read_bytes(), name="y.mcap")
    assert mcap.status_code == db3.status_code == 202, (mcap.text, db3.text)
    assert (mcap.json()["data"]["format"], db3.json()["data"]["format"]) == ("mcap", "ros2_db3")
    assert (mcap.json()["data"]["name"], db3.json()["data"]["name"]) == ("x.db3", "y.mcap")


# ── W1 ruling 3: the refusals' sentences say when to try again, and end in a full stop ──────────


@pytest.mark.parametrize(
    ("setting", "sentence"),
    [
        (
            "bench_recording_import_bytes_per_hour_per_team",
            "This team has opened its hour's share of recordings. Try again in an hour.",
        ),
        (
            "bench_recording_import_bytes_per_hour_per_user",
            "You have opened your hour's share of recordings. Try again in an hour.",
        ),
    ],
)
async def test_an_hourly_byte_budget_says_to_try_again_in_an_hour(
    app: FastAPI, client: AsyncClient, team: _Team, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch, setting: str, sentence: str,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    body = _TIR_MCAP.read_bytes()
    monkeypatch.setattr(app.state.settings, setting, len(body) - 1)
    with caplog.at_level(logging.INFO, logger=intake_route.__name__):
        answer = await _tir_post(client, team, alice_headers, body)
    assert answer.status_code == 429 and answer.headers["retry-after"] == "3600"
    error = answer.json()["error"]
    assert (error["code"], error["message"]) == ("rate_limited", sentence)
    refused = (
        f"recording upload refused: project={team.project_id} user={team.alice_id}"
        " code=rate_limited"
    )
    assert refused in [record.getMessage() for record in caplog.records]


async def test_an_upload_with_no_length_is_told_so_in_a_full_sentence(
    client: AsyncClient, team: _Team, alice_headers: dict[str, str]
) -> None:
    async def chunks() -> AsyncIterator[bytes]:
        yield _TIR_MCAP.read_bytes()

    answer = await _tir_post(client, team, alice_headers, chunks())
    assert answer.status_code == 411
    assert answer.json()["error"]["message"] == "Content-Length is required."
