"""The test bench SOL sends: a closed, bounded description, never SPICE (ADR-048 item 3).

`BENCH_SCHEMA` is what the model reads; `parse_bench` is what decides. A refusal names the field
and a fixed reason, and never repeats what the field held.
"""

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, NoReturn

from solus.development.models import DevelopmentError
from solus.simulation.models import DEVICES, REGULATOR, RESISTANCE
from solus.simulation.values import parse_value

MAX_ENTRIES = 24
MAX_TEXT = 160
MAX_STOP_S = 1.0
#: The time step is a fiftieth of the fastest signal's cycle, and a run takes at most this many.
STEPS_PER_CYCLE = 50
MAX_STEPS = 200_000
#: An edge check shrinks the step to a twentieth of its limit where MAX_STEPS allows, and is refused
#: past a fifth: a coarser step would misread the edge itself.
EDGE_STEPS_PER_LIMIT = 20
FEWEST_EDGE_STEPS = 5

_PREFIXES = ((1e6, "M"), (1e3, "k"), (1.0, ""), (1e-3, "m"), (1e-6, "µ"), (1e-9, "n"), (1e-12, "p"))

VOLTAGE_MEASURES = (
    "voltage_min",
    "voltage_max",
    "voltage_final",
    "ripple",
    "rise_time",
    "fall_time",
)
CURRENT_MEASURES = ("current_max", "current_final")
MODELS = (*DEVICES, REGULATOR, RESISTANCE)


@dataclass(frozen=True)
class Place:
    """A net by name, or one pin of a part."""

    net: str | None = None
    reference: str | None = None
    pin: str | None = None

    def __str__(self) -> str:
        return self.net if self.net is not None else f"{self.reference}.{self.pin}"


@dataclass(frozen=True)
class Supply:
    at: Place
    volts: float
    ramp_s: float
    source_ohm: float


@dataclass(frozen=True)
class Load:
    at: Place
    amps: float
    steps: tuple[tuple[float, float], ...]


@dataclass(frozen=True)
class Signal:
    at: Place
    kind: str
    freq_hz: float
    high_v: float
    source_ohm: float
    edge_s: float
    start_s: float


@dataclass(frozen=True)
class PartModel:
    reference: str
    model: str
    pins: dict[str, str]
    numbers: dict[str, float]


@dataclass(frozen=True)
class Check:
    name: str
    measure: str
    at: Place | None
    through: str | None
    minimum: float | None
    maximum: float | None
    from_s: float
    to_s: float


@dataclass(frozen=True)
class Bench:
    ground_net: str
    supplies: tuple[Supply, ...]
    loads: tuple[Load, ...]
    signals: tuple[Signal, ...]
    capacitance: tuple[tuple[Place, float], ...]
    parts: tuple[PartModel, ...]
    high_impedance: tuple[str, ...]
    values: dict[str, str]
    stop_s: float
    checks: tuple[Check, ...]
    step_s: float


def _scaled(value: float, unit: str) -> str:
    """3e-10 F as `300 pF`: four significant digits, the prefix that leaves 1 to 999."""
    for scale, prefix in _PREFIXES:
        if abs(value) >= scale:
            return f"{value / scale:.4g} {prefix}{unit}"
    return f"{value:.4g} {unit}"


def stated(bench: Bench) -> list[str]:
    """What the bench assumes, one plain line each: a verdict holds only under these."""
    lines = [
        f"{_scaled(supply.volts, 'V')} supply at {supply.at}, up in {_scaled(supply.ramp_s, 's')} "
        f"through {_scaled(supply.source_ohm, 'Ω')}"
        for supply in bench.supplies
    ]
    lines += [_stated_load(load) for load in bench.loads]
    lines += [_stated_signal(signal) for signal in bench.signals]
    lines += [f"{_scaled(farads, 'F')} at {place}" for place, farads in bench.capacitance]
    lines += [f"{part.reference} modelled as a {part.model}" for part in bench.parts]
    lines += [f"{reference} taken as drawing no current" for reference in bench.high_impedance]
    return lines


def _stated_load(load: Load) -> str:
    steps = [f", {_scaled(amps, 'A')} from {_scaled(at, 's')}" for at, amps in load.steps]
    return f"{_scaled(load.amps, 'A')} load at {load.at}{''.join(steps)}"


def _stated_signal(signal: Signal) -> str:
    swing = f"0 to {_scaled(signal.high_v, 'V')}, " if signal.kind == "push_pull" else ""
    return (
        f"{signal.kind.replace('_', '-')} signal at {signal.at}, {swing}"
        f"{_scaled(signal.freq_hz, 'Hz')}, {_scaled(signal.source_ohm, 'Ω')} driver"
    )


def _refuse(path: str, why: str) -> NoReturn:
    raise DevelopmentError(f"invalid_bench: {path} {why}")


def _object(raw: Any, path: str, allowed: set[str], required: set[str]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        _refuse(path, "must be an object")
    if not set(raw) <= allowed:
        _refuse(path, f"takes only: {', '.join(sorted(allowed))}")
    if not required <= set(raw):
        _refuse(path, f"needs: {', '.join(sorted(required))}")
    return raw


def _list(raw: dict[str, Any], name: str, read: Callable[[Any, str], Any]) -> tuple[Any, ...]:
    items = raw.get(name, [])
    if not isinstance(items, list) or len(items) > MAX_ENTRIES:
        _refuse(name, f"must be a list of at most {MAX_ENTRIES}")
    return tuple(read(item, f"{name}[{index}]") for index, item in enumerate(items))


def _number(raw: Any, path: str, low: float, high: float) -> float:
    if isinstance(raw, bool) or not isinstance(raw, int | float) or not math.isfinite(raw):
        _refuse(path, "must be a finite number")
    if not low <= raw <= high:
        _refuse(path, f"must be {low:g} to {high:g}")
    return float(raw)


def _optional(
    raw: dict[str, Any], key: str, path: str, default: float, low: float, high: float
) -> float:
    return _number(raw[key], f"{path}.{key}", low, high) if key in raw else default


def _text(raw: Any, path: str) -> str:
    if not isinstance(raw, str) or not raw or len(raw) > MAX_TEXT or not raw.isprintable():
        _refuse(path, f"must be printable text of 1 to {MAX_TEXT} characters")
    return raw


def _choice(raw: Any, path: str, allowed: tuple[str, ...]) -> str:
    if not isinstance(raw, str) or raw not in allowed:
        _refuse(path, f"must be one of: {', '.join(allowed)}")
    return raw


def _place(raw: Any, path: str) -> Place:
    if isinstance(raw, str):
        return Place(net=_text(raw, path))
    keys = {"reference", "pin"}
    if not isinstance(raw, dict) or set(raw) != keys:
        _refuse(path, 'must be a net name or {"reference", "pin"}')
    return Place(
        reference=_text(raw["reference"], f"{path}.reference"),
        pin=_text(raw["pin"], f"{path}.pin"),
    )


def _supply(raw: Any, path: str, ramp: float) -> Supply:
    item = _object(raw, path, {"at", "volts", "ramp_s", "source_ohm"}, {"at", "volts"})
    return Supply(
        _place(item["at"], f"{path}.at"),
        _number(item["volts"], f"{path}.volts", -100, 100),
        _optional(item, "ramp_s", path, ramp, 1e-6, 0.1),
        _optional(item, "source_ohm", path, 0.05, 1e-3, 1e4),
    )


def _load(raw: Any, path: str) -> Load:
    item = _object(raw, path, {"at", "amps", "steps"}, {"at", "amps"})
    steps: list[tuple[float, float]] = []
    listed = item.get("steps", [])
    if not isinstance(listed, list) or len(listed) > MAX_ENTRIES:
        _refuse(f"{path}.steps", f"must be a list of at most {MAX_ENTRIES}")
    for index, entry in enumerate(listed):
        where = f"{path}.steps[{index}]"
        step = _object(entry, where, {"at_s", "amps"}, {"at_s", "amps"})
        at = _number(step["at_s"], f"{where}.at_s", 1e-6, MAX_STOP_S)
        if steps and at <= steps[-1][0] + 2e-6:
            _refuse(f"{where}.at_s", "must be at least 2 us after the step before it")
        steps.append((at, _number(step["amps"], f"{where}.amps", 0, 100)))
    return Load(
        _place(item["at"], f"{path}.at"),
        _number(item["amps"], f"{path}.amps", 0, 100),
        tuple(steps),
    )


def _part(raw: Any, path: str) -> PartModel:
    numbers = {"volts", "dropout_v", "quiescent_a", "ohms"}
    item = _object(raw, path, {"reference", "model", "pins", *numbers}, {"reference", "model"})
    model = _choice(item["model"], f"{path}.model", MODELS)
    pins = item.get("pins", {})
    if not isinstance(pins, dict) or len(pins) > 4:
        _refuse(f"{path}.pins", "must map each terminal to a pin number")
    if model == REGULATOR and ("volts" not in item or set(pins) != {"in", "out", "gnd"}):
        _refuse(path, 'a regulator needs volts and pins {"in", "out", "gnd"}')
    if model == RESISTANCE and "ohms" not in item:
        _refuse(path, "a resistance needs ohms")
    return PartModel(
        _text(item["reference"], f"{path}.reference"),
        model,
        {_text(key, f"{path}.pins"): _text(pin, f"{path}.pins") for key, pin in pins.items()},
        {
            "volts": _optional(item, "volts", path, 0, 0, 100),
            "dropout_v": _optional(item, "dropout_v", path, 0.3, 0, 10),
            "quiescent_a": _optional(item, "quiescent_a", path, 0, 0, 1),
            "ohms": _optional(item, "ohms", path, 0, 1e-3, 1e9),
        },
    )


def _values(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict) or len(raw) > MAX_ENTRIES:
        _refuse("values", f"must map at most {MAX_ENTRIES} references to values")
    result: dict[str, str] = {}
    for reference, value in raw.items():
        name = _text(reference, "values")
        kind = name[:1]
        # Only the shape of a reference is echoed, never arbitrary text.
        path = f"values.{name}" if name.isalnum() and len(name) <= 12 else "values"
        if kind not in ("R", "C", "L") or not isinstance(value, str):
            _refuse(path, "must be the value of a resistor, capacitor or inductor")
        if parse_value(kind, value) is None:
            _refuse(path, "is not a value like 4.7k, 100nF or 2.2uH")
        result[name] = value
    return result


def _limits(item: dict[str, Any], path: str) -> tuple[float | None, float | None]:
    low = _number(item["min"], f"{path}.min", -1e9, 1e9) if "min" in item else None
    high = _number(item["max"], f"{path}.max", -1e9, 1e9) if "max" in item else None
    if low is None and high is None:
        _refuse(path, "needs min or max: a check states its limit")
    if low is not None and high is not None and low > high:
        _refuse(path, "has min above max")
    return low, high


def _check(raw: Any, path: str, settled: float, stop: float) -> Check:
    allowed = {"name", "measure", "at", "through", "min", "max", "from_s", "to_s"}
    item = _object(raw, path, allowed, {"name", "measure"})
    measures = (*VOLTAGE_MEASURES, *CURRENT_MEASURES)
    measure = _choice(item["measure"], f"{path}.measure", measures)
    current = measure in CURRENT_MEASURES
    wanted, other = ("through", "at") if current else ("at", "through")
    if wanted not in item or other in item:
        _refuse(path, f"{measure} takes {wanted}, not {other}")
    low, high = _limits(item, path)
    # A maximum or a final value may look at power-up; the others wait for the rails to settle.
    start = 0.0 if measure in ("voltage_max", "current_max") else settled
    begin = _optional(item, "from_s", path, start, 0, stop)
    end = _optional(item, "to_s", path, stop, 0, stop)
    if begin >= end:
        _refuse(path, "has from_s at or after to_s")
    return Check(
        _text(item["name"], f"{path}.name"),
        measure,
        None if current else _place(item["at"], f"{path}.at"),
        _text(item["through"], f"{path}.through") if current else None,
        low,
        high,
        begin,
        end,
    )


def _signals(raw: dict[str, Any], settled: float, highest: float) -> tuple[Signal, ...]:
    def read(entry: Any, path: str) -> Signal:
        allowed = {"at", "kind", "freq_hz", "high_v", "source_ohm", "edge_s", "start_s"}
        item = _object(entry, path, allowed, {"at", "kind", "freq_hz"})
        freq = _number(item["freq_hz"], f"{path}.freq_hz", 1, 50e6)
        kind = _choice(item["kind"], f"{path}.kind", ("open_drain", "push_pull"))
        return Signal(
            _place(item["at"], f"{path}.at"),
            kind,
            freq,
            _optional(item, "high_v", path, highest, 0, 100),
            _optional(item, "source_ohm", path, 25, 0.1, 1e6),
            _optional(item, "edge_s", path, 0.01 / freq, 1e-10, 0.25 / freq),
            _optional(item, "start_s", path, settled, 0, MAX_STOP_S),
        )

    return _list(raw, "signals", read)


def _length(
    bench: dict[str, Any], settled: float, loads: tuple[Load, ...], signals: tuple[Signal, ...]
) -> tuple[float, float]:
    """How long the run is, and its largest time step."""
    ends = [
        *(signal.start_s + 20 / signal.freq_hz for signal in signals),
        *(load.steps[-1][0] + 2e-3 for load in loads if load.steps),
    ]
    usual = min(max(ends, default=max(5e-3, 2 * settled)), MAX_STOP_S)
    stop = _number(bench.get("stop_s", usual), "stop_s", 1e-6, MAX_STOP_S)
    earliest = max((settled, *(signal.start_s for signal in signals)))
    if stop <= earliest:
        # a run that ends before anything settles tests nothing
        stop = usual if usual > earliest else min(2 * earliest, MAX_STOP_S)
        if stop <= earliest:
            _refuse("stop_s", f"must be later than {earliest:g} s, when the supplies have settled")
    if any(load.steps and load.steps[-1][0] >= stop for load in loads):
        _refuse("stop_s", "must be later than the last load step, or leave it out")
    step = min([stop / 1000, *(1 / (STEPS_PER_CYCLE * signal.freq_hz) for signal in signals)])
    if stop / step > MAX_STEPS:
        _refuse(
            "stop_s",
            "and the fastest signal need too many steps: shorten stop_s or ramp_s, or simulate "
            "the fast and slow parts apart",
        )
    return stop, step


def _edge_steps(checks: tuple[Check, ...], stop: float) -> list[float]:
    """The step each limited edge needs."""
    finest = stop / MAX_STEPS
    limits = [
        check.maximum
        for check in checks
        if check.maximum and check.measure in ("rise_time", "fall_time")
    ]
    if any(finest > limit / FEWEST_EDGE_STEPS for limit in limits):
        _refuse(
            "stop_s",
            "is too long to resolve an edge limit: raise the signal's freq_hz (an edge does not "
            "depend on it) or shorten stop_s",
        )
    return [max(limit / EDGE_STEPS_PER_LIMIT, finest) for limit in limits]


def parse_bench(raw: Any) -> Bench:
    """The bench, or `DevelopmentError` with reason `invalid_bench: <field> <why>`."""
    names = {
        *("ground_net", "supplies", "loads", "signals", "capacitance", "parts"),
        *("high_impedance", "values", "stop_s", "checks"),
    }
    bench = _object(raw, "bench", names, {"supplies", "checks"})
    fastest = max((s.freq_hz for s in _signals(bench, 0.0, 0.0)), default=0.0)
    # A fast signal needs small steps, so an unstated ramp shortens to keep the run bounded.
    ramp = min(5e-4, 500 / fastest) if fastest else 5e-4
    supplies = _list(bench, "supplies", lambda item, path: _supply(item, path, ramp))
    if not supplies:
        _refuse("supplies", "needs at least one supply")
    loads = _list(bench, "loads", _load)
    settled = 3 * max(supply.ramp_s for supply in supplies)
    signals = _signals(bench, settled, max(supply.volts for supply in supplies))
    stop, step = _length(bench, settled, loads, signals)

    def capacitor(entry: Any, path: str) -> tuple[Place, float]:
        item = _object(entry, path, {"at", "farads"}, {"at", "farads"})
        farads = _number(item["farads"], f"{path}.farads", 1e-15, 1)
        return _place(item["at"], f"{path}.at"), farads

    checks = _list(bench, "checks", lambda item, path: _check(item, path, settled, stop))
    if not checks:
        _refuse("checks", "needs at least one check")
    if len({check.name for check in checks}) != len(checks):
        _refuse("checks", "has two checks of the same name")
    parts = _list(bench, "parts", _part)
    if len({part.reference for part in parts}) != len(parts):
        _refuse("parts", "names a reference twice")
    return Bench(
        ground_net=_text(bench.get("ground_net", "GND"), "ground_net"),
        supplies=supplies,
        loads=loads,
        signals=signals,
        capacitance=_list(bench, "capacitance", capacitor),
        parts=parts,
        high_impedance=_list(bench, "high_impedance", _text),
        values=_values(bench.get("values", {})),
        stop_s=stop,
        checks=checks,
        step_s=min([step, *_edge_steps(checks, stop)]),
    )


def _items(properties: dict[str, Any], required: list[str], description: str) -> dict[str, Any]:
    return {
        "type": "array",
        "maxItems": MAX_ENTRIES,
        "description": description,
        "items": {
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        },
    }


_NUMBER: dict[str, Any] = {"type": "number"}
_NAME: dict[str, Any] = {"type": "string", "maxLength": MAX_TEXT}
_AT: dict[str, Any] = {
    "description": 'A net name, or {"reference":"U1","pin":"8"}. Prefer a pin.',
    "anyOf": [
        _NAME,
        {
            "type": "object",
            "properties": {"reference": _NAME, "pin": _NAME},
            "required": ["reference", "pin"],
            "additionalProperties": False,
        },
    ],
}

#: What the model reads. No `$ref`: the cloud refuses a schema that holds one.
BENCH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "SI units throughout: volts, amps, ohms, farads, hertz, seconds.",
    "properties": {
        "ground_net": {**_NAME, "description": "The 0 V net; GND when unstated."},
        "supplies": _items(
            {"at": _AT, "volts": _NUMBER, "ramp_s": _NUMBER, "source_ohm": _NUMBER},
            ["at", "volts"],
            "Rails fed from outside, at the connector pin that brings them in.",
        ),
        "loads": _items(
            {
                "at": _AT,
                "amps": _NUMBER,
                "steps": _items(
                    {"at_s": _NUMBER, "amps": _NUMBER}, ["at_s", "amps"], "Later changes."
                ),
            },
            ["at", "amps"],
            "What each IC draws, at its supply pin. Take it from the datasheet.",
        ),
        "signals": _items(
            {
                "at": _AT,
                "kind": {"type": "string", "enum": ["open_drain", "push_pull"]},
                "freq_hz": _NUMBER,
                "high_v": _NUMBER,
                "source_ohm": _NUMBER,
                "edge_s": _NUMBER,
                "start_s": _NUMBER,
            },
            ["at", "kind", "freq_hz"],
            "Square waves: open_drain for I2C, push_pull for a driven line.",
        ),
        "capacitance": _items(
            {"at": _AT, "farads": _NUMBER}, ["at", "farads"], "Pin, cable or bus capacitance."
        ),
        "parts": _items(
            {
                "reference": _NAME,
                "model": {"type": "string", "enum": list(MODELS)},
                "pins": {
                    "type": "object",
                    "additionalProperties": _NAME,
                    "description": 'Terminal to pin number, e.g. {"in":"3","out":"2","gnd":"1"}. '
                    "Needed for a regulator; otherwise read from the symbol's pin names.",
                },
                "volts": {**_NUMBER, "description": "A regulator's output."},
                "dropout_v": _NUMBER,
                "quiescent_a": _NUMBER,
                "ohms": {**_NUMBER, "description": "For model resistance: a ferrite, fuse..."},
            },
            ["reference", "model"],
            "A model for each diode, LED, transistor, regulator, ferrite or fuse.",
        ),
        "high_impedance": {
            "type": "array",
            "maxItems": MAX_ENTRIES,
            "items": _NAME,
            "description": "References of ICs that draw nothing that matters here.",
        },
        "values": {
            "type": "object",
            "additionalProperties": _NAME,
            "description": 'Try a value without editing the schematic: {"R1":"2.2k"}.',
        },
        "stop_s": {**_NUMBER, "description": "Length of the run, at most 1 s. Usually omit."},
        "checks": _items(
            {
                "name": _NAME,
                "measure": {"type": "string", "enum": [*VOLTAGE_MEASURES, *CURRENT_MEASURES]},
                "at": _AT,
                "through": {
                    **_NAME,
                    "description": "For a current: the reference of a two-pin part, or the net "
                    "of a supply.",
                },
                "min": _NUMBER,
                "max": _NUMBER,
                "from_s": _NUMBER,
                "to_s": _NUMBER,
            },
            ["name", "measure"],
            "Each limit the circuit must hold, with min, max or both.",
        ),
    },
    "required": ["supplies", "checks"],
    "additionalProperties": False,
}
