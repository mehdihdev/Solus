"""SOLUSDEV-330 P4-SEC1: the recording spool is private.

The spool directory defaults to a per-user name (under the bench data root when one is set), is
made 0700 and checked before a run's writer starts: a symlink, or a directory another user owns,
is refused and the run records the overview only; one we own with wider bits is narrowed. A
closed segment is read back without following a link and only when it is a regular file we own;
anything else is a dropped segment, counted as a gap, never uploaded.
"""

from __future__ import annotations

import asyncio
import logging
import os
import stat
import tempfile
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.graph.packet import TelemetryPacket
from solus_api.graph.telemetry import IngestedPacket
from solus_api.livebench.runs.capture import Capture, RunCaptureManager
from solus_api.livebench.runs.models import RunManifest
from solus_api.livebench.runs.recording_types import RecordingSegment
from solus_api.livebench.runs.recording_writer import (
    SegmentClosed,
    SegmentWriter,
    SpoolRefusedError,
    claim_spool,
    default_spool_dir,
    read_segment,
    sweep_spool,
)
from solus_api.livebench.runs.run_recorder import RunRecorder
from solus_api.models import Artifact
from solus_api.services.artifacts import RECORDING_TOOL
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_run_subject import _project_of, _rs_summary, _saved

_TRSP_START = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
_TRSP_DEVICE = "usb:SPOOL-0001"
_TRSP_RECORDER_LOGGER = "solus_api.livebench.runs.run_recorder"
_TRSP_SECRET = b"the API user's private file"


def _trsp_item(at: datetime) -> IngestedPacket:
    packet = TelemetryPacket(
        device_id=_TRSP_DEVICE, timestamp=at, values={"position": 1.0}, units={}
    )
    return IngestedPacket(uuid.uuid4(), uuid.uuid4(), packet, None, uuid.uuid4(), None)


async def _trsp_never(closed: SegmentClosed) -> RecordingSegment | None:
    raise AssertionError(f"segment {closed.index} must not be uploaded")


def _trsp_recorder(
    spool: Path, upload: Callable[[SegmentClosed], Any] = _trsp_never
) -> RunRecorder:
    return RunRecorder(
        run_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        mode="full",
        spool_dir=spool,
        upload=upload,
        loop=asyncio.get_running_loop(),
    )


def _trsp_writer(spool: Path) -> SegmentWriter:
    return SegmentWriter(spool, uuid.uuid4(), on_closed=lambda _c: None, on_dropped=lambda *_: None)


def _trsp_other_user(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every directory and file on disk look owned by another user."""
    real = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: real + 1)


def _trsp_linked_spool(tmp_path: Path) -> tuple[Path, Path]:
    """A spool path that is a symlink to a directory of ours: (the link, its target)."""
    target = tmp_path / "elsewhere"
    target.mkdir(mode=0o700)
    link = tmp_path / "spool"
    link.symlink_to(target, target_is_directory=True)
    return link, target


# ── the default directory ───────────────────────────────────────────────────────────────────


def test_the_default_name_carries_the_uid() -> None:
    expected = Path(tempfile.gettempdir()) / f"solus-bench-spool-{os.getuid()}"

    assert default_spool_dir(None, None) == expected
    assert default_spool_dir(None, "") == expected


def test_the_default_lands_under_the_data_root_and_a_setting_wins(tmp_path: Path) -> None:
    assert default_spool_dir(None, str(tmp_path)) == tmp_path / "recording-spool"
    assert default_spool_dir(tmp_path / "set", str(tmp_path)) == tmp_path / "set"


async def test_the_manager_spools_under_the_data_root_when_one_is_set(
    app: FastAPI, tmp_path: Path
) -> None:
    state = app.state
    under_root = RunCaptureManager(
        state.sessionmaker, state.artifact_store, state.bench_sessions, data_root=str(tmp_path)
    )
    plain = RunCaptureManager(state.sessionmaker, state.artifact_store, state.bench_sessions)

    assert under_root.spool_dir == tmp_path / "recording-spool"
    assert plain.spool_dir == default_spool_dir(None, None)
    assert str(os.getuid()) in plain.spool_dir.name


# ── the directory's check ───────────────────────────────────────────────────────────────────


def test_a_missing_spool_is_made_0700(tmp_path: Path) -> None:
    spool = tmp_path / "a" / "spool"

    claim_spool(spool)

    assert stat.S_IMODE(spool.lstat().st_mode) == 0o700


def test_a_spool_we_own_with_wider_bits_is_narrowed_to_0700(tmp_path: Path) -> None:
    spool = tmp_path / "spool"
    spool.mkdir()
    spool.chmod(0o777)

    writer = _trsp_writer(spool)
    writer.close()

    assert stat.S_IMODE(spool.lstat().st_mode) == 0o700


def test_a_symlink_at_the_spool_path_is_refused(tmp_path: Path) -> None:
    link, target = _trsp_linked_spool(tmp_path)

    with pytest.raises(SpoolRefusedError):
        claim_spool(link)
    with pytest.raises(SpoolRefusedError):
        _trsp_writer(link)

    assert list(target.iterdir()) == []


def test_a_file_at_the_spool_path_is_refused(tmp_path: Path) -> None:
    spool = tmp_path / "spool"
    spool.write_bytes(b"not a directory")

    with pytest.raises(OSError):
        claim_spool(spool)


def test_a_spool_another_user_owns_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spool = tmp_path / "spool"
    spool.mkdir(mode=0o700)
    _trsp_other_user(monkeypatch)

    with pytest.raises(SpoolRefusedError):
        claim_spool(spool)


async def test_a_symlinked_spool_records_the_overview_only_and_writes_nothing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    link, target = _trsp_linked_spool(tmp_path)

    with caplog.at_level(logging.ERROR, logger=_TRSP_RECORDER_LOGGER):
        recorder = _trsp_recorder(link)
    recorder.put(_trsp_item(_TRSP_START))
    recorder.put(_trsp_item(_TRSP_START + timedelta(milliseconds=10)))
    recording = await recorder.finish()

    assert recorder.totals is None
    assert recording.mode == "overview_only" and recording.segments == []
    assert recording.dropped == 2 and len(recording.gaps) == 1
    assert list(target.iterdir()) == []
    refused = [r.getMessage() for r in caplog.records if r.name == _TRSP_RECORDER_LOGGER]
    assert any("run spool unavailable" in line and "SpoolRefusedError" in line for line in refused)
    assert str(target) not in caplog.text


async def test_a_spool_another_user_owns_records_the_overview_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spool = tmp_path / "spool"
    spool.mkdir(mode=0o700)
    _trsp_other_user(monkeypatch)

    recorder = _trsp_recorder(spool)
    recorder.put(_trsp_item(_TRSP_START))
    recording = await recorder.finish()

    assert recording.mode == "overview_only" and recording.dropped == 1
    assert list(spool.iterdir()) == []


def test_the_sweep_never_follows_a_symlinked_spool(tmp_path: Path) -> None:
    link, target = _trsp_linked_spool(tmp_path)
    leftover = target / f"{uuid.uuid4()}-00000.mcap"
    leftover.write_bytes(b"x")

    assert sweep_spool(link, keep=set()) == 0
    assert leftover.exists()


def test_the_sweep_of_a_missing_spool_makes_nothing(tmp_path: Path) -> None:
    assert sweep_spool(tmp_path / "absent", keep=set()) == 0
    assert not (tmp_path / "absent").exists()


# ── the read-back ───────────────────────────────────────────────────────────────────────────


def test_a_segment_we_own_is_read_back(tmp_path: Path) -> None:
    segment = tmp_path / "segment.mcap"
    segment.write_bytes(b"segment bytes")

    assert read_segment(segment) == b"segment bytes"


def test_a_symlinked_segment_is_not_followed(tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_bytes(_TRSP_SECRET)
    segment = tmp_path / "segment.mcap"
    segment.symlink_to(secret)

    with pytest.raises(OSError):
        read_segment(segment)


def test_a_segment_that_is_not_a_regular_file_is_refused(tmp_path: Path) -> None:
    segment = tmp_path / "segment.mcap"
    segment.mkdir()

    with pytest.raises(SpoolRefusedError):
        read_segment(segment)


def test_a_segment_another_user_owns_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    segment = tmp_path / "segment.mcap"
    segment.write_bytes(b"segment bytes")
    _trsp_other_user(monkeypatch)

    with pytest.raises(SpoolRefusedError):
        read_segment(segment)


async def _trsp_recording_rows(db: AsyncSession) -> int:
    count = await db.scalar(
        select(func.count()).select_from(Artifact).where(Artifact.source_tool == RECORDING_TOOL)
    )
    return int(count or 0)


async def test_a_closed_segment_swapped_for_a_symlink_is_dropped_never_uploaded(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    engine: AsyncEngine,
    alice_headers: dict[str, str],
    tmp_path: Path,
) -> None:
    project, alice = await _project_of(client, alice_headers)
    info = _rs_summary(status="running", origin="live")
    await _saved(db, app, project, alice, info, final=False)
    manifest = RunManifest(robot_id=info.robot_id, started_at=info.started_at)
    capture = Capture(project, alice, info, manifest, 100, recording_mode="full")
    manager = RunCaptureManager(
        async_sessionmaker(engine, expire_on_commit=False),
        app.state.artifact_store,
        app.state.bench_sessions,
    )
    secret = tmp_path / "secret.txt"
    secret.write_bytes(_TRSP_SECRET)
    spool = tmp_path / "spool"

    async def swapped(closed: SegmentClosed) -> RecordingSegment | None:
        closed.path.unlink()
        closed.path.symlink_to(secret)
        return await manager._upload(capture, closed)

    capture.recorder = _trsp_recorder(spool, partial(swapped))
    for n in range(3):
        capture.recorder.put(_trsp_item(info.started_at + timedelta(seconds=n)))
    recording = await capture.recorder.finish()

    assert recording.segments == [] and recording.written == 0
    assert recording.dropped == 3 and len(recording.gaps) == 1
    assert recording.gaps[0].count == 3
    assert await _trsp_recording_rows(db) == 0
    assert secret.read_bytes() == _TRSP_SECRET
    assert list(spool.iterdir()) == []  # the link is removed, its target is not
