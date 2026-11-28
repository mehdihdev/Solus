"""SOLUSDEV-330 fix lane X5: a video segment's filing keeps its bytes when its COMMIT is in doubt,
as a full-rate telemetry segment's does (`test_run_recorder_in_doubt`).

A failure or a cancel before the COMMIT (the explicit flush included) drops the stored bytes;
any failure or cancel while the COMMIT is in flight keeps them, with one fixed-word warning
carrying the run, the stream and the index. A failed filing still answers None.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from solus_api.graph.read_scope import system_view
from solus_api.livebench.runs import run_video_filing
from solus_api.livebench.runs.run_recorder import RunRecorder
from solus_api.livebench.runs.video_segment_writer import VideoSegmentClosed
from solus_api.services.artifacts import RUN_SENSOR_TOOL
from test_run_recorder_in_doubt import (
    _TX5_DATA,
    _TX5_WAIT,
    Patch,
    _tx5_applied_then_lost,
    _tx5_flush_fails,
    _tx5_held,
    _tx5_not_applied,
    _tx5_recorder,
    _tx5_warnings,
    _Tx5Rig,
)
from test_run_recorder_in_doubt import _tx5_rig as _tx5_rig

_TX5V_LOGGER = run_video_filing.__name__
_TX5V_STREAM = uuid.UUID(int=0x5)


def _tx5v_closed(rig: _Tx5Rig, spool: Path) -> VideoSegmentClosed:
    start = rig.capture.info.started_at
    return VideoSegmentClosed(
        path=spool / "never-read.mp4",
        index=0,
        stream_id=_TX5V_STREAM,
        device_id="usb:BENCH-FIXTURE-CAMERA-0005",
        from_at=start,
        to_at=start + timedelta(seconds=1),
        frame_count=1,
        bytes=len(_TX5_DATA),
        codec="avc1.42E01F",
        width=640,
        height=360,
    )


def _tx5v_line(rig: _Tx5Rig, what: str, error: str = "", *, kept: bool = True) -> str:
    """A line of the filing; a line that says the bytes were kept names them (`artifact=`), with
    the one key the spy store saw put."""
    at = f"run={rig.capture.info.id} stream={_TX5V_STREAM} index=0"
    named = f" artifact={rig.spy.puts[0]}" if kept else ""
    return f"run video segment {what}: {at}{named} error={error}"


async def _tx5v_file(
    rig: _Tx5Rig, spool: Path, monkeypatch: pytest.MonkeyPatch, patch: Patch
) -> tuple[RunRecorder, Any]:
    """File one video segment through `file_video` on a session `patch` doubles."""
    recorder = _tx5_recorder(rig.capture, spool)
    with system_view():
        async with rig.maker() as session:
            patch(session, monkeypatch)
            answer = await recorder.file_video(
                session, rig.spy, rig.alice, _tx5v_closed(rig, spool), _TX5_DATA
            )
    return recorder, answer


async def test_a_video_commit_that_applied_then_lost_its_connection_keeps_the_bytes(
    _tx5_rig: _Tx5Rig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=_TX5V_LOGGER)

    recorder, answer = await _tx5v_file(_tx5_rig, tmp_path, monkeypatch, _tx5_applied_then_lost)

    assert answer is None and recorder.sensors() == []  # a failed filing, as before
    (key,) = _tx5_rig.spy.puts
    assert _tx5_rig.spy.deleted == [] and await _tx5_rig.stored(key)
    artifact = await _tx5_rig.artifact(key)
    assert artifact is not None and artifact.source_tool == RUN_SENSOR_TOOL
    stated = await _tx5_rig.recording()
    assert stated is not None and stated["sensor_bytes"] == len(_TX5_DATA)
    assert _tx5_warnings(caplog, _TX5V_LOGGER) == [
        _tx5v_line(_tx5_rig, "commit in doubt, bytes kept", "OperationalError")
    ]


async def test_a_video_commit_that_raised_without_applying_keeps_the_bytes_in_doubt(
    _tx5_rig: _Tx5Rig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=_TX5V_LOGGER)

    _, answer = await _tx5v_file(_tx5_rig, tmp_path, monkeypatch, _tx5_not_applied)

    assert answer is None
    (key,) = _tx5_rig.spy.puts
    assert _tx5_rig.spy.deleted == [] and await _tx5_rig.stored(key)
    assert await _tx5_rig.artifact(key) is None and await _tx5_rig.recording() is None
    assert _tx5_warnings(caplog, _TX5V_LOGGER) == [
        _tx5v_line(_tx5_rig, "commit in doubt, bytes kept", "OperationalError")
    ]


async def test_a_video_flush_that_fails_before_the_commit_drops_the_bytes(
    _tx5_rig: _Tx5Rig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=_TX5V_LOGGER)

    _, answer = await _tx5v_file(_tx5_rig, tmp_path, monkeypatch, _tx5_flush_fails)

    assert answer is None
    (key,) = _tx5_rig.spy.puts
    assert _tx5_rig.spy.deleted == [key] and not await _tx5_rig.stored(key)
    assert await _tx5_rig.artifact(key) is None and await _tx5_rig.recording() is None
    assert _tx5_warnings(caplog, _TX5V_LOGGER) == []


async def _tx5v_cancel_at(
    rig: _Tx5Rig, spool: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """File one video segment, cancel it once its `step` is entered, see the cancel come out."""
    recorder = _tx5_recorder(rig.capture, spool)
    with system_view():
        async with rig.maker() as session, _tx5_held(session, monkeypatch, step) as entered:
            filing = asyncio.create_task(
                recorder.file_video(
                    session, rig.spy, rig.alice, _tx5v_closed(rig, spool), _TX5_DATA
                )
            )
            try:
                await asyncio.wait_for(entered.wait(), timeout=_TX5_WAIT)
            finally:
                filing.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(filing, timeout=_TX5_WAIT)


async def test_a_video_cancel_during_the_flush_drops_the_bytes(
    _tx5_rig: _Tx5Rig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=_TX5V_LOGGER)

    await _tx5v_cancel_at(_tx5_rig, tmp_path, monkeypatch, "flush")

    (key,) = _tx5_rig.spy.puts
    assert _tx5_rig.spy.deleted == [key] and not await _tx5_rig.stored(key)
    assert _tx5_warnings(caplog, _TX5V_LOGGER) == [
        _tx5v_line(_tx5_rig, "filing cancelled", kept=False)
    ]


async def test_a_video_cancel_during_the_commit_keeps_the_bytes(
    _tx5_rig: _Tx5Rig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=_TX5V_LOGGER)

    await _tx5v_cancel_at(_tx5_rig, tmp_path, monkeypatch, "commit")

    (key,) = _tx5_rig.spy.puts
    assert _tx5_rig.spy.deleted == [] and await _tx5_rig.stored(key)
    assert _tx5_warnings(caplog, _TX5V_LOGGER) == [_tx5v_line(_tx5_rig, "commit cancelled")]
