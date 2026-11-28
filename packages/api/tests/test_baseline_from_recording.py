"""SOLUSDEV-330 P4-15: baselines from every sample (P4 spec 1.12; docs/api/bench-runs.md,
"Baselines from every sample").

A baseline band is p1 and p99 with `hz = (n - 1) / span`, which a thinned sample gets wrong. So
the baseline plan asks `samples_of_channels` once for every planned channel and the window
evaluator's learned bands of a baseline with segments come from one `samples_of_channels`,
cached with the manifest. A run with no segments reads its sample as before. Only the planned
channels' devices are decoded: never a part hidden from the reader nor a recorder-only board.
"""

from __future__ import annotations

import statistics
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.connectors.httpcache import InMemoryCacheStore
from solus_api.graph import kinds
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.packet import TelemetryPacket
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.hardware.config import PartConfig, TelemetryChannel
from solus_api.livebench.bench_router import BenchEventRing
from solus_api.livebench.findings.envelopes import EnvelopeCache, build_envelope
from solus_api.livebench.findings.measured_bands import band_of_samples, learned_stated
from solus_api.livebench.findings.rules import SIGNAL_RULES
from solus_api.livebench.findings.window_evaluator import WindowEvaluator
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.baseline_setting import BaselinePlan, plan_baseline
from solus_api.livebench.runs.models import RunManifest, RunSummary
from solus_api.livebench.runs.recording_types import OverviewRow, RunRecording
from solus_api.livebench.runs.run_signal_reader import (
    ManifestSignalReader,
    RecordedRunReader,
    segment_fetcher,
)
from solus_api.livebench.runs.run_signal_types import ChannelSamples, RunSignalReader
from solus_api.livebench.sessions import SessionView
from solus_api.orchestration.gateway import default_orchestration_config
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_in_graph import _Team, _team
from test_recorded_run_reader import (
    _trd_entity,
    _trd_row,
    _trd_segment,
    _trd_segment_artifact,
    _TrdSpy,
)
from test_run_subject import _hide

_TBR_START = datetime(2026, 11, 19, 10, 0, tzinfo=UTC)
_TBR_SERVO, _TBR_GRIP, _TBR_LOOSE = "servo A", "servo B", "BOARD-0001"
_TBR_SECONDS = 60
_TBR_HZ = 100


def _tbr_value(n: int) -> float:
    """A sawtooth with one spike a second: p1 and p99 of every sample differ from the sample's."""
    return 500.0 if n % _TBR_HZ == 37 else float(n % 50)


def _tbr_full(device: str) -> list[TelemetryPacket]:
    """60 s of `device` at 100 Hz."""
    return [
        TelemetryPacket(
            device_id=device,
            timestamp=_TBR_START + timedelta(milliseconds=10 * n),
            values={"position": _tbr_value(n)},
            units={"position": "deg"},
        )
        for n in range(_TBR_SECONDS * _TBR_HZ)
    ]


def _tbr_overview(device: str) -> OverviewRow:
    return OverviewRow(
        device_id=device,
        signal="position",
        unit="deg",
        count=_TBR_SECONDS * _TBR_HZ,
        first_at=_TBR_START,
        last_at=_TBR_START + timedelta(milliseconds=10 * (_TBR_SECONDS * _TBR_HZ - 1)),
        min=0.0,
        max=500.0,
        lo=[0.0] * _TBR_SECONDS,
        hi=[500.0] * _TBR_SECONDS,
    )


async def _tbr_run(
    db: AsyncSession,
    app: FastAPI,
    team: _Team,
    parts: dict[uuid.UUID, str],
    *,
    recorded: bool,
    loose: bool = False,
) -> uuid.UUID:
    """A finished run of Alice's over `parts` (entity id to device): with `recorded`, every packet
    in one segment and a sample of one packet in 50 (`sample_cell_ms` 500); else the sample is
    every packet and there is no segment. `loose`: a board no part is streamed too."""
    devices = [*parts.values(), *([_TBR_LOOSE] if loose else [])]
    full = [packet for device in devices for packet in _tbr_full(device)]
    sample = full[::50] if recorded else full
    fields: dict[str, Any] = {}
    if recorded:
        data = _trd_segment(full)
        artifact = await _trd_segment_artifact(db, app, team.project_id, team.alice_id, data)
        row, _ = _trd_row(full, 0, artifact)
        fields = {
            "sample_cell_ms": 500,
            "overview_bucket_ms": 1000,
            "overview": [_tbr_overview(device).model_dump() for device in devices],
            "segments": [row.model_dump()],
        }
    subject = {"kind": "parts", "part_ids": [str(part) for part in parts]}
    manifest = RunManifest.model_validate(
        {
            "subject": subject,
            "started_at": _TBR_START,
            "parts": [
                {"entity_id": str(part), "name": device, "device_id": device}
                for part, device in parts.items()
            ],
            "packets": [packet.model_dump() for packet in sample],
            "devices": devices,
            **fields,
        }
    )
    info = RunSummary.model_validate(
        {
            "id": uuid.uuid4(),
            "subject": subject,
            "name": "baseline sweep",
            "origin": "live",
            "status": "completed",
            "started_at": _TBR_START,
            "ended_at": _TBR_START + timedelta(seconds=_TBR_SECONDS),
        }
    )
    record = run_store.new_record(team.project_id, info, team.alice_id, real=True)
    db.add(record)
    await db.flush()
    store = app.state.artifact_store
    # the recorder's own list of the segments, which the fetch trusts (P4-SEC2)
    recording = RunRecording(mode="full", segments=manifest.segments) if recorded else None
    await run_store.save(
        db, store, record, info, manifest, team.alice_id, final=True, recording=recording
    )
    return info.id


async def _tbr_reader(
    db: AsyncSession, app: FastAPI, team: _Team, run_id: uuid.UUID
) -> RecordedRunReader:
    ttl = app.state.settings.artifact_ttl_seconds
    record = await run_store.record(db, team.project_id, run_id)
    return RecordedRunReader(
        segment_fetcher(
            db, app.state.artifact_store, record, user_id=team.alice_id, ttl_seconds=ttl
        )
    )


async def _tbr_plan(
    db: AsyncSession,
    app: FastAPI,
    team: _Team,
    reader: RunSignalReader,
    run_id: uuid.UUID,
    part_ids: list[uuid.UUID] | None = None,
) -> BaselinePlan:
    with bind_scope(GraphReadScope(team.project_id, viewer_id=team.alice_id)):
        return await plan_baseline(
            db,
            reader,
            app.state.artifact_store,
            team.project_id,
            team.alice_id,
            run_id,
            part_ids,
            ttl_seconds=app.state.settings.artifact_ttl_seconds,
        )


def _tbr_true_band() -> tuple[float, float, float]:
    values = [_tbr_value(n) for n in range(_TBR_SECONDS * _TBR_HZ)]
    cuts = statistics.quantiles(values, n=100, method="inclusive")
    span = 0.01 * (len(values) - 1)
    return cuts[0], cuts[98], (len(values) - 1) / span


async def test_a_long_runs_band_has_the_true_n_and_hz_from_every_sample(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spy = _TrdSpy(monkeypatch)
    team = await _team(client, alice_headers, bob_headers)
    elbow = await _trd_entity(db, team.project_id, "elbow", kinds.PART)
    run_id = await _tbr_run(db, app, team, {elbow: _TBR_SERVO}, recorded=True)

    plan = await _tbr_plan(db, app, team, await _tbr_reader(db, app, team, run_id), run_id)
    from_sample = await _tbr_plan(db, app, team, ManifestSignalReader(), run_id)

    band = plan.parts[0].bands["position"]
    lo, hi, hz = _tbr_true_band()
    assert (band.n, band.lo, band.hi, band.unit, band.truncated) == (6000, lo, hi, "deg", False)
    assert band.hz == pytest.approx(hz) and band.hz == pytest.approx(100.0)
    thinned = from_sample.parts[0].bands["position"]
    assert thinned.n == 120 and thinned.hz == pytest.approx(2.0)  # what the sample would say
    assert spy.devices == [frozenset({_TBR_SERVO})]  # one pass for the plan


async def test_a_short_runs_band_is_unchanged(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    elbow = await _trd_entity(db, team.project_id, "elbow", kinds.PART)
    run_id = await _tbr_run(db, app, team, {elbow: _TBR_SERVO}, recorded=False)

    recorded = await _tbr_plan(db, app, team, await _tbr_reader(db, app, team, run_id), run_id)
    plain = await _tbr_plan(db, app, team, ManifestSignalReader(), run_id)

    assert recorded == plain
    assert recorded.parts[0].bands["position"].n == 6000


async def test_a_baseline_decodes_only_the_planned_channels_devices(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A run of the elbow, a gripper Alice keeps out of the graph and a loose board no part is:
    a baseline of the elbow decodes the elbow's device only."""
    spy = _TrdSpy(monkeypatch)
    team = await _team(client, alice_headers, bob_headers)
    elbow = await _trd_entity(db, team.project_id, "elbow", kinds.PART)
    grip = await _trd_entity(db, team.project_id, "gripper", kinds.PART)
    await _hide(db, team.alice_id, grip)
    parts = {elbow: _TBR_SERVO, grip: _TBR_GRIP}
    run_id = await _tbr_run(db, app, team, parts, recorded=True, loose=True)

    reader = await _tbr_reader(db, app, team, run_id)
    plan = await _tbr_plan(db, app, team, reader, run_id, [elbow])

    assert [part.part_id for part in plan.parts] == [elbow]
    assert spy.devices == [frozenset({_TBR_SERVO})]


async def test_the_evaluators_learned_bound_of_a_recorded_baseline_comes_from_its_bands(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    engine: AsyncEngine,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The baseline run's bands are read once, with its manifest (one `samples_of_channels` over
    its parts' overview channels: never the loose board), and cached with it; the learned tier
    of the envelope states them, not the thinned sample."""
    spy = _TrdSpy(monkeypatch)
    team = await _team(client, alice_headers, bob_headers)
    elbow = await _trd_entity(db, team.project_id, "elbow", kinds.PART)
    run_id = await _tbr_run(db, app, team, {elbow: _TBR_SERVO}, recorded=True, loose=True)
    async with async_sessionmaker(engine)() as fresh:
        baseline = run_store.summary(await run_store.record(fresh, team.project_id, run_id))

    async def baseline_for(db: AsyncSession, project_id: uuid.UUID, root: uuid.UUID) -> Any:
        return baseline if root == elbow else None

    monkeypatch.setattr(run_store, "baseline_for", baseline_for)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    evaluator = WindowEvaluator(
        InMemoryTelemetryBuffer(),
        maker,
        EnvelopeCache(InMemoryCacheStore()),
        SIGNAL_RULES,
        BenchEventRing(),
        artifacts=app.state.artifact_store,
    )
    view = SessionView(team.project_id, uuid.uuid4(), elbow, team.alice_id, {})

    manifest, held_run, bands = await evaluator._baseline_run(db, view, elbow)
    again = await evaluator._baseline_run(db, view, elbow)

    assert manifest is not None and held_run == run_id and bands is not None
    assert again == (manifest, run_id, bands)
    assert spy.devices == [frozenset({_TBR_SERVO})]  # once, the parts' devices only
    lo, hi, hz = _tbr_true_band()
    assert set(bands) == {(_TBR_SERVO, "position")}
    low, high, rate, unit = bands[(_TBR_SERVO, "position")]
    assert (low, high, unit) == (lo, hi, "deg") and rate == pytest.approx(hz)

    channel = TelemetryChannel(name="position", unit="deg")
    stated = learned_stated(manifest, "position", elbow, channel, "deg", bands=bands)
    assert stated is not None and stated.hz == pytest.approx(hz)
    from_sample = learned_stated(manifest, "position", elbow, channel, "deg")
    assert from_sample is not None and from_sample.hz == pytest.approx(2.0)
    envelope = await build_envelope(
        db,
        team.project_id,
        elbow,
        "position",
        config=PartConfig(telemetry=[channel]),
        definition=None,
        scene_joint=None,
        expected=None,
        baseline_run=manifest,
        envelopes=default_orchestration_config().envelopes,
        bands=bands,
    )
    assert envelope is not None and envelope.nominal is not None
    assert (envelope.nominal.lo, envelope.nominal.hi) == (lo, hi)
    assert envelope.expected_hz == pytest.approx(hz)
    assert envelope.bounds_source["nominal"] == "learned"


def test_band_of_samples_reads_p1_p99_and_the_rate_of_every_sample() -> None:
    values = tuple(float(n) for n in range(101))
    samples = ChannelSamples(
        values=values,
        first_at=_TBR_START,
        last_at=_TBR_START + timedelta(seconds=50),
        unit="A",
        mixed_units=False,
        truncated=False,
    )
    assert band_of_samples(samples) == (1.0, 99.0, 2.0, "A")
    same_time = ChannelSamples(values, _TBR_START, _TBR_START, None, False, False)
    assert band_of_samples(same_time) == (1.0, 99.0, None, None)
    assert band_of_samples(ChannelSamples(values, _TBR_START, _TBR_START, "A", True, False)) is None
    few = ChannelSamples(values[:5], _TBR_START, _TBR_START, "A", False, False)
    assert band_of_samples(few) is None
    assert band_of_samples(ChannelSamples((), None, None, None, False, False)) is None
