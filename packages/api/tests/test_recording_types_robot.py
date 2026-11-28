"""SOLUSDEV-330 P10-19: `RunRecording.robot`, the pull of a robot computer's copy (P10 spec 1.12,
K14): its bounds and words, a recording without one dumped exactly as before, and the import
graph (`link_types` reads `recording_types`, never the other way)."""

from __future__ import annotations

import ast
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from solus_api.livebench.robot_link import link_types as lt
from solus_api.livebench.runs import recording_types as rt

_TRT_SRC = Path(rt.__file__).parent.parent
_TRT_AT = datetime(2026, 11, 24, 9, 0, tzinfo=UTC)
_TRT_STATES = ("waiting", "pulling", "converting", "filing", "done", "cancelled", "failed", "left",
               "deleted")  # fmt: skip
_TRT_REASONS = (
    "run_cap", "total_cap", "disk", "session_cap", "project_cap", "digest", "unreachable",
    "converter_failed", "cancelled",
)  # fmt: skip
#: the keys a recording of P4, P5 and P6 dumps (`sensor_devices` and `source` only when set)
_TRT_KEYS = {
    "mode", "segments", "gaps", "bytes", "written", "dropped", "stopped_at", "stop_reason",
    "overview_only_reason", "sensor_bytes", "sensor_dropped", "sensor_gaps", "sensor_stopped_at",
    "sensor_stop_reason",
}  # fmt: skip


def _trt_pull(**fields: Any) -> dict[str, Any]:
    return {
        "brain_id": str(uuid.uuid4()), "state": "pulling", "bytes_done": 10, "bytes_total": 20,
        "segments_done": 1, "segments_total": 2, "stopped_reason": None, "filled_ms": 0,
        "filled_gaps": 0, "updated_at": _TRT_AT.isoformat(), **fields,
    }  # fmt: skip


@pytest.mark.parametrize("state", _TRT_STATES)
def test_each_state_word_is_taken(state: str) -> None:
    assert rt.RobotPullOut.model_validate(_trt_pull(state=state)).state == state


def test_an_unknown_state_word_is_refused() -> None:
    with pytest.raises(ValidationError):
        rt.RobotPullOut.model_validate(_trt_pull(state="gone"))


def test_a_recording_stored_before_deleted_was_a_word_still_loads() -> None:
    """A run saved with its copy `left` (before R4 wrote `deleted`) reads back unchanged."""
    stored = {"mode": "full", "robot": _trt_pull(state="left")}
    got = rt.RunRecording.model_validate(json.loads(json.dumps(stored)))
    assert got.robot is not None and got.robot.state == "left"


@pytest.mark.parametrize("reason", _TRT_REASONS)
def test_each_stopped_reason_is_taken(reason: str) -> None:
    pull = rt.RobotPullOut.model_validate(_trt_pull(state="failed", stopped_reason=reason))
    assert pull.stopped_reason == reason


@pytest.mark.parametrize(
    "fields",
    [
        {"state": "lost"},
        {"stopped_reason": "over_budget"},
        {"segments_total": lt.ROBOT_SEGMENTS + 1},
        {"segments_done": lt.ROBOT_SEGMENTS + 1},
        {"filled_gaps": rt.ROBOT_FILLED_GAPS + 1},
        {"bytes_done": -1},
        {"filled_ms": -1},
        {"updated_at": "2026-11-24T09:00:00"},
        {"host": "robot.local"},
    ],
)
def test_a_pull_out_of_its_bounds_is_refused(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        rt.RobotPullOut.model_validate(_trt_pull(**fields))


def test_the_bounds_are_the_link_bounds() -> None:
    assert rt.ROBOT_FILLED_GAPS == 10_000
    assert lt.ROBOT_SEGMENTS == rt.MAX_SEGMENTS
    pull = rt.RobotPullOut.model_validate(
        _trt_pull(segments_total=lt.ROBOT_SEGMENTS, filled_gaps=rt.ROBOT_FILLED_GAPS)
    )
    assert (pull.segments_total, pull.filled_gaps) == (lt.ROBOT_SEGMENTS, rt.ROBOT_FILLED_GAPS)


def test_the_brain_may_be_null() -> None:
    assert rt.RobotPullOut.model_validate(_trt_pull(brain_id=None)).brain_id is None


def test_a_recording_without_a_robot_copy_dumps_exactly_as_before() -> None:
    recording = rt.RunRecording(mode="full", bytes=12, written=3)
    dumped = recording.model_dump(mode="json")
    assert recording.robot is None
    assert set(dumped) == _TRT_KEYS
    again = rt.RunRecording.model_validate(dumped).model_dump(mode="json")
    assert json.dumps(again, sort_keys=True) == json.dumps(dumped, sort_keys=True)


def test_a_robot_copy_dumps_every_field_and_reads_back() -> None:
    pull = _trt_pull(state="done", filled_ms=1000, filled_gaps=1)
    recording = rt.RunRecording.model_validate({"mode": "full", "robot": pull})
    dumped = recording.model_dump(mode="json")
    assert set(dumped) == _TRT_KEYS | {"robot"}
    assert set(dumped["robot"]) == set(pull)
    assert rt.RunRecording.model_validate(dumped) == recording


def test_the_rows_a_copy_counted_dump_read_back_and_are_bounded() -> None:
    marks = ["0123456789abcdef", "fedcba9876543210"]
    recording = rt.RunRecording.model_validate({"mode": "full", "robot_rows": marks})
    dumped = recording.model_dump(mode="json")
    assert set(dumped) == _TRT_KEYS | {"robot_rows"} and dumped["robot_rows"] == marks
    assert rt.RunRecording.model_validate(dumped) == recording
    with pytest.raises(ValidationError):
        rt.RunRecording.model_validate({"mode": "full", "robot_rows": ["/solus/lib/arm"]})
    too_many = [f"{n:016x}" for n in range(rt.MAX_OVERVIEW_ROWS + 1)]
    with pytest.raises(ValidationError):
        rt.RunRecording.model_validate({"mode": "full", "robot_rows": too_many})


def _trt_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
    return names


def test_link_types_reads_recording_types_and_never_the_other_way() -> None:
    link = _trt_imports(_TRT_SRC / "robot_link" / "link_types.py")
    types = _trt_imports(_TRT_SRC / "runs" / "recording_types.py")
    assert "solus_api.livebench.runs.recording_types" in link
    assert not [name for name in types if "robot_link" in name]
