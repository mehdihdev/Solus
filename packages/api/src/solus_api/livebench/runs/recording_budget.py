"""SOLUSDEV-330 P5: the session cap one run's writers share (P5 spec 1.6, ruling 1, decision 21).

One budget a run: the telemetry `SegmentWriter` and every `VideoSegmentWriter` add the bytes of
each segment they close, and ask whether the cap is reached with their open file counted, so at
the session cap video and the full rate stop together. Each writer runs on its own thread: every
read and write holds one lock. A writer counts only its own open file, so every open file of the
run (the telemetry segment and one per camera, up to nine) can pass the cap by its own open part.
"""

from __future__ import annotations

import threading

from solus_api.livebench.runs.recording_types import SESSION_RECORDING_CAP


def _rb_counted(n: int, what: str) -> int:
    """`n` when it is a count of bytes; a negative one is refused."""
    if n < 0:
        raise ValueError(f"a recording budget's {what} cannot be negative")
    return n


class RecordingBudget:
    """The bytes a run's closed segments hold, against one cap. Thread-safe."""

    def __init__(self, cap: int = SESSION_RECORDING_CAP) -> None:
        self._cap = _rb_counted(cap, "cap")
        self._used = 0
        self._lock = threading.Lock()

    @property
    def cap(self) -> int:
        return self._cap

    @property
    def used(self) -> int:
        with self._lock:
            return self._used

    def add(self, n: int) -> None:
        """Count `n` more bytes of closed segments (`n >= 0`)."""
        counted = _rb_counted(n, "bytes")
        with self._lock:
            self._used += counted

    def reached(self, open_bytes: int = 0) -> bool:
        """Whether the closed segments and `open_bytes` of an open file meet the cap."""
        with self._lock:
            return self._used + open_bytes >= self._cap
