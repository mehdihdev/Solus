"""SOLUSDEV-326 P7 — the names the servo-bus tools, their cards and their callers share."""

from __future__ import annotations

from contextvars import ContextVar
from typing import Final

BUS_WRITE: Final = "hardware.bus_write"
RUN_GUIDED: Final = "hardware.run_guided"
GUIDED_STEP: Final = "hardware.guided_step"
RUN_ROUTINE: Final = "hardware.run_routine"
ROUTINE_RUNNING: Final = "hardware.routine_running"
SAVE_CALIBRATION: Final = "hardware.save_calibration"
CALIBRATION_FILE: Final = "hardware.calibration_file"
STOP_LABEL: Final = "Stop"

#: The id of the confirmation row being decided, bound by the decide route around the approve
#: path's preview and invoke: a card that records which approval started it reads it here.
DECIDING_CONFIRMATION: Final[ContextVar[str | None]] = ContextVar(
    "deciding_confirmation_id", default=None
)
