"""LeRobot calibration file codec (SOLUSDEV-326 P7-T4). LeRobot's `Robot._save_calibration` dumps
`dict[str, MotorCalibration]` with draccus json (indent 4); this writes and reads exactly that
shape. The file lives at `<HF_LEROBOT_CALIBRATION>/<robots|teleoperators>/<name>/<id>.json`.
The text is untrusted input: every limit is checked before a value is used."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any, Final

_KEYS: Final = ("id", "drive_mode", "homing_offset", "range_min", "range_max")
_KINDS: Final = ("robots", "teleoperators")
_MAX_BYTES: Final = 64 * 1024
_MAX_MOTORS: Final = 32
_MAX_ID: Final = 253
_MAX_OFFSET: Final = 2047
_MAX_TICK: Final = 4095
_UNSAFE: Final = re.compile(r"[^A-Za-z0-9_.-]")


def _integer(motor: str, key: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"Motor {motor}: {key} must be an integer.")
    return value


def _check_entry(motor: str, entry: object, seen_ids: set[int]) -> dict[str, int]:
    if not isinstance(entry, dict):
        raise ValueError(f"Motor {motor} must be a JSON object.")
    missing = [key for key in _KEYS if key not in entry]
    if missing:
        raise ValueError(f"Motor {motor} is missing {', '.join(missing)}.")
    unknown = sorted(set(entry) - set(_KEYS))
    if unknown:
        raise ValueError(f"Motor {motor} has unknown keys: {', '.join(unknown)}.")
    ints = {key: _integer(motor, key, entry[key]) for key in _KEYS}
    if ints["drive_mode"] != 0:
        raise ValueError("Solus does not support a reversed drive mode yet.")
    if not 1 <= ints["id"] <= _MAX_ID:
        raise ValueError(f"Motor {motor}: id must be within 1..{_MAX_ID}.")
    if ints["id"] in seen_ids:
        raise ValueError(f"Motor id {ints['id']} is repeated.")
    if abs(ints["homing_offset"]) > _MAX_OFFSET:
        raise ValueError(f"Motor {motor}: homing_offset must be within +-{_MAX_OFFSET}.")
    low, high = ints["range_min"], ints["range_max"]
    if not (0 <= low <= _MAX_TICK and 0 <= high <= _MAX_TICK):
        raise ValueError(f"Motor {motor}: the range must be within 0..{_MAX_TICK}.")
    if low >= high:
        raise ValueError(f"Motor {motor}: range_min must be below range_max.")
    seen_ids.add(ints["id"])
    return ints


class LerobotCalibrationFile:
    @staticmethod
    def parse(text: str) -> dict[str, dict[str, int]]:
        if len(text.encode()) > _MAX_BYTES:
            raise ValueError("The calibration file is over 64 KiB.")
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
            data = None
        if not isinstance(data, dict):
            raise ValueError("The calibration file is not a JSON object.")
        if len(data) > _MAX_MOTORS:
            raise ValueError(f"The calibration file names more than {_MAX_MOTORS} motors.")
        seen: set[int] = set()
        return {str(name): _check_entry(str(name), entry, seen) for name, entry in data.items()}

    @staticmethod
    def compose(values: Mapping[int, Mapping[str, Any]], motors: Sequence[tuple[str, int]]) -> str:
        """`motors` is (name, servo id) in the config's declaration order."""
        body: dict[str, dict[str, int]] = {}
        for name, servo_id in motors:
            got = values.get(servo_id)
            if got is None:
                raise ValueError(f"Motor {name} (id {servo_id}) has no calibration values.")
            body[name] = {
                "id": servo_id,
                "drive_mode": 0,
                "homing_offset": got["homing_offset"],
                "range_min": got["range_min"],
                "range_max": got["range_max"],
            }
        composed = json.dumps(body, indent=4)
        LerobotCalibrationFile.parse(composed)  # never write what we would refuse to read
        return composed

    @staticmethod
    def path_for(params: Mapping[str, Any], robot_name: str) -> str:
        """The suggested path from a parsed config's params; refused when they do not say which
        LeRobot class the config belongs to (the path would be a guess)."""
        name, kind = params.get("lerobot_name"), params.get("lerobot_kind")
        if not name or not kind:
            raise ValueError("This configuration does not say which LeRobot class it belongs to.")
        return LerobotCalibrationFile.suggested_path(str(kind), str(name), robot_name)

    @staticmethod
    def suggested_path(kind: str, lerobot_name: str, robot_name: str) -> str:
        if kind not in _KINDS:
            raise ValueError(f"The calibration kind must be one of: {', '.join(_KINDS)}.")

        def segment(name: str) -> str:
            return _UNSAFE.sub("_", name).lstrip(".") or "unnamed"

        return f"calibration/{kind}/{segment(lerobot_name)}/{segment(robot_name)}.json"
