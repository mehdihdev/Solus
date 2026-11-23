"""The four bus checks (SOLUSDEV-326 P7-T3): vendor-free, over a `BusOps`. Each answers in Solus
words, never a vendor's; model labels come from `ops.model_label` at run time. A check reads and
never changes a servo."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

from livebench.hardware.bus_ops import BusOps, CheckWire, Reply, ResponderWire

#: Ids scanned for strangers by `responders_equal`; a knob (a longer chain scans wider).
DEFAULT_SCAN_IDS: Final = tuple(range(1, 13))
#: Ticks a joint must travel to count as moved (a knob; a step's `threshold` overrides it).
MOVED_TICKS: Final = 200
MAX_LINE: Final = 120
_MAX_ID: Final = 253  # 254 is the broadcast, 255 reserved
_MAX_IDS: Final = 32
_MAX_MODEL: Final = 0xFFFF
_FALLBACK_RESOLUTION: Final = 4096
_ANSWERING: Final = ("clean", "error_flagged")
SEP: Final = " · "
_COLLIDED: Final = "Replies collided: more than one motor is answering"


class RangeTracker:
    """Per-id min/max of signed positions. A jump over half a turn between consecutive samples
    marks the joint full-turn: it wrapped, so it counts as moved whatever span was seen."""

    def __init__(self) -> None:
        self._span: dict[int, list[int]] = {}
        self._last: dict[int, int] = {}
        self._wrapped: set[int] = set()
        self.resolutions: dict[int, int] = {}

    def add(self, servo_id: int, position: int, resolution: int) -> None:
        last = self._last.get(servo_id)
        if last is not None and abs(position - last) > resolution / 2:
            self._wrapped.add(servo_id)
        self._last[servo_id] = position
        span = self._span.setdefault(servo_id, [position, position])
        span[0], span[1] = min(span[0], position), max(span[1], position)

    def ranges(self) -> dict[int, tuple[int, int, bool]]:
        return {i: (lo, hi, i in self._wrapped) for i, (lo, hi) in self._span.items()}


def _id_list_param(
    params: Mapping[str, Any], key: str, *, required: bool = True, high: int = _MAX_ID
) -> list[int]:
    """A bounded list of small ints (servo ids; model numbers with a higher `high`) from untrusted
    params (ValueError otherwise)."""
    raw = params.get(key, None if required else [])
    if not isinstance(raw, Sequence) or isinstance(raw, str) or len(raw) > _MAX_IDS:
        raise ValueError(f"{key} must be a list of at most {_MAX_IDS} small numbers")
    if any(isinstance(i, bool) or not isinstance(i, int) or not 0 <= i <= high for i in raw):
        raise ValueError(f"{key} must hold whole numbers from 0 to {high}")
    return list(raw)


def _name_map(params: Mapping[str, Any], ids: Sequence[int]) -> dict[int, str]:
    """Names by id: a mapping, or a list parallel to `ids`. Only ever read as text."""
    raw = params.get("names") or {}
    pairs = raw.items() if isinstance(raw, Mapping) else zip(ids, raw, strict=False)
    return {int(i): str(n) for i, n in pairs if str(i).isdigit()}


def _model_words(ops: BusOps, model: int | None) -> str:
    if model is None:
        return "unknown model"
    return ops.model_label(model) or f"model {model}"


def _id_words(ids: Sequence[int]) -> str:
    return f"ID {ids[0]}" if len(ids) == 1 else "IDs " + ", ".join(str(i) for i in ids)


def _join_and(words: Sequence[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def _check_wire(
    ok: bool,
    line: str,
    done: int,
    total: int,
    heard: Sequence[Reply] = (),
    ops: BusOps | None = None,
) -> CheckWire:
    who: list[ResponderWire] = [
        {
            "id": r.servo_id,
            "model": r.model,
            "label": ops.model_label(r.model) if ops and r.model is not None else None,
        }
        for r in heard
    ]
    clipped = line if len(line) <= MAX_LINE else line[: MAX_LINE - 1] + "…"
    return {"ok": ok, "line": clipped, "done": done, "total": total, "responders": who}


def _answering_replies(replies: Sequence[Reply]) -> list[Reply]:
    return sorted((r for r in replies if r.reply in _ANSWERING), key=lambda r: r.servo_id)


def _wrong_model(ops: BusOps, servo_id: int, model: int | None, models: Sequence[int]) -> str:
    expected = " or ".join(_model_words(ops, m) for m in models)
    return f"ID {servo_id} is a {_model_words(ops, model)}, not a {expected}"


def _exactly_one(ops: BusOps, params: Mapping[str, Any], _tracker: RangeTracker) -> CheckWire:
    not_ids = _id_list_param(params, "not_ids", required=False)
    models = _id_list_param(params, "models", required=False, high=_MAX_MODEL)
    replies = ops.scan(_id_list_param(params, "ids"))
    if any(r.reply == "garbled" for r in replies):
        return _check_wire(False, _COLLIDED, 0, 1)
    heard = _answering_replies(replies)
    if not heard:
        return _check_wire(False, "No motor answers yet", 0, 1)
    if len(heard) > 1:
        found = ", ".join(str(r.servo_id) for r in heard)
        line = f"{len(heard)} motors answer (IDs {found}): connect only one"
        return _check_wire(False, line, 0, 1, heard, ops)
    one = heard[0]
    sid = one.servo_id
    if sid in not_ids:
        name = _name_map(params, not_ids).get(sid)
        said = f"is {name}, already set" if name else "is already set"
        line = f"The motor at ID {sid} {said}: connect the next one"
        return _check_wire(False, line, 0, 1, heard, ops)
    if ops.collides(sid):
        line = f"Two motors share ID {sid}: connect only one"
        return _check_wire(False, line, 0, 1, heard, ops)
    if models and one.model not in models:
        line = "The motor at " + _wrong_model(ops, sid, one.model, models)
        return _check_wire(False, line, 0, 1, heard, ops)
    fault = " (it reports a fault)" if one.reply == "error_flagged" else ""
    line = f"1 motor seen at ID {sid}{SEP}{_model_words(ops, one.model)}{fault}"
    return _check_wire(True, line, 1, 1, heard, ops)


def _span_words(ids: Sequence[int]) -> str:
    contiguous = list(ids) == list(range(ids[0], ids[0] + len(ids)))
    return f"IDs {ids[0]} to {ids[-1]}" if contiguous and len(ids) > 2 else _id_words(ids)


def _responders_equal(ops: BusOps, params: Mapping[str, Any], _tracker: RangeTracker) -> CheckWire:
    expected = sorted(set(_id_list_param(params, "expected")))
    models = _id_list_param(params, "models", required=False, high=_MAX_MODEL)
    names = _name_map(params, expected)
    replies = ops.scan(sorted({*expected, *DEFAULT_SCAN_IDS}))
    if any(r.reply == "garbled" for r in replies):
        return _check_wire(False, _COLLIDED, 0, len(expected))
    heard = _answering_replies(replies)
    ids = [r.servo_id for r in heard]
    wrong = [r for r in heard if models and r.model not in models and r.servo_id in expected]
    off = {r.servo_id for r in wrong}
    good = [i for i in expected if i in ids and i not in off]
    missing = [i for i in expected if i not in ids]
    extra = [i for i in ids if i not in expected]
    if not (missing or extra or wrong):
        line = f"{len(good)} of {len(expected)} answer, {_span_words(good)}"
        return _check_wire(True, line, len(good), len(expected), heard, ops)
    clauses = [f"{len(good)} of {len(expected)} answer"]
    if missing:
        clauses.append("missing " + ", ".join(f"{names.get(i, 'motor')} (ID {i})" for i in missing))
    clauses += [_wrong_model(ops, r.servo_id, r.model, models) for r in wrong]
    if extra:
        clauses.append(
            f"an extra motor answers at ID {extra[0]}"
            if len(extra) == 1
            else f"extra motors answer at {_id_words(extra)}"
        )
    return _check_wire(False, "; ".join(clauses), len(good), len(expected), heard, ops)


def _torque_is_off(ops: BusOps, params: Mapping[str, Any], _tracker: RangeTracker) -> CheckWire:
    ids = _id_list_param(params, "ids")
    reads = {i: ops.read(i, "torque_enable") for i in ids}
    silent = [i for i, v in reads.items() if v is None]
    on = [i for i, v in reads.items() if v is not None and v != 0]
    if silent or on:
        parts = [f"no answer from {_id_words(silent)}"] if silent else []
        parts += [f"torque is on at {_id_words(on)}"] if on else []
        return _check_wire(False, "; ".join(parts), len(ids) - len(silent) - len(on), len(ids))
    plural = "" if len(ids) == 1 else "s"
    return _check_wire(True, f"torque off on {len(ids)} motor{plural}", len(ids), len(ids))


def _sample_positions(ops: BusOps, ids: Sequence[int], tracker: RangeTracker) -> None:
    """One position read per id; the model is read once per id, to learn its resolution."""
    for sid in ids:
        position = ops.read(sid, "position")
        if position is None:
            continue
        if sid not in tracker.resolutions:
            model = ops.read(sid, "model")
            tracker.resolutions[sid] = (
                ops.resolution(model) if model is not None else _FALLBACK_RESOLUTION
            )
        tracker.add(sid, position, tracker.resolutions[sid])


def _joint_moved(ops: BusOps, params: Mapping[str, Any], tracker: RangeTracker) -> CheckWire:
    ids = _id_list_param(params, "ids")
    names = _name_map(params, ids)
    threshold = int(params.get("threshold") or MOVED_TICKS)
    _sample_positions(ops, ids, tracker)
    seen = tracker.ranges()
    travel = {i: seen[i][1] - seen[i][0] if i in seen else 0 for i in ids}
    done = [i for i in ids if travel[i] >= threshold or (i in seen and seen[i][2])]
    moving = [i for i in ids if i not in done and travel[i] > 0]
    idle = len(ids) - len(done) - len(moving)

    def build(short: bool) -> str:
        def who(group: Sequence[int]) -> str:
            if short:
                return str(len(group))
            return _join_and([names.get(i, f"ID {i}") for i in group])

        groups = ((done, "done"), (moving, "moving"))
        parts = [f"{who(g)} {word}" for g, word in groups if g]
        return SEP.join([*parts, *([f"{idle} not moved yet"] if idle else [])])

    line = build(False)
    line = line if len(line) <= MAX_LINE else build(True)
    return _check_wire(len(done) == len(ids), line, len(done), len(ids))


_CHECKS: Final[dict[str, Callable[[BusOps, Mapping[str, Any], RangeTracker], CheckWire]]] = {
    "exactly_one_responder": _exactly_one,
    "responders_equal": _responders_equal,
    "torque_is_off": _torque_is_off,
    "joint_moved": _joint_moved,
}


def run_check(
    ops: BusOps, name: str, params: Mapping[str, Any], tracker: RangeTracker
) -> CheckWire:
    """Run one of `bus_ops.CHECKS`; an unknown name or a malformed id list is a ValueError."""
    check = _CHECKS.get(name)
    if check is None:
        raise ValueError(f"unknown check {name!r}")
    return check(ops, params, tracker)
