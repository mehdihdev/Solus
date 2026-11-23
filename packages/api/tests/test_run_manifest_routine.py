"""manifest.routine: optional, bounded, round-trips; manifests recorded before it still load."""

import uuid

import pytest
from pydantic import ValidationError
from solus_api.livebench.runs.models import (
    RoutineRecord,
    RunManifest,
    encode_manifest,
    parse_manifest,
)
from test_run_analysis import manifest


def _record(**over: object) -> RoutineRecord:
    base: dict[str, object] = {
        "kind": "jog",
        "args": {"joint": "a", "delta": 0.1},
        "bounds": {"duration_s": 5},
        "torque_limit_fraction": 0.5,
        "approver_id": uuid.uuid4(),
        "confirmation_id": "c-1",
    }
    return RoutineRecord.model_validate({**base, **over})


def test_older_manifest_loads_without_a_routine() -> None:
    data = manifest().model_dump_json(exclude={"routine"}).encode()
    assert b'"routine"' not in data
    assert parse_manifest(data).routine is None


def test_routine_round_trips_with_sim_origin_and_end_reason() -> None:
    run = manifest()
    sim = uuid.uuid4()
    run.routine = _record(from_sim_run=sim, end_reason="duration")
    back = parse_manifest(encode_manifest(run))
    assert back.routine == run.routine
    assert back.routine and back.routine.from_sim_run == sim


@pytest.mark.parametrize(
    "over",
    [
        {"kind": "dance"},
        {"args": {str(i): i for i in range(65)}},
        {"bounds": {str(i): i for i in range(9)}},
        {"extra": 1},
        {"approver_id": "nope"},
        {"torque_limit_fraction": "x"},
    ],
)
def test_routine_rejects_malformed_records(over: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        _record(**over)


def test_routine_is_part_of_the_manifest_model() -> None:
    assert "routine" in RunManifest.model_fields


def test_an_imported_manifest_never_keeps_a_routine_record() -> None:
    """Security check: an approval record is written only by start_run, never by an import."""
    from solus_api.livebench.runs.snapshot import portable_manifest

    run = manifest()
    run.routine = _record()
    assert portable_manifest(run).routine is None
    assert run.routine is not None  # the caller's copy is untouched
