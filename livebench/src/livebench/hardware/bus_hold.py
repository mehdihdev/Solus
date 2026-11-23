"""The bus hold (SOLUSDEV-326 P7-T3): open one servo bus for writes, vendor-free.

`open_bus` claims the device from the serial owner as a `bus_operation` of the requesting member,
opens its channel through the transport registry, asks the driver's optional `bus_ops` for a
`BusOps`, and returns a `BusHandle`: wire dicts only, one lock around every method, so a poll
thread and a write thread never interleave frames. Only a device on THIS machine is opened:
writes over a robot computer are not built (Q7). Nothing here opens a port except `open_bus`.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from typing import TYPE_CHECKING, Any, Literal, cast

from livebench.hardware.bus_checks import RangeTracker, run_check
from livebench.hardware.bus_ops import (
    BusHandle,
    BusOps,
    BusRefused,
    CalibrationValues,
    CheckWire,
    FieldRule,
    WriteResult,
    WriteWire,
)
from livebench.hardware.channel import Channel
from livebench.hardware.serial_owner import Claimant, claiming

if TYPE_CHECKING:
    from collections.abc import Callable

    from livebench.hardware.registries import Registries
    from livebench.local import LocalDevice

_ONE_RESPONDER = "exactly_one_responder"
_NOT_HERE = "Plug the adapter into this computer: writes over a robot computer are not built yet."
_CLOSED = "The bus is closed: open it again."
_WRITABLE = frozenset({"id", "torque_enable"})  # offsets change only via apply_calibration
_NO_SOLE = "No motor has been confirmed alone on the bus: run the check first."


def _rule_wire(rule: FieldRule) -> dict[str, object]:
    wire = asdict(rule)
    wire["allowed"] = None if rule.allowed is None else sorted(rule.allowed)
    wire["models"] = sorted(rule.models)
    return wire


def _write_wire(result: WriteResult) -> WriteWire:
    return {
        "id": result.servo_id,
        "field": result.field,
        "before": result.before,
        "after": result.after,
        "verified": result.verified,
        "skipped": result.skipped,
        "reply": result.reply,
        "steps": list(result.steps),
    }


class _Handle:
    """The `BusHandle` over one open bus. `_sole` is the one motor a passing
    `exactly_one_responder` check found, what `write(None, ...)` addresses."""

    def __init__(self, device_ref: str, ops: BusOps, channel: Channel) -> None:
        self.device_ref = device_ref
        self._ops, self._channel = ops, channel
        self._lock = threading.Lock()
        self._tracker = RangeTracker()
        self._sole: int | None = None
        self._middle: dict[int, int] = {}
        self._offsets: dict[int, int] = {}
        self._closed = False

    def _open_ops(self) -> BusOps:
        if self._closed:
            raise BusRefused("precondition", _CLOSED)
        return self._ops

    def rules(self) -> dict[str, dict[str, object]]:
        with self._lock:
            return {name: _rule_wire(r) for name, r in self._open_ops().rules().items()}

    def check(self, name: str, params: dict[str, object]) -> CheckWire:
        with self._lock:
            wire = run_check(self._open_ops(), name, params, self._tracker)
            if name == _ONE_RESPONDER:
                self._sole = wire["responders"][0]["id"] if wire["ok"] else None
            return wire

    def record(self, kind: Literal["middle", "range"], ids: Sequence[int]) -> dict[str, object]:
        with self._lock:
            ops = self._open_ops()
            if kind == "range":
                seen = self._tracker.ranges()
                return {
                    "ranges": {
                        i: {"min": seen[i][0], "max": seen[i][1], "wrapped": seen[i][2]}
                        for i in ids
                        if i in seen
                    }
                }
            positions = {i: ops.read(i, "position") for i in ids}
            offsets = {i: ops.read(i, "homing_offset") for i in ids}
            silent = [i for i in ids if positions[i] is None or offsets[i] is None]
            if silent:
                raise BusRefused(
                    "precondition", f"No answer from ID {silent[0]}: check the wiring."
                )
            self._middle = cast("dict[int, int]", positions)
            self._offsets = cast("dict[int, int]", offsets)
            return {"positions": dict(self._middle), "offsets": dict(self._offsets)}

    def write(self, servo_id: int | None, field: str, value: int) -> WriteWire:
        with self._lock:
            ops = self._open_ops()
            if field not in _WRITABLE:
                raise BusRefused("unsupported", f"Solus does not write {field} here.")
            target = self._sole if servo_id is None else servo_id
            if target is None:
                raise BusRefused("zero_responders", _NO_SOLE)
            result = ops.write(target, field, value)
            if servo_id is None and field == "id" and result.verified:
                self._sole = value  # the one motor now answers at its new id
            return _write_wire(result)

    def calibration(self) -> dict[str, CalibrationValues]:
        with self._lock:
            seen = self._tracker.ranges()
            ranges = {i: (lo, hi) for i, (lo, hi, _w) in seen.items()}
            wrapped = [i for i, (_lo, _hi, w) in seen.items() if w]
            values = self._open_ops().calibration(self._middle, self._offsets, ranges, wrapped)
            return {str(i): v for i, v in values.items()}

    def calibration_blocker(self, servo_id: int) -> str | None:
        """Why this motor cannot be calibrated (the driver's words), or None."""
        with self._lock:
            return self._open_ops().calibration_blocker(servo_id)

    def apply_calibration(self, servo_id: int, values: CalibrationValues) -> WriteWire:
        with self._lock:
            return _write_wire(self._open_ops().apply_calibration(servo_id, values))

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._ops.close()
            finally:
                self._channel.close()


def _driver(driver_id: str, registries: Registries | None) -> Any:
    from livebench.hardware import registries as hardware_registries

    return (registries or hardware_registries.default_registries()).drivers.get(driver_id)


def open_bus(
    device_ref: str,
    driver_id: str,
    params: Mapping[str, Any],
    *,
    project_id: Any,
    user_id: Any,
    registries: Registries | None = None,
    list_devices: Callable[[], list[LocalDevice]] | None = None,
) -> BusHandle:
    """Hold `device_ref` for `user_id`'s guided step in `project_id` and return its bus. BLOCKING
    (the port opens): callers run it off-loop. `BusRefused` when the device is not on this
    machine (`not_here`) or the driver cannot write (`unsupported`), both before any port opens;
    the serial owner's `DeviceBusyError` passes through unchanged; an unknown driver is a
    KeyError. A stored `timeout_s` is ignored: the driver's own short one applies."""
    from livebench.hardware import registries as hardware_registries
    from livebench.hardware.detection import enumerate_devices

    registries = registries or hardware_registries.default_registries()
    found = enumerate_devices(list_devices=list_devices)
    device = next((d for d in found if d.device_ref == device_ref and d.identity), None)
    if device is None or device.identity is None:
        raise BusRefused("not_here", _NOT_HERE)
    driver = registries.drivers.get(driver_id)
    make_ops = getattr(driver, "bus_ops", None)
    if not callable(make_ops):
        raise BusRefused("unsupported", f"{driver_id} cannot be written to yet.")
    link: dict[str, Any] = {} if "baud" not in params else {"baud": params["baud"]}
    timeout = getattr(driver, "bus_timeout_s", None)
    if isinstance(timeout, float):
        link["timeout_s"] = timeout
    with claiming(Claimant.of("bus_operation", project_id, user_id)):
        channel = registries.transports.open(device.identity, link)
    try:
        ops = make_ops(channel, dict(params))
    except BaseException:
        channel.close()
        raise
    return _Handle(device_ref, ops, channel)


def bus_rules(
    driver_id: str, *, registries: Registries | None = None
) -> dict[str, dict[str, object]]:
    """The driver's static write rules in wire form ({} when it declares none); opens nothing."""
    declared = getattr(_driver(driver_id, registries), "bus_rules", None) or {}
    return {name: _rule_wire(rule) for name, rule in declared.items()}


def parse_repo_configs(
    repo_sources: list[dict[str, Any]],
    *,
    member: str,
    registries: Registries | None = None,
) -> list[dict[str, Any]]:
    """Every config the runner's repo parsers read from `repo_sources`, keyed exactly as
    `propose_device` reports them (a source the parsers reject is left out). Opens no port."""
    from livebench import local
    from livebench.hardware import registries as hardware_registries

    registries = registries or hardware_registries.default_registries()
    configs = local._repo_configs(None, repo_sources, registries.repo_parsers, member=member)  # noqa: SLF001
    wires = [local._repo_match_wire(c) for c in configs]  # noqa: SLF001
    return [
        {
            **{k: w[k] for k in ("config_id", "parser_id", "label", "protocol_hint", "params")},
            "parts": [{k: p[k] for k in ("name", "address", "model")} for p in w["parts"]],
        }
        for w in wires
    ]
