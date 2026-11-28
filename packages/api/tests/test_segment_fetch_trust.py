"""SOLUSDEV-330 P4-SEC2: the segment reader trusts the run record, never the manifest (P4 spec
3, P4-SEC2; docs/api/bench-runs.md, "Reading a run's signals").

`segment_fetcher` reads a segment only when the run record's own `recording.segments` lists its
artifact (written by the server's recorder, never by an import), the artifact is a recording
(`source_tool` `bench.recording`) and it is the run's project's. A manifest's `segments` are
hints that must match the record: an imported manifest naming another run's segment reads
nothing of it, and its bytes are never fetched. Any other id is a gap.
"""

from __future__ import annotations

import io
import logging
import uuid
from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from mcap.reader import make_reader
from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.livebench.runs import run_signal_reader
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import RunManifest, RunSummary
from solus_api.livebench.runs.recording_types import RecordingSegment, RunRecording
from solus_api.livebench.runs.run_signal_reader import RecordedRunReader, segment_fetcher
from solus_api.livebench.runs.run_signal_types import ChannelSamples, SignalWindow
from solus_api.models import GraphEntity
from solus_api.services.artifacts import create_artifact, fetch_artifact_bytes
from sqlalchemy.ext.asyncio import AsyncSession
from test_in_graph import _Team, _team
from test_recorded_run_reader import (
    _TRD_START,
    _trd_entity,
    _trd_ramp,
    _trd_row,
    _trd_segment,
    _trd_segment_artifact,
)

_TSF_SERVO = "servo A"
_TSF_LOGGER = "solus_api.livebench.runs.run_signal_reader"


class _TsfBytes:
    """`fetch_artifact_bytes` as the segment fetch calls it, keeping every artifact id asked."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.fetched: list[uuid.UUID] = []
        real = fetch_artifact_bytes

        async def spy(*args: Any, **kwargs: Any) -> Any:
            self.fetched.append(kwargs["artifact_id"])
            return await real(*args, **kwargs)

        monkeypatch.setattr(run_signal_reader, "fetch_artifact_bytes", spy)


async def _tsf_segment(
    db: AsyncSession, app: FastAPI, team: _Team, *, source_tool: str | None = None
) -> RecordingSegment:
    """10 s of servo A at 100 ms in one stored segment: a recording's, or an artifact of
    `source_tool` holding the same bytes."""
    packets = _trd_ramp(_TSF_SERVO, 0, 10_000)
    data = _trd_segment(packets)
    if source_tool is None:
        artifact = await _trd_segment_artifact(db, app, team.project_id, team.alice_id, data)
        return _trd_row(packets, 0, artifact)[0]
    other = await create_artifact(
        db,
        app.state.artifact_store,
        project_id=team.project_id,
        created_by=team.alice_id,
        data=data,
        media_type="application/x-mcap",
        source_tool=source_tool,
        tool_call_id=None,
    )
    other.retained = True
    await db.commit()
    return _trd_row(packets, 0, other.id)[0]


async def _tsf_run(
    db: AsyncSession,
    app: FastAPI,
    team: _Team,
    segment: RecordingSegment,
    *,
    recorded: bool,
) -> GraphEntity:
    """A finished run of Alice's whose manifest names `segment`. `recorded`: a live run whose
    record's `recording` lists it, as the recorder writes it; else an import (no `recording`)."""
    part = await _trd_entity(db, team.project_id, "elbow", kinds.PART)
    subject = {"kind": "part", "root_id": str(part), "part_ids": [str(part)]}
    manifest = RunManifest.model_validate(
        {
            "subject": subject,
            "started_at": _TRD_START,
            "parts": [{"entity_id": str(part), "name": "elbow", "device_id": _TSF_SERVO}],
            "devices": [_TSF_SERVO],
            "segments": [segment.model_dump()],
        }
    )
    info = RunSummary.model_validate(
        {
            "id": uuid.uuid4(),
            "subject": subject,
            "name": "a sweep" if recorded else "an import",
            "origin": "live" if recorded else "recorded",
            "status": "completed",
            "started_at": _TRD_START,
            "ended_at": _TRD_START + timedelta(seconds=10),
        }
    )
    record = run_store.new_record(team.project_id, info, team.alice_id, real=recorded)
    db.add(record)
    await db.flush()
    recording = RunRecording(
        mode="full", segments=[segment], bytes=segment.bytes, written=segment.message_count
    )
    await run_store.save(
        db,
        app.state.artifact_store,
        record,
        info,
        manifest,
        team.alice_id,
        final=True,
        recording=recording if recorded else None,
    )
    await db.commit()
    return record


async def _tsf_read(
    db: AsyncSession, app: FastAPI, team: _Team, run_id: uuid.UUID
) -> tuple[ChannelSamples, SignalWindow]:
    """Servo A's samples and a window of the run, read as Alice through the system-view fetch
    built on the record `store.record` answers."""
    store, ttl = app.state.artifact_store, app.state.settings.artifact_ttl_seconds
    with bind_scope(GraphReadScope(team.project_id, viewer_id=team.alice_id)):
        entity = await run_store.record(db, team.project_id, run_id)
        manifest = await run_store.load(db, store, entity, team.alice_id, ttl)
        fetch = segment_fetcher(db, store, entity, user_id=team.alice_id, ttl_seconds=ttl)
        reader = RecordedRunReader(fetch)
        samples = await reader.channel_samples(entity, manifest, _TSF_SERVO, "position")
        window = await reader.window(
            entity, manifest, part_ids=[], signals=None, from_ms=1000, to_ms=None, points=10
        )
    return samples, window


async def test_an_import_naming_another_runs_segment_reads_nothing_of_it(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    segment = await _tsf_segment(db, app, team)
    await _tsf_run(db, app, team, segment, recorded=True)
    imported = await _tsf_run(db, app, team, segment, recorded=False)
    spy = _TsfBytes(monkeypatch)

    with caplog.at_level(logging.WARNING, logger=_TSF_LOGGER):
        samples, window = await _tsf_read(db, app, team, imported.id)

    assert (samples.values, samples.truncated) == ((), True)
    assert (window.series, window.truncated) == ([], True)
    assert spy.fetched == []
    refused = [r.getMessage() for r in caplog.records if "segment refused" in r.getMessage()]
    assert refused
    assert all(str(imported.id) in line and str(segment.artifact_id) in line for line in refused)


async def test_a_runs_own_recorded_segment_still_reads(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    segment = await _tsf_segment(db, app, team)
    own = await _tsf_run(db, app, team, segment, recorded=True)
    spy = _TsfBytes(monkeypatch)

    samples, window = await _tsf_read(db, app, team, own.id)

    assert (len(samples.values), samples.truncated) == (100, False)
    assert (len(window.series), window.truncated) == (1, False)
    assert set(spy.fetched) == {segment.artifact_id}


async def test_a_listed_segment_whose_artifact_is_not_a_recording_is_refused(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    segment = await _tsf_segment(db, app, team, source_tool="upload")
    run = await _tsf_run(db, app, team, segment, recorded=True)

    with caplog.at_level(logging.WARNING, logger=_TSF_LOGGER):
        samples, window = await _tsf_read(db, app, team, run.id)

    assert (samples.values, samples.truncated) == ((), True)
    assert (window.series, window.truncated) == ([], True)
    assert any(
        "not a recording" in r.getMessage() and str(segment.artifact_id) in r.getMessage()
        for r in caplog.records
    )


async def test_a_listed_artifact_that_is_not_a_recording_is_refused_before_a_byte_is_read(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P4 review round 2 (T2.3): the row's project and `source_tool` are checked before the
    artifact store is touched, so a listed id that is no recording reads nothing."""
    team = await _team(client, alice_headers, bob_headers)
    segment = await _tsf_segment(db, app, team, source_tool="upload")
    run = await _tsf_run(db, app, team, segment, recorded=True)
    spy = _TsfBytes(monkeypatch)
    store = app.state.artifact_store
    reads: list[str] = []
    real_get = store.get

    async def get(key: str) -> bytes:
        reads.append(key)
        return bytes(await real_get(key))

    monkeypatch.setattr(store, "get", get)
    ttl = app.state.settings.artifact_ttl_seconds
    fetch = segment_fetcher(db, store, run, user_id=team.alice_id, ttl_seconds=ttl)

    with pytest.raises(APIError) as refused:
        await fetch(team.project_id, segment.artifact_id)

    assert (refused.value.status_code, refused.value.code) == (404, "segment_refused")
    assert (spy.fetched, reads) == ([], [])


async def test_a_fetch_for_a_project_other_than_the_records_is_refused_unread(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    segment = await _tsf_segment(db, app, team)
    own = await _tsf_run(db, app, team, segment, recorded=True)
    spy = _TsfBytes(monkeypatch)
    ttl = app.state.settings.artifact_ttl_seconds
    fetch = segment_fetcher(
        db, app.state.artifact_store, own, user_id=team.alice_id, ttl_seconds=ttl
    )

    with pytest.raises(APIError):
        await fetch(uuid.uuid4(), segment.artifact_id)
    assert spy.fetched == []


async def test_an_imports_export_holds_nothing_of_another_runs_segment(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The recording download reads its segments through the same fetch: an import naming
    another run's segment exports none of its messages."""
    team = await _team(client, alice_headers, bob_headers)
    segment = await _tsf_segment(db, app, team)
    await _tsf_run(db, app, team, segment, recorded=True)
    imported = await _tsf_run(db, app, team, segment, recorded=False)
    spy = _TsfBytes(monkeypatch)

    response = await client.get(
        f"/api/v1/projects/{team.project_id}/bench/runs/{imported.id}/recording",
        headers=alice_headers,
    )

    assert response.status_code == 200
    assert list(make_reader(io.BytesIO(response.content)).iter_messages()) == []
    assert spy.fetched == []
