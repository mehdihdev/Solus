"""One number out of a waveform, for one check. Pure: samples in, value out."""

from bisect import bisect_left, bisect_right
from collections.abc import Sequence

from solus.simulation.bench import CURRENT_MEASURES, Check

LOW_LEVEL, HIGH_LEVEL = 0.3, 0.7


def _crossing(time: Sequence[float], wave: Sequence[float], index: int, level: float) -> float:
    """When the line between samples `index - 1` and `index` crosses `level`."""
    before, after = wave[index - 1], wave[index]
    if after == before:
        return time[index]
    share = (level - before) / (after - before)
    return time[index - 1] + share * (time[index] - time[index - 1])


def _edge_time(
    time: Sequence[float], wave: Sequence[float], full: float, rising: bool
) -> float | None:
    """The slowest 30 % to 70 % edge (or back), or None when any edge never finishes. An edge the
    window cuts off at its end is not judged."""
    # A falling edge is a rising one of the same wave upside down.
    shape = wave if rising else [full - sample for sample in wave]
    low, high = LOW_LEVEL * full, HIGH_LEVEL * full
    worst: float | None = None
    started: float | None = None
    for index in range(1, len(shape)):
        before, now = shape[index - 1], shape[index]
        if before < low <= now:
            started = _crossing(time, shape, index, low)
        if before < high <= now and started is not None:
            took = _crossing(time, shape, index, high) - started
            worst = took if worst is None else max(worst, took)
            started = None
        elif before >= low > now and started is not None:
            return None  # fell back before it got there
    return worst


def measure(
    check: Check, time: Sequence[float], wave: Sequence[float], full: float | None = None
) -> float | None:
    """The check's value in SI units, or None when the waveform never does what it asks about.
    `full` is the level an edge is judged against, the wave's own maximum when unstated."""
    start, stop = bisect_left(time, check.from_s), bisect_right(time, check.to_s)
    times, window = time[start:stop], wave[start:stop]
    if len(window) < 2:
        return None
    if check.measure in CURRENT_MEASURES:
        window = [abs(sample) for sample in window]
    kind = check.measure.removeprefix("voltage_").removeprefix("current_")
    if kind in ("rise_time", "fall_time"):
        level = full if full is not None else max(window)
        return _edge_time(times, window, level, kind == "rise_time") if level > 0 else None
    if kind == "min":
        return min(window)
    if kind == "max":
        return max(window)
    if kind == "ripple":
        return max(window) - min(window)
    return window[-1]


def passes(check: Check, value: float | None) -> bool:
    if value is None:
        return False
    above = check.minimum is None or value >= check.minimum
    return above and (check.maximum is None or value <= check.maximum)
