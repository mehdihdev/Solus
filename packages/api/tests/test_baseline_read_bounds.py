"""SOLUSDEV-330 P4-SEC2: a baseline's read is bounded (P4 spec 3, P4-SEC2; docs/api/bench-runs.md,
"Baseline").

`plan_baseline` asks the reader only for each part's first `MAX_MEASURED_CHANNELS` channels by
name (the ones a part keeps); the window evaluator's baseline bands are read only for the
channels a part's config can bind to an envelope quantity; and `samples_of_channels` keeps one
sample budget across every channel it collects (`SAMPLES_READ_MAX`, 32 channels of a 10-minute
100 Hz session): past it the samples are marked truncated, and the bands still come from what
was read, saying so.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import timedelta

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.graph import kinds
from solus_api.graph.packet import TelemetryPacket
from solus_api.livebench.findings.measured_bands import MAX_MEASURED_CHANNELS
from solus_api.livebench.runs import run_signal_reader
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.baseline_setting import BaselinePlan, plan_baseline
from solus_api.livebench.runs.models import RunManifest, RunSummary
from solus_api.livebench.runs.recording_types import OverviewRow
from solus_api.livebench.runs.run_signal_reader import (
    SAMPLES_READ_MAX,
    ManifestSignalReader,
    RecordedRunReader,
    part_overview_keys,
)
from solus_api.livebench.runs.run_signal_types import ChannelSamples, RunSignalReader
from solus_api.models import GraphEntity
from sqlalchemy.ext.asyncio import AsyncSession
from test_baseline_setting import (
    _BLS_START,
    _bls_entity,
    _bls_part_subject,
    _bls_recorded,
    _bls_team,
    _bls_values,
    _BlsChannels,
    _BlsTeam,
)
from test_recorded_run_reader import _TrdFetch

_TBB_BOARD = "usb:L"


class _TbbAsked(ManifestSignalReader):
    """The sample's reader, keeping the keys of every `samples_of_channels`."""

    def __init__(self) -> None:
        self.asked: list[list[tuple[str, str]]] = []

    async def samples_of_channels(
        self,
        entity: GraphEntity,
        manifest: RunManifest,
        keys: Sequence[tuple[str, str]],
        *,
        limit: int = 200_000,
    ) -> dict[tuple[str, str], ChannelSamples]:
        self.asked.append(list(keys))
        return await super().samples_of_channels(entity, manifest, keys, limit=limit)


async def _tbb_plan(
    db: AsyncSession, app: FastAPI, team: _BlsTeam, reader: RunSignalReader, run_id: uuid.UUID
) -> BaselinePlan:
    return await plan_baseline(
        db,
        reader,
        app.state.artifact_store,
        team.project,
        team.user.id,
        run_id,
        None,
        ttl_seconds=app.state.settings.artifact_ttl_seconds,
    )


def _tbb_full(count: int) -> list[TelemetryPacket]:
    """`count` packets of the board 100 ms apart, each carrying channels `a` and `b`."""
    return [
        TelemetryPacket(
            device_id=_TBB_BOARD,
            timestamp=_BLS_START + timedelta(milliseconds=100 * n),
            values={"a": float(n), "b": float(-n)},
            units={"a": "V", "b": "V"},
        )
        for n in range(count)
    ]


async def _tbb_recorded(
    db: AsyncSession, app: FastAPI, team: _BlsTeam, part: uuid.UUID, fetch: _TrdFetch
) -> uuid.UUID:
    """A finished run of the part whose 100 packets sit in one segment `fetch` holds, with a
    sample of one packet in ten."""
    full = _tbb_full(100)
    row = fetch.hold(full)
    subject = _bls_part_subject(part)
    manifest = RunManifest.model_validate(
        {
            "subject": subject.model_dump(mode="json"),
            "started_at": _BLS_START,
            "parts": [{"entity_id": str(part), "name": "board", "device_id": _TBB_BOARD}],
            "packets": [packet.model_dump() for packet in full[::10]],
            "devices": [_TBB_BOARD],
            "sample_cell_ms": 1000,
            "segments": [row.model_dump()],
        }
    )
    info = RunSummary(
        id=uuid.uuid4(),
        subject=subject,
        name="budget sweep",
        origin="live",
        status="completed",
        started_at=_BLS_START,
        ended_at=_BLS_START + timedelta(seconds=10),
    )
    record = run_store.new_record(team.project, info, team.user.id, real=True)
    db.add(record)
    await db.flush()
    await run_store.save(
        db, app.state.artifact_store, record, info, manifest, team.user.id, final=True
    )
    return info.id


def test_the_sample_budget_holds_thirty_two_channels_of_ten_minutes_at_100_hz() -> None:
    assert SAMPLES_READ_MAX == 32 * 10 * 60 * 100


async def test_a_baseline_of_a_part_with_forty_channels_asks_for_thirty_two(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    team = await _bls_team(client, db, alice_headers)
    part = await _bls_entity(db, team.project, "lone board", kinds.PART)
    names = [f"c{index:02d}" for index in range(40)]
    channels: _BlsChannels = {name: (["V"], _bls_values(20)) for name in reversed(names)}
    info = await _bls_recorded(
        db, app, team, _bls_part_subject(part.id), {part.id: (_TBB_BOARD, channels)}
    )
    reader = _TbbAsked()

    plan = await _tbb_plan(db, app, team, reader, info.id)

    assert reader.asked == [[(_TBB_BOARD, name) for name in names[:MAX_MEASURED_CHANNELS]]]
    assert list(plan.parts[0].bands) == names[:MAX_MEASURED_CHANNELS]


async def test_a_session_past_the_sample_budget_is_truncated_and_still_yields_bands(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two channels of 100 samples each under a budget of 150: each keeps 75, both are marked
    truncated, and the plan's bands are read from those 75 and say so."""
    monkeypatch.setattr(run_signal_reader, "SAMPLES_READ_MAX", 150)
    team = await _bls_team(client, db, alice_headers)
    part = await _bls_entity(db, team.project, "lone board", kinds.PART)
    fetch = _TrdFetch()
    run_id = await _tbb_recorded(db, app, team, part.id, fetch)
    reader: RunSignalReader = RecordedRunReader(fetch)

    plan = await _tbb_plan(db, app, team, reader, run_id)

    bands = plan.parts[0].bands
    assert sorted(bands) == ["a", "b"]
    assert {(band.n, band.truncated) for band in bands.values()} == {(75, True)}


async def test_a_read_under_the_budget_is_whole_and_not_truncated(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    team = await _bls_team(client, db, alice_headers)
    part = await _bls_entity(db, team.project, "lone board", kinds.PART)
    fetch = _TrdFetch()
    run_id = await _tbb_recorded(db, app, team, part.id, fetch)

    plan = await _tbb_plan(db, app, team, RecordedRunReader(fetch), run_id)

    bands = plan.parts[0].bands
    assert {(band.n, band.truncated) for band in bands.values()} == {(100, False)}


def _tbb_row(device: str, signal: str) -> OverviewRow:
    return OverviewRow(
        device_id=device,
        signal=signal,
        count=2,
        first_at=_BLS_START,
        last_at=_BLS_START + timedelta(seconds=1),
        min=0.0,
        max=1.0,
        lo=[0.0],
        hi=[1.0],
    )


def test_part_overview_keys_are_only_the_part_channels_named_for_a_quantity() -> None:
    """The evaluator's baseline bands are read for channels an envelope quantity can bind (the
    name, or its last dotted segment, is one of the quantities); a debug counter, and a board no
    part is, are never read."""
    part = uuid.uuid4()
    signals = ["position", "motor.current", "debug_counter", "x.temperature", "current_draw"]
    rows = [_tbb_row(_TBB_BOARD, signal) for signal in signals]
    manifest = RunManifest.model_validate(
        {
            "subject": {"kind": "part", "root_id": str(part), "part_ids": [str(part)]},
            "started_at": _BLS_START,
            "parts": [{"entity_id": str(part), "name": "board", "device_id": _TBB_BOARD}],
            "devices": [_TBB_BOARD, "BOARD-0001"],
            "overview_bucket_ms": 1000,
            "overview": [
                *(row.model_dump() for row in rows),
                _tbb_row("BOARD-0001", "position").model_dump(),
            ],
        }
    )

    assert part_overview_keys(manifest) == [
        (_TBB_BOARD, "position"),
        (_TBB_BOARD, "motor.current"),
        (_TBB_BOARD, "x.temperature"),
    ]
