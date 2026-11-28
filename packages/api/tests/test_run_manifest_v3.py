"""SOLUSDEV-330 P4-02: the recording types and the version-3 run manifest (P4 spec sections
1.1 and 1.2; docs/api/bench-runs.md).

A new manifest writes `schema_version: 3` with the recording's keys empty; versions 1 and 2
still load and keep their version. Every recording type refuses an unknown key and each bound
it states; the largest write-up and the largest version-3 manifest the bounds allow both encode
under their size limits. No database.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, get_args

import pytest
from pydantic import BaseModel, ValidationError
from solus_api.graph.packet import TelemetryPacket
from solus_api.livebench.runs import recording_types
from solus_api.livebench.runs.models import (
    MAX_BYTES,
    RevisionSnapshot,
    RunFinding,
    RunManifest,
    RunSummary,
    SensorReference,
    encode_manifest,
    manifest_devices,
    parse_manifest,
)
from solus_api.livebench.runs.recording_types import (
    MAX_FINDING_CAUSES,
    MAX_OCCURRENCES,
    MAX_OVERVIEW_ROWS,
    MAX_RECORDING_DEVICES,
    MAX_REVISIONS,
    MAX_RUN_GAPS,
    MAX_SEGMENTS,
    OVERVIEW_BUCKETS_MAX,
    FindingOccurrence,
    OverviewRow,
    RecordingSegment,
    RunCause,
    RunRecording,
    RunRevision,
    RunWriteUp,
    SegmentGap,
    SensorSegment,
    StopReason,
    WriteUpBlocks,
    WriteUpLine,
)

_RM3_START = datetime(2026, 11, 19, 9, 0, tzinfo=UTC)
_RM3_LATER = _RM3_START + timedelta(seconds=30)
_RM3_ROBOT = uuid.UUID(int=0x5401)
_RM3_RUN = uuid.UUID(int=0x5402)
_RM3_DIGEST = "a" * 64
_RM3_NEW_KEYS = ("devices", "overview", "segments", "revisions")


def _rm3_segment(index: int = 0, **fields: Any) -> dict[str, Any]:
    return {
        "artifact_id": uuid.UUID(int=0x6000 + index),
        "index": index,
        "from_at": _RM3_START,
        "to_at": _RM3_LATER,
        "message_count": 10,
        "bytes": 1024,
        **fields,
    }


def _rm3_gap(**fields: Any) -> dict[str, Any]:
    return {"from_at": _RM3_START, "to_at": _RM3_LATER, "count": 3, **fields}


def _rm3_row(device: str = "usb:BOARD-0001", buckets: int = 4, **fields: Any) -> dict[str, Any]:
    return {
        "device_id": device,
        "signal": "q",
        "unit": "rad",
        "count": 40,
        "first_at": _RM3_START,
        "last_at": _RM3_LATER,
        "min": -1.0,
        "max": 1.0,
        "lo": [-1.0, None, *([0.5] * (buckets - 2))],
        "hi": [1.0, None, *([0.5] * (buckets - 2))],
        **fields,
    }


def _rm3_occurrence(**fields: Any) -> dict[str, Any]:
    return {"from_at": _RM3_START, "to_at": _RM3_LATER, **fields}


def _rm3_cause(**fields: Any) -> dict[str, Any]:
    return {"kind": "binding", "evidence_for": ["current at the limit"], **fields}


def _rm3_revision(**fields: Any) -> dict[str, Any]:
    stated = {"what": "firmware_build", "state": "recorded", "value": "abc123", **fields}
    return stated


def _rm3_line(**fields: Any) -> dict[str, Any]:
    return {"text": "The elbow stalled twice.", "fact_ids": ["f1"], **fields}


def _rm3_write_up(blocks: dict[str, Any] | None = None, **fields: Any) -> dict[str, Any]:
    return {
        "state": "written",
        "sol_mode": "expert",
        "generated_at": _RM3_LATER,
        "model_made": True,
        "plan_digest": _RM3_DIGEST,
        "blocks": blocks or {"what_happened": [_rm3_line()], "findings": []},
        **fields,
    }


def _rm3_finding(**fields: Any) -> dict[str, Any]:
    return {
        "finding_id": uuid.UUID(int=0x7001),
        "rule_id": "stall",
        "subjects": [],
        "severity": "warning",
        "count": 1,
        "first_seen": _RM3_START,
        "last_seen": _RM3_LATER,
        **fields,
    }


def _rm3_packet(device: str) -> TelemetryPacket:
    return TelemetryPacket(device_id=device, timestamp=_RM3_START, values={"q": 1.0})


def _rm3_sensor(device: str) -> SensorReference:
    return SensorReference(
        artifact_id=uuid.uuid4(), timestamp=_RM3_START, kind="camera", device_id=device
    )


def _rm3_stored(version: int) -> bytes:
    """A manifest as a build of `version` stored it."""
    stored = {
        "schema_version": version,
        "robot_id": str(_RM3_ROBOT),
        "started_at": _RM3_START.isoformat(),
        "packets": [_rm3_packet("arm/elbow").model_dump(mode="json")],
    }
    return json.dumps(stored).encode()


_RM3_VALID: tuple[tuple[type[BaseModel], dict[str, Any]], ...] = (
    (RecordingSegment, _rm3_segment()),
    (SegmentGap, _rm3_gap()),
    (RunRecording, {"mode": "full"}),
    (OverviewRow, _rm3_row()),
    (FindingOccurrence, _rm3_occurrence()),
    (RunCause, _rm3_cause()),
    (RunRevision, _rm3_revision()),
    (WriteUpLine, _rm3_line()),
    (WriteUpBlocks, {"what_happened": [], "findings": []}),
    (RunWriteUp, _rm3_write_up()),
    (
        SensorSegment,
        {"from_at": _RM3_START, "to_at": _RM3_LATER, "codec": "h264", "producer": "camera"},
    ),
)


def test_a_new_manifest_writes_version_3_with_every_new_key_empty() -> None:
    made = RunManifest(robot_id=_RM3_ROBOT, started_at=_RM3_START)

    dumped = made.model_dump(mode="json")

    assert dumped["schema_version"] == 3
    assert [dumped[key] for key in _RM3_NEW_KEYS] == [[], [], [], []]
    assert (dumped["overview_bucket_ms"], dumped["sample_cell_ms"]) == (0, 0)
    # the merge of SOLUSDEV-326 P8 added `routine` after them: null unless a routine filed the run
    assert list(dumped)[-7:] == [
        "devices",
        "overview_bucket_ms",
        "overview",
        "sample_cell_ms",
        "segments",
        "revisions",
        "routine",
    ]
    assert dumped["routine"] is None


@pytest.mark.parametrize("version", [1, 2])
def test_versions_1_and_2_load_and_keep_their_version(version: int) -> None:
    loaded = parse_manifest(_rm3_stored(version))

    assert loaded.schema_version == version
    assert json.loads(encode_manifest(loaded))["schema_version"] == version
    assert loaded.devices == [] and loaded.segments == []


def test_a_version_3_manifest_round_trips_its_recording_keys() -> None:
    made = RunManifest.model_validate(
        {
            "robot_id": str(_RM3_ROBOT),
            "started_at": _RM3_START,
            "devices": ["usb:BOARD-0001"],
            "overview_bucket_ms": 100,
            "overview": [_rm3_row()],
            "sample_cell_ms": 10,
            "segments": [_rm3_segment()],
            "revisions": [_rm3_revision()],
        }
    )

    assert parse_manifest(encode_manifest(made)) == made


@pytest.mark.parametrize(("model", "valid"), _RM3_VALID, ids=lambda value: str(value)[:24])
def test_each_recording_type_validates_and_refuses_an_extra_key(
    model: type[BaseModel], valid: dict[str, Any]
) -> None:
    model.model_validate(valid)

    with pytest.raises(ValidationError):
        model.model_validate({**valid, "extra": 1})


@pytest.mark.parametrize(
    ("model", "valid"),
    [
        (RecordingSegment, _rm3_segment()),
        (SegmentGap, _rm3_gap()),
        (FindingOccurrence, _rm3_occurrence()),
    ],
)
def test_a_span_that_ends_before_it_starts_is_refused(
    model: type[BaseModel], valid: dict[str, Any]
) -> None:
    model.model_validate({**valid, "to_at": _RM3_START})

    with pytest.raises(ValidationError, match="to_at"):
        model.model_validate({**valid, "to_at": _RM3_START - timedelta(milliseconds=1)})


def test_an_overview_row_needs_equal_bucket_lists_of_at_most_512() -> None:
    OverviewRow.model_validate(_rm3_row(buckets=OVERVIEW_BUCKETS_MAX))

    with pytest.raises(ValidationError, match="lo and hi"):
        OverviewRow.model_validate({**_rm3_row(buckets=4), "hi": [1.0, 2.0]})
    with pytest.raises(ValidationError):
        OverviewRow.model_validate(_rm3_row(buckets=OVERVIEW_BUCKETS_MAX + 1))


@pytest.mark.parametrize(
    "fields",
    [
        {"state": "recorded", "value": None},
        {"state": "recorded", "value": "abc", "reason": "no producer"},
        {"state": "unknown", "value": None},
        {"state": "unknown", "value": "abc", "reason": "no producer"},
        {"state": "not_applicable", "value": "abc"},
    ],
)
def test_a_revision_states_what_its_state_needs(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        RunRevision.model_validate(_rm3_revision(**fields))


@pytest.mark.parametrize(
    "fields",
    [
        {"state": "recorded", "value": "abc123"},
        {"state": "unknown", "value": None, "reason": "never synced"},
        {"state": "not_applicable", "value": None},
        {"state": "not_applicable", "value": None, "reason": "no CAD"},
    ],
)
def test_a_revision_of_each_state_validates(fields: dict[str, Any]) -> None:
    assert RunRevision.model_validate(_rm3_revision(**fields)).state == fields["state"]


def test_a_write_up_line_refuses_a_fact_id_that_is_not_a_fact() -> None:
    WriteUpLine.model_validate(_rm3_line(fact_ids=["f0", "f999"]))

    with pytest.raises(ValidationError):
        WriteUpLine.model_validate(_rm3_line(fact_ids=["g1"]))
    with pytest.raises(ValidationError):
        WriteUpLine.model_validate(_rm3_line(fact_ids=["f1000"]))


def test_a_recording_takes_1024_segments_and_64_gaps_and_no_more() -> None:
    segments = [_rm3_segment(index % MAX_SEGMENTS) for index in range(MAX_SEGMENTS + 1)]
    gaps = [_rm3_gap() for _ in range(MAX_RUN_GAPS + 1)]

    kept = RunRecording.model_validate(
        {"mode": "full", "segments": segments[:MAX_SEGMENTS], "gaps": gaps[:MAX_RUN_GAPS]}
    )

    assert (len(kept.segments), len(kept.gaps)) == (1024, 64)
    with pytest.raises(ValidationError):
        RunRecording.model_validate({"mode": "full", "segments": segments})
    with pytest.raises(ValidationError):
        RunRecording.model_validate({"mode": "full", "gaps": gaps})
    with pytest.raises(ValidationError):
        RecordingSegment.model_validate(_rm3_segment(MAX_SEGMENTS))


def test_a_recording_refuses_a_stop_reason_outside_the_four() -> None:
    # `interrupted`: a lost run's recording, closed after its API stopped (P4 review round 3)
    assert set(get_args(StopReason)) == {
        "session_cap",
        "segment_limit",
        "writer_failed",
        "interrupted",
    }
    with pytest.raises(ValidationError):
        RunRecording.model_validate({"mode": "full", "stop_reason": "signal_limit"})


def test_a_finding_takes_16_occurrences_and_8_causes_and_no_more() -> None:
    occurrences = [_rm3_occurrence() for _ in range(MAX_OCCURRENCES + 1)]
    causes = [_rm3_cause() for _ in range(MAX_FINDING_CAUSES + 1)]

    kept = RunFinding.model_validate(
        _rm3_finding(
            headline="Elbow stalled",
            occurrences=occurrences[:MAX_OCCURRENCES],
            causes=causes[:MAX_FINDING_CAUSES],
        )
    )

    assert (len(kept.occurrences), len(kept.causes)) == (16, 8)
    with pytest.raises(ValidationError):
        RunFinding.model_validate(_rm3_finding(occurrences=occurrences))
    with pytest.raises(ValidationError):
        RunFinding.model_validate(_rm3_finding(causes=causes))


def test_a_finding_stored_before_p4_loads_with_no_headline_occurrences_or_causes() -> None:
    loaded = RunFinding.model_validate(_rm3_finding())

    assert (loaded.headline, loaded.occurrences, loaded.causes) == (None, [], [])
    with pytest.raises(ValidationError):
        RunFinding.model_validate(_rm3_finding(headline="x" * 513))


def test_a_cause_text_is_at_most_240_characters() -> None:
    RunCause.model_validate(_rm3_cause(evidence_against=["x" * 240]))

    with pytest.raises(ValidationError):
        RunCause.model_validate(_rm3_cause(evidence_for=["x" * 241]))
    with pytest.raises(ValidationError):
        RunCause.model_validate(_rm3_cause(evidence_against=["x" * 241]))


def test_manifest_devices_reads_devices_when_set() -> None:
    made = RunManifest(
        robot_id=_RM3_ROBOT,
        started_at=_RM3_START,
        packets=[_rm3_packet("arm/elbow")],
        devices=["arm/wrist", "arm/elbow"],
    )

    assert manifest_devices(made) == ["arm/wrist", "arm/elbow"]


def test_manifest_devices_derives_the_packets_and_sensors_ids_in_first_seen_order() -> None:
    made = parse_manifest(_rm3_stored(2)).model_copy(
        update={
            "packets": [_rm3_packet(device) for device in ("arm/wrist", "arm/elbow", "arm/wrist")],
            "sensors": [_rm3_sensor("cam/0"), _rm3_sensor("arm/elbow"), _rm3_sensor("cam/1")],
        }
    )

    assert manifest_devices(made) == ["arm/wrist", "arm/elbow", "cam/0", "cam/1"]
    assert manifest_devices(RunManifest(robot_id=_RM3_ROBOT, started_at=_RM3_START)) == []


def test_a_summary_counts_recorded_packets_only_from_p4() -> None:
    stated = {
        "id": str(_RM3_RUN),
        "robot_id": str(_RM3_ROBOT),
        "name": "Sweep",
        "origin": "live",
        "status": "completed",
        "started_at": _RM3_START,
    }

    assert RunSummary.model_validate(stated).recorded_count is None
    assert (
        RunSummary.model_validate({**stated, "recorded_count": 840_000}).recorded_count == 840_000
    )
    with pytest.raises(ValidationError):
        RunSummary.model_validate({**stated, "recorded_count": -1})


def test_a_revision_snapshot_digest_is_64_hex_or_none() -> None:
    stated = {"entity_id": str(_RM3_ROBOT), "kind": "robot", "name": "Arm"}

    assert RevisionSnapshot.model_validate(stated).digest is None
    assert RevisionSnapshot.model_validate({**stated, "digest": _RM3_DIGEST}).digest == _RM3_DIGEST
    with pytest.raises(ValidationError):
        RevisionSnapshot.model_validate({**stated, "digest": "z" * 64})
    with pytest.raises(ValidationError):
        RevisionSnapshot.model_validate({**stated, "digest": "A" * 64})


def test_a_sensor_reference_reserves_a_segment() -> None:
    reference = _rm3_sensor("cam/0")

    assert reference.segment is None
    assert list(reference.model_dump())[-1] == "segment"


def _rm3_largest_line(number: int) -> dict[str, Any]:
    return {
        "text": "x" * 300,
        "fact_ids": [f"f{fact}" for fact in range(992, 1000)],
        "part_ids": [uuid.UUID(int=number * 16 + part) for part in range(16)],
        "finding_id": uuid.UUID(int=number),
        "from_ms": -(2**53 - 1),
        "to_ms": 2**53 - 1,
    }


def test_the_largest_write_up_the_bounds_allow_encodes_under_64_kib() -> None:
    sizes = {"what_happened": 8, "findings": 16, "comparison": 4, "what_changed": 8, "try_next": 6}
    blocks = {
        block: [_rm3_largest_line(index * 100 + n) for n in range(count)]
        for index, (block, count) in enumerate(sizes.items())
    }

    made = RunWriteUp.model_validate(_rm3_write_up(blocks, compared_with=_RM3_RUN))

    assert sum(sizes.values()) == 42
    assert len(made.model_dump_json()) < 64 * 1024
    with pytest.raises(ValidationError):
        WriteUpBlocks.model_validate({**blocks, "try_next": [_rm3_line()] * 7})


def test_a_write_up_refuses_more_than_its_size_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    """The field bounds keep a write-up under 64 KiB; the guard is checked with a lower one."""
    monkeypatch.setattr(recording_types, "_WRITE_UP_MAX_BYTES", 256)

    with pytest.raises(ValidationError, match="64 KiB"):
        RunWriteUp.model_validate(_rm3_write_up())


def test_a_write_up_refuses_a_digest_that_is_not_sha256_hex() -> None:
    with pytest.raises(ValidationError):
        RunWriteUp.model_validate(_rm3_write_up(plan_digest="a" * 63))
    with pytest.raises(ValidationError):
        RunWriteUp.model_validate(_rm3_write_up(version=2))


def test_the_largest_version_3_manifest_encodes_under_max_bytes() -> None:
    devices = [f"d{index}" for index in range(MAX_RECORDING_DEVICES)]
    made = RunManifest.model_validate(
        {
            "robot_id": str(_RM3_ROBOT),
            "started_at": _RM3_START,
            "devices": devices,
            "overview_bucket_ms": 100,
            "overview": [_rm3_row(f"d{n}", buckets=16) for n in range(MAX_OVERVIEW_ROWS)],
            "segments": [_rm3_segment(index) for index in range(MAX_SEGMENTS)],
            "revisions": [_rm3_revision() for _ in range(MAX_REVISIONS)],
        }
    )

    encoded = encode_manifest(made)

    assert len(encoded) < MAX_BYTES
    assert len(parse_manifest(encoded).overview) == 4096


def test_a_manifest_refuses_more_rows_than_its_recording_bounds() -> None:
    base = {"robot_id": str(_RM3_ROBOT), "started_at": _RM3_START}
    too_many: list[dict[str, Any]] = [
        {"devices": [f"d{index}" for index in range(MAX_RECORDING_DEVICES + 1)]},
        {"overview": [_rm3_row(f"d{n}", buckets=2) for n in range(MAX_OVERVIEW_ROWS + 1)]},
        {"segments": [_rm3_segment(index % MAX_SEGMENTS) for index in range(MAX_SEGMENTS + 1)]},
        {"revisions": [_rm3_revision() for _ in range(MAX_REVISIONS + 1)]},
        {"sample_cell_ms": 655_361},
        {"overview_bucket_ms": -1},
    ]

    for fields in too_many:
        with pytest.raises(ValidationError):
            RunManifest.model_validate({**base, **fields})
