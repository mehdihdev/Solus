"""SOLUSDEV-326 P7-T11: the pure parts of saving a calibration (no I/O, no database).

`checked_values` and `limit_words` judge the values Solus computed against the driver's rules;
`calibrated_config` is the part's next EntityHardwareConfig: `component.calibration` as
`{mode, values: {homing_offset, range_min, range_max, drive_mode: 0}, source, owner: "solus"}` with
ONE provenance record `{by: user, source}` at that path (every record under it is dropped), the rest
of the document untouched (docs/schemas/hardware-config.md, "Calibration and cameras"). The one
exception (SOLUSDEV-330, approved 2026-11-23): the Live Bench twin's two display keys in the same
`values` map, `twin_zero` and `twin_direction`, and their two records are carried over unchanged.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from solus_api.hardware.config import (
    CalibrationMode,
    EntityHardwareConfig,
    FieldProvenance,
    PartCalibration,
    PartConfig,
    ProvenanceRecord,
)

CALIBRATION_PATH: Final = "component.calibration"
VALUE_KEYS: Final = ("homing_offset", "range_min", "range_max", "full_turn")
_RULE_OF: Final = (
    ("homing_offset", "homing_offset"),
    ("range_min", "min_limit"),
    ("range_max", "max_limit"),
)
#: The twin's display keys (hardware-config.md, "Joint zero"): the person's own, never written to a
#: motor, so a new calibration keeps them.
KEPT_VALUE_KEYS: Final = ("twin_zero", "twin_direction")


def motor_ids(ids: Any) -> str:
    """Motor IDs as a person reads them: `1-6` when they run on, else a list."""
    ordered = sorted(ids)
    if len(ordered) > 1 and ordered == list(range(ordered[0], ordered[-1] + 1)):
        return f"{ordered[0]}-{ordered[-1]}"
    return ", ".join(str(i) for i in ordered)


def checked_values(raw: Mapping[str, Any]) -> dict[str, int]:
    """One motor's values as plain ints (KeyError or ValueError when any is missing or odd)."""
    values = {key: raw[key] for key in VALUE_KEYS}
    if any(isinstance(v, bool) or not isinstance(v, int) for v in values.values()):
        raise ValueError("not integers")
    return values


def limit_words(rules: Mapping[str, Any], motor: str, values: Mapping[str, int]) -> str | None:
    """The driver's bound a value breaks, in words naming the motor; None when all hold."""
    for key, field in _RULE_OF:
        rule = rules.get(field)
        if rule is None:
            return "Solus cannot write this driver's calibration."
        low, high, value = rule.get("low"), rule.get("high"), values[key]
        if low is not None and value < low:
            return f"{motor}: {field} cannot be below {low}; {value} is too low."
        if high is not None and value > high:
            return f"{motor}: {field} cannot be above {high}; {value} is too high."
    if values["range_min"] >= values["range_max"]:
        return f"{motor}: range_min must be below range_max."
    return None


def calibrated_config(
    current: EntityHardwareConfig | None, entity_id: Any, joint: Mapping[str, Any], source: str
) -> EntityHardwareConfig:
    """`current` (or an empty config of `entity_id`) with the joint's verified values saved."""
    config = current or EntityHardwareConfig(entity_id=entity_id)
    mode = CalibrationMode(joint["mode"]) if joint["mode"] else None
    held = config.component.calibration if config.component else None
    kept = {key: held.values[key] for key in KEPT_VALUE_KEYS if held and key in held.values}
    values = {key: joint[key] for key in VALUE_KEYS[:3]} | {"drive_mode": 0} | kept
    calibration = PartCalibration(mode=mode, values=values, source=source, owner="solus")
    kept_paths = {f"{CALIBRATION_PATH}.values.{key}" for key in kept}
    records = {
        path: record
        for path, record in config.provenance.items()
        if path in kept_paths
        or (path != CALIBRATION_PATH and not path.startswith(f"{CALIBRATION_PATH}."))
    }
    records[CALIBRATION_PATH] = ProvenanceRecord(by=FieldProvenance.USER, source=source)
    if config.component is None:
        records["component.lifecycle"] = ProvenanceRecord(by=FieldProvenance.USER)
    component = (config.component or PartConfig()).model_copy(update={"calibration": calibration})
    draft = config.model_copy(update={"component": component, "provenance": records})
    return EntityHardwareConfig.model_validate(draft.model_dump(mode="json"))
