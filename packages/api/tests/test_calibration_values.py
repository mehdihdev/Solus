"""Saving a calibration keeps the Live Bench twin's two display keys (SOLUSDEV-330, after the
merge of SOLUSDEV-326; the owner approved the rule and its contract sentence on 2026-11-23).

`calibrated_config` rewrites a part's whole calibration from the values written to the motor.
The twin's joint zero and direction (`twin_zero`, `twin_direction`: docs/schemas/hardware-config.md,
"Joint zero") live in the same `calibration.values` map with their own provenance records, so a
recalibration silently deleted them. They are carried over unchanged, records included; every
other key and every other record under the calibration is still replaced. Pure: no database.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from solus_api.hardware.calibration_values import CALIBRATION_PATH, calibrated_config
from solus_api.hardware.config import (
    EntityHardwareConfig,
    FieldProvenance,
    PartCalibration,
    PartConfig,
    ProvenanceRecord,
)

_TCV_PART = uuid.UUID("11111111-1111-4111-8111-111111111111")
_TCV_JOINT: dict[str, Any] = {
    "mode": "degrees",
    "homing_offset": 12,
    "range_min": 100,
    "range_max": 3900,
    "full_turn": 4096,
}
_TCV_SOURCE = "solus:calibration/op-1"
_TCV_ZERO = f"{CALIBRATION_PATH}.values.twin_zero"
_TCV_DIRECTION = f"{CALIBRATION_PATH}.values.twin_direction"
_TCV_USER = ProvenanceRecord(by=FieldProvenance.USER)


def _tcv_config(values: dict[str, float | int], provenance: dict[str, ProvenanceRecord]) -> Any:
    calibration = PartCalibration(values=values, source="repo:old.json", owner="solus")
    return EntityHardwareConfig(
        entity_id=_TCV_PART,
        component=PartConfig(calibration=calibration),
        # a record at the calibration covers every value under it; the twin's own are deeper
        provenance={"component.lifecycle": _TCV_USER, CALIBRATION_PATH: _TCV_USER, **provenance},
    )


def _tcv_saved(config: Any) -> Any:
    saved = calibrated_config(config, _TCV_PART, _TCV_JOINT, _TCV_SOURCE)
    assert saved.component is not None and saved.component.calibration is not None
    return saved


def test_a_recalibration_keeps_the_twins_zero_and_direction_with_their_records() -> None:
    before = _tcv_config(
        {
            "homing_offset": 1,
            "range_min": 2,
            "range_max": 3,
            "twin_zero": 12.5,
            "twin_direction": -1,
        },
        {CALIBRATION_PATH: _TCV_USER, _TCV_ZERO: _TCV_USER, _TCV_DIRECTION: _TCV_USER},
    )

    saved = _tcv_saved(before)

    assert saved.component.calibration.values == {
        "homing_offset": 12,
        "range_min": 100,
        "range_max": 3900,
        "drive_mode": 0,
        "twin_zero": 12.5,
        "twin_direction": -1,
    }
    assert saved.provenance[_TCV_ZERO] == _TCV_USER
    assert saved.provenance[_TCV_DIRECTION] == _TCV_USER
    # the calibration's own record is the new save's, as before
    assert saved.provenance[CALIBRATION_PATH] == ProvenanceRecord(
        by=FieldProvenance.USER, source=_TCV_SOURCE
    )
    assert saved.component.calibration.source == _TCV_SOURCE
    assert saved.component.calibration.owner == "solus"


@pytest.mark.parametrize("key", ["twin_zero", "twin_direction"])
def test_one_twin_key_alone_is_kept_and_the_other_is_not_invented(key: str) -> None:
    other = "twin_direction" if key == "twin_zero" else "twin_zero"
    path = f"{CALIBRATION_PATH}.values.{key}"
    before = _tcv_config({"range_min": 2, key: 1}, {path: _TCV_USER})

    saved = _tcv_saved(before)

    assert saved.component.calibration.values[key] == 1
    assert other not in saved.component.calibration.values
    assert saved.provenance[path] == _TCV_USER
    assert f"{CALIBRATION_PATH}.values.{other}" not in saved.provenance


def test_every_other_value_and_record_under_the_calibration_is_still_replaced() -> None:
    stray = f"{CALIBRATION_PATH}.values.homing_offset"
    before = _tcv_config(
        {"homing_offset": 1, "range_min": 2, "range_max": 3, "drive_mode": 1, "legacy_gain": 7},
        {CALIBRATION_PATH: _TCV_USER, stray: _TCV_USER, f"{CALIBRATION_PATH}.mode": _TCV_USER},
    )

    saved = _tcv_saved(before)

    assert saved.component.calibration.values == {
        "homing_offset": 12,
        "range_min": 100,
        "range_max": 3900,
        "drive_mode": 0,
    }
    under = [path for path in saved.provenance if path.startswith(f"{CALIBRATION_PATH}.")]
    assert under == []
    assert saved.provenance["component.lifecycle"] == _TCV_USER


def test_a_twin_record_with_no_twin_value_is_dropped_with_the_rest() -> None:
    """A record whose value is gone names nothing: it goes like every other record below."""
    before = _tcv_config({"range_min": 2}, {_TCV_ZERO: _TCV_USER})

    saved = _tcv_saved(before)

    assert "twin_zero" not in saved.component.calibration.values
    assert _TCV_ZERO not in saved.provenance


def test_a_part_with_no_config_yet_gets_no_twin_key() -> None:
    saved = calibrated_config(None, _TCV_PART, _TCV_JOINT, _TCV_SOURCE)

    assert saved.component is not None and saved.component.calibration is not None
    assert set(saved.component.calibration.values) == {
        "homing_offset",
        "range_min",
        "range_max",
        "drive_mode",
    }


def test_the_config_passed_in_is_not_changed() -> None:
    before = _tcv_config({"range_min": 2, "twin_zero": 3.0}, {_TCV_ZERO: _TCV_USER})
    dumped = before.model_dump(mode="json")

    _tcv_saved(before)

    assert before.model_dump(mode="json") == dumped
