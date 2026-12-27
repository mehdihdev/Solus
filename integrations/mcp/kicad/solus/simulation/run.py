"""One simulation from start to finish: the circuit, an engine, and a verdict for each check."""

import math
from bisect import bisect_left
from collections.abc import Sequence
from typing import Any

from solus.simulation import engines
from solus.simulation.bench import Bench, Check, Signal, stated
from solus.simulation.circuit import GROUND, Circuit, Vector, build_circuit
from solus.simulation.copper import copper_networks
from solus.simulation.measure import measure, passes
from solus.simulation.netlist import Netlist

TIMEOUT_S = 20.0
TRACE_POINTS = 300
MAX_TRACES = 8
MAX_LISTED = 24
MAX_CONDITIONS = 100
ENGINE_NAMES = {"ltspice": "LTspice", "ngspice": "ngspice (KiCad)"}
LEAVES_OUT = (
    "temperature, part tolerances, trace inductance and coupling, capacitor ESR and bias "
    "derating, and what an IC does beyond the current it was given"
)

PASS, FAIL, NOT_SIMULATED = "pass", "fail", "not_simulated"
#: Live 2026-12-23: a bare "never completes" was read as a missing result, and the part was kept.
UNFINISHED_EDGE = (
    "the line never finishes this edge: it is too slow to get there before the signal turns back, "
    "or nothing drives it. This is a failure, not a missing result; on an open-drain line a "
    "smaller pull-up or less capacitance speeds the rise"
)


def _unit(kind: str) -> str:
    return "s" if kind.endswith("_time") else "A" if kind.startswith("current") else "V"


def _wave(waves: engines.Waves, vector: Vector) -> Sequence[float]:
    return [0.0] * len(waves.time) if vector[1] == GROUND else waves.vectors[vector]


def _at(waves: engines.Waves, wave: Sequence[float], moment: float) -> float:
    after = min(max(bisect_left(waves.time, moment), 1), len(waves.time) - 1)
    begin, end = waves.time[after - 1], waves.time[after]
    share = min(1.0, max(0.0, (moment - begin) / (end - begin))) if end > begin else 1.0
    return wave[after - 1] + share * (wave[after] - wave[after - 1])


def _heading_for(circuit: Circuit, signal: Signal, waves: engines.Waves, vector: Vector) -> float:
    """The level a driven line settles towards while its signal is high, whether or not it gets
    there: three samples of the last high half, continued as the exponential they lie on."""
    period = 1 / signal.freq_hz
    cycles = max(math.floor((circuit.bench.stop_s - signal.start_s) / period - 0.5), 0)
    falls = signal.start_s + (cycles + 0.5) * period
    wave = _wave(waves, vector)
    early, middle, late = (_at(waves, wave, falls - part * period) for part in (0.25, 0.125, 0.0))
    before, after = middle - early, late - middle
    if after <= 1e-3 * abs(late):
        return late
    return late + after * after / (before - after) if before > after else math.inf


def _full_level(
    circuit: Circuit, check: Check, vector: Vector, waves: engines.Waves
) -> float | None:
    """The released level of a signal's line: what an edge has to climb to. A line that never gets
    there must fail, so the level is not the edges' own peak."""
    found = circuit.signal_on(check.name) if check.measure in ("rise_time", "fall_time") else None
    if found is None:
        return None
    signal, driven_here = found
    if signal.kind == "open_drain":
        first = bisect_left(waves.time, signal.start_s)
        return _wave(waves, vector)[max(first - 1, 0)]
    return signal.high_v if driven_here else _heading_for(circuit, signal, waves, vector)


def _checks(circuit: Circuit, waves: engines.Waves | None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for check in circuit.bench.checks:
        row: dict[str, Any] = {
            "name": check.name,
            "status": NOT_SIMULATED,
            "measure": check.measure,
            **circuit.subject(check),
        }
        limits = {"min": check.minimum, "max": check.maximum}
        row |= {"unit": _unit(check.measure), **{k: v for k, v in limits.items() if v is not None}}
        reason = circuit.blocked(check.name)
        if reason is None and waves is not None:
            vector = circuit.vectors[check.name]
            full = _full_level(circuit, check, vector, waves)
            value = measure(check, waves.time, _wave(waves, vector), full)
            row["value"] = None if value is None else float(f"{value:.4g}")
            row["status"] = PASS if passes(check, value) else FAIL
            if value is None:
                row["why"] = UNFINISHED_EDGE
        elif reason is not None:
            row["why"] = reason
        rows.append(row)
    return rows


def _trace(circuit: Circuit, waves: engines.Waves) -> dict[str, Any]:
    """The checked waveforms, thinned: each bucket keeps its lowest and highest sample, so a spike
    between two points still shows."""
    chosen: dict[Vector, str] = {}
    for check in circuit.bench.checks:
        if circuit.blocked(check.name) is None:
            chosen.setdefault(circuit.vectors[check.name], str(check.at or check.through))
    for label, vector in circuit.signals.items():
        chosen.setdefault(vector, label)
    # A fast signal over a slow ramp is a solid block: show the start of the signal instead.
    begin, end = 0.0, circuit.bench.stop_s
    for signal in circuit.bench.signals:
        if (end - signal.start_s) * signal.freq_hz > 6:
            begin = max(signal.start_s - 0.5 / signal.freq_hz, 0.0)
            end = signal.start_s + 6 / signal.freq_hz
    first = max(bisect_left(waves.time, begin) - 1, 0)
    last = min(bisect_left(waves.time, end) + 1, len(waves.time))
    size = max(1, -(-(last - first) * 2 // TRACE_POINTS))
    series = []
    for vector, label in list(chosen.items())[:MAX_TRACES]:
        # A current is drawn as its checks read it: its size, whichever way it flows.
        wave = _wave(waves, vector) if vector[0] == "v" else [abs(a) for a in _wave(waves, vector)]
        points: list[list[float]] = []
        for start in range(first, last, size):
            bucket = range(start, min(start + size, last))
            ends = {min(bucket, key=wave.__getitem__), max(bucket, key=wave.__getitem__)}
            points += [
                [float(f"{waves.time[i]:.6g}"), float(f"{wave[i]:.4g}")] for i in sorted(ends)
            ]
        named = [c.name for c in circuit.bench.checks if circuit.vectors.get(c.name) == vector]
        unit = "V" if vector[0] == "v" else "A"
        series.append({"label": label, "unit": unit, "checks": named, "points": points})
    return {"from_s": begin, "to_s": end, "series": series}


def _run(
    circuit: Circuit, order: Sequence[str], timeout: float
) -> tuple[str | None, engines.Waves | None, list[str]]:
    vectors = sorted(
        v for v in {*circuit.vectors.values(), *circuit.signals.values()} if v[1] != GROUND
    )
    failures: list[str] = []
    for engine in order:
        try:
            return (
                engine,
                engines.run_deck(engine, circuit.deck(engine), vectors, timeout),
                failures,
            )
        except engines.EngineError as failed:
            failures.append(f"{ENGINE_NAMES[engine]}: {failed}")
    return None, None, failures


def _bounded(lines: list[str]) -> list[str]:
    """Every assumption, or the first ones and how many more there are."""
    if len(lines) <= MAX_CONDITIONS:
        return lines
    kept = lines[: MAX_CONDITIONS - 1]
    return [*kept, f"and {len(lines) - len(kept)} more assumptions, not listed here"]


def simulate(
    netlist: Netlist,
    bench: Bench,
    board: bytes | None,
    *,
    order: Sequence[str] | None = None,
    timeout: float = TIMEOUT_S,
    include_trace: bool = False,
) -> dict[str, Any]:
    circuit = build_circuit(netlist, bench, None if board is None else copper_networks(board))
    answerable = any(circuit.blocked(check.name) is None for check in bench.checks)
    chosen = engines.installed() if order is None else order
    engine, waves, failures = _run(circuit, chosen, timeout) if answerable else (None, None, [])
    checks = _checks(circuit, waves)
    states = {row["status"] for row in checks}
    status = next((state for state in (FAIL, NOT_SIMULATED) if state in states), PASS)
    result: dict[str, Any] = {
        "status": status,
        "engine": engine,
        "scope": "schematic" if board is None else "schematic and board copper",
        "checks": checks,
        "not_simulated": circuit.not_simulated[:MAX_LISTED],
        "waiting_for": circuit.waiting_for[:MAX_LISTED],
        "unrouted_nets": circuit.unrouted_nets[:MAX_LISTED],
        "leaves_out": LEAVES_OUT,
    }
    if answerable and engine is None:
        result["reason"] = "; ".join(failures) or "no simulator found: install KiCad or LTspice"
    elif failures:
        result["fell_back"] = "; ".join(failures)
    if include_trace:
        result["conditions"] = _bounded(stated(bench))
    if include_trace and waves is not None:
        result["trace"] = _trace(circuit, waves)
    return result
