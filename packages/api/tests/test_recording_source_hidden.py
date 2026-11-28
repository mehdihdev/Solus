"""SOLUSDEV-330 P6-02: the file a converted recording came from is stored in the record's
`recording` and answered by no run read (P6 spec 1.4, 1.15). A recording with a source dumps it
and loads it back; one without has exactly the keys it had before P6; `recording_seen` answers no
source to any reader, the recorder included; and the run detail of a run whose record holds a
source answers the keys it answers for a P5 run."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from httpx import AsyncClient
from solus_api.livebench.recordings.import_types import RecordingSource
from solus_api.livebench.runs.recording_types import RunRecording
from solus_api.livebench.runs.run_visibility import VideoSight, recording_seen
from sqlalchemy.ext.asyncio import AsyncSession
from test_run_capture_v3 import _tcv_record, _tcv_start
from test_run_recording_service import _RrsRig
from test_run_recording_service import rig as rig

#: the keys a run's `recording` has had since P5, in the run detail, for every viewer
_TRSH_KEYS = {
    "mode", "segments", "gaps", "bytes", "written", "dropped", "stopped_at", "stop_reason",
    "overview_only_reason", "sensor_bytes", "sensor_dropped", "sensor_gaps",
    "sensor_stopped_at", "sensor_stop_reason",
}  # fmt: skip
#: a P5 recording's dump, byte for byte
_TRSH_P5_DUMP = (
    '{"mode":"full","segments":[],"gaps":[],"bytes":2048,"written":7,"dropped":0,'
    '"stopped_at":null,"stop_reason":null,"overview_only_reason":null,"sensor_bytes":0,'
    '"sensor_dropped":0,"sensor_gaps":[],"sensor_stopped_at":null,"sensor_stop_reason":null}'
)
_TRSH_MARK = "trsh_unmapped_topic"


def _trsh_source() -> RecordingSource:
    return RecordingSource.model_validate(
        {
            "file_name": "bench run.mcap",
            "format": "mcap",
            "bytes": 4096,
            "duration_ms": 12_000,
            "channels": [
                {
                    "device_id": f"/{_TRSH_MARK}",
                    "topic": f"/{_TRSH_MARK}",
                    "type": "pkg/msg/Thing",
                    "kind": "raw",
                    "count": 3,
                    "rate_hz": 1.5,
                    "first_at": datetime(2026, 11, 22, 9, 0, tzinfo=UTC),
                    "last_at": datetime(2026, 11, 22, 9, 0, 2, tzinfo=UTC),
                    "reason": "no_definition",
                },
            ],
            "judged": "done",
            "robot_hint": uuid.uuid4(),
            "robot_hint_overlap": 2,
        }
    )


def _trsh_p5() -> RunRecording:
    return RunRecording(mode="full", bytes=2048, written=7)


def test_a_recording_with_a_source_dumps_it_and_loads_it_back() -> None:
    recording = _trsh_p5().model_copy(update={"source": _trsh_source()})
    dumped = recording.model_dump(mode="json")
    assert dumped["source"]["channels"][0]["topic"] == f"/{_TRSH_MARK}"
    assert RunRecording.model_validate(dumped) == recording
    assert RunRecording.model_validate_json(recording.model_dump_json()) == recording


def test_a_recording_without_a_source_dumps_what_it_dumped_before() -> None:
    recording = _trsh_p5()
    assert recording.source is None
    assert "source" not in recording.model_dump(mode="json")
    assert recording.model_dump_json() == _TRSH_P5_DUMP
    assert set(recording.model_dump(mode="json")) == _TRSH_KEYS


def test_no_reader_reads_the_source() -> None:
    recording = _trsh_p5().model_copy(update={"source": _trsh_source()})
    sights: list[VideoSight | bool] = [
        True, False, VideoSight(True), VideoSight(False), VideoSight(False, frozenset({"/c"})),
    ]  # fmt: skip
    for sight in sights:
        seen = recording_seen(recording, sight)
        assert seen is not None and seen.source is None
        assert "source" not in seen.model_dump(mode="json")
    assert recording.source is not None  # a copy: the stored one keeps it


async def _trsh_detail(client: AsyncClient, url: str, headers: dict[str, str]) -> dict[str, Any]:
    answer = await client.get(url, headers=headers)
    assert answer.status_code == 200, answer.text
    recording: dict[str, Any] = answer.json()["data"]["recording"]
    return recording


async def test_the_run_detail_of_a_run_with_a_source_answers_a_p5_runs_keys(
    rig: _RrsRig,
    db: AsyncSession,
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    run, _ = await _tcv_start(rig, db)
    await rig.captures.stop(run.id)
    url = rig.team.url("bench", "runs", str(run.id))
    before = await _trsh_detail(client, url, alice_headers)
    assert set(before) == _TRSH_KEYS

    record = await _tcv_record(db, run.id)
    stored = {**record.attrs["recording"], "source": _trsh_source().model_dump(mode="json")}
    record.attrs = {**record.attrs, "recording": stored}
    await db.commit()

    assert RunRecording.model_validate((await _tcv_record(db, run.id)).attrs["recording"]).source
    for headers in (alice_headers, bob_headers):
        after = await _trsh_detail(client, url, headers)
        assert set(after) == _TRSH_KEYS
        listed = await client.get(rig.team.url("bench", "runs"), headers=headers)
        assert listed.status_code == 200 and _TRSH_MARK not in listed.text
        assert _TRSH_MARK not in (await client.get(url, headers=headers)).text
    assert await _trsh_detail(client, url, alice_headers) == before
