"""SOLUSDEV-326 P7-T10 — `hardware.bus_write`: one allowlisted field on one motor, behind a card.

The allowlist (docs/api/hardware.md, "Servo buses and guided steps"): `id` (one of the chosen
source's IDs, exactly one responder of the expected model, and it is at the ID named) and
`torque_enable` 0. Offset and limits are `save_calibration`'s alone, and baud is refused. The
model sends a source choice, never a name or a motor table. Approval re-checks the target, opens
the bus under the serial owner, writes once and closes the bus on every path. An uncertain write
is never retried.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Mapping
from typing import Any, ClassVar, Final

from solus_api.agent.cards import chip, fitted, single_line
from solus_api.agent.tools.hardware_bus_gate import (
    FIRST_ID,
    LAST_ID,
    BusCard,
    bus_refusal,
    bus_target,
    busy_words,
)
from solus_api.agent.tools.hardware_card_words import _line_row
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.contracts.action_gate import Card
from solus_api.hardware.guided import ROUTINE_MOVING_WORDS, WRITE_UNKNOWN_WORDS, routine_moving
from solus_api.hardware.guided_plan import SCAN_IDS, _rule_words
from solus_api.hardware.interrupted import clear_interrupted
from solus_api.hardware.routines import ROUTINES, RoutineRefused
from solus_api.livebench.robot_link import bus_route
from solus_api.livebench.sessions import DeviceBusyError

logger = logging.getLogger("solus.agent.tools.hardware_bus_write")

BUS_WRITE: Final = "hardware.bus_write"
DEADLINE_S: Final = 15.0
_FIELDS: Final = ("id", "baud", "torque_enable")
_SOURCES: Final = ("config_id", "platform_id", "answer_id")
_WORDS: Final = {"id": "ID", "torque_enable": "torque"}
_BAUD: Final = "Changing the baud rate is not done here: the motors answer at 1,000,000 baud."
_TORQUE_ON: Final = "Turning torque on moves the motor; that comes with motion, not here."
_NEEDS_NAMES: Final = (
    "Solus has no motor table for this bus yet: authorize the robot's config file, or name the "
    "motors on this bus first."
)
_CHANGED: Final = "What this card showed has changed. Nothing was written."
_SOLE: Final = "The motor that answers is at ID {found}, not {wanted}."
_MANY: Final = "Connect only the motor you want to change: {n} answer."
_UNCERTAIN: Final = "{words} It was not retried: check the motor before trying again."
_REF: Final = {"type": "string", "minLength": 1, "maxLength": 200}


def _rules_of(wire: Mapping[str, Any]) -> dict[str, Any]:
    """The driver's wire rules as the `FieldRule` objects `rule_refusal` reads."""
    from livebench.hardware.bus_ops import FieldRule  # lazy: livebench is never a declared dep

    def one(raw: Mapping[str, Any]) -> Any:
        allowed = raw["allowed"]
        return FieldRule(
            raw["field"],
            raw["area"],
            None if allowed is None else frozenset(allowed),
            raw["low"],
            raw["high"],
            frozenset(raw["models"]),
            raw["precondition"],
            raw["consequence"],
        )

    return {name: one(raw) for name, raw in wire.items()}


def _stable(target: Mapping[str, Any]) -> Any:
    """What must still hold at approval: everything stamped, less the port's path (it moves on a
    replug), compared as the JSON the stored row holds."""
    plain = json.loads(json.dumps(target))
    plain["identity"].pop("port_note", None)
    return plain


def _bus_error(exc: BaseException) -> ToolException | None:
    """A handle's error told apart by shape (the API never imports livebench)."""
    words = str(getattr(exc, "words", ""))
    if hasattr(exc, "may_have_changed"):
        return ToolException(_UNCERTAIN.format(words=words), code=ToolErrorCode.TOOL_ERROR)
    if hasattr(exc, "reason") and words:
        return ToolException(f"{words} Nothing was written.", code=ToolErrorCode.INVALID_ARGS)
    return None


async def routed_delay(tool: Any, target: Any) -> dict[str, int] | None:
    """The relay's delay for a target behind a robot computer (None here), or the tool's refusal."""
    try:
        return await bus_route.relay_measured(tool.local, target)
    except bus_route.RouteRefusal as exc:
        raise bus_refusal(tool.project_id, tool.user_id, None, str(exc), exc.code) from None


async def clear_stopped_notice(
    sessions: Any, project_id: uuid.UUID, user_id: uuid.UUID, robot_id: object
) -> None:
    """A torque-off that went through for `robot_id`: its "Solus stopped while it was moving"
    notice is answered (this member's own; a robot not bound to the adapter has none)."""
    if robot_id:
        async with sessions() as session:
            await clear_interrupted(session, project_id, user_id, str(robot_id))
            await session.commit()


class BusWrite(BusCard):
    name = BUS_WRITE
    working_line = "Preparing to change one setting on a servo motor"
    description = (
        "Set a servo motor's ID (to one of the robot's motor IDs) or turn its torque off, on an "
        "adapter plugged into this computer or into a robot computer you connected. `id` is the "
        "motor's current ID. Parks a card."
    )
    params = {
        "type": "object",
        "properties": {
            "device_ref": _REF,
            "id": {"type": "integer", "minimum": 0, "maximum": LAST_ID},
            "field": {"enum": list(_FIELDS)},
            "value": {"type": "integer"},
            "config_id": _REF,
            "platform_id": _REF,
            "answer_id": _REF,
        },
        "required": ["device_ref", "id", "field", "value"],
        "additionalProperties": False,
    }
    consent = "Change one setting on one servo motor on the shown adapter"
    timeout: ClassVar[float | None] = DEADLINE_S + 10

    def _refuse(
        self, ref: str, words: str, code: ToolErrorCode = ToolErrorCode.INVALID_ARGS
    ) -> ToolException:
        return bus_refusal(self.project_id, self.user_id, ref, words, code)

    async def _target(self, args: Mapping[str, Any]) -> Any:
        async with self.sessions() as session:
            return await bus_target(
                session,
                self.project_id,
                self.user_id,
                self.local,
                args["device_ref"],
                **{k: args.get(k) for k in _SOURCES},
            )

    async def plan(self, args: Mapping[str, Any]) -> dict[str, Any]:
        ref, field, value, current = args["device_ref"], args["field"], args["value"], args["id"]
        if routine_moving(ref):
            raise self._refuse(ref, ROUTINE_MOVING_WORDS)
        if field == "baud":
            raise self._refuse(ref, _BAUD)
        if field not in _FIELDS:
            raise self._refuse(ref, "Only the motor's ID and torque-off are written here.")
        if field == "torque_enable" and value != 0:
            raise self._refuse(ref, _TORQUE_ON)
        if not FIRST_ID <= current <= LAST_ID:
            raise self._refuse(ref, f"No motor answers at ID {current}: use 1 to {LAST_ID}.")
        target = await self._target(args)
        wire = await asyncio.to_thread(self.local.bus_rules, target.driver_id)
        rule = wire.get(field)
        if rule is None:
            raise self._refuse(ref, "Solus cannot write to this device's bus.")
        if bad := _rule_words(_rules_of({field: rule}), field, value):
            raise self._refuse(ref, bad)
        if field == "id":
            self._check_id(ref, target, current, value)
        return {
            "target": target.stamp(),
            "choice": {k: args[k] for k in _SOURCES if args.get(k) is not None},
            "field": field,
            "from_id": current,
            "value": value,
            "area": rule["area"],
            "models": list(rule["models"]),
            "consequence": single_line(rule["consequence"], 120),
            **({"delay": delay} if (delay := await routed_delay(self, target)) else {}),
        }

    def _check_id(self, ref: str, target: Any, current: int, value: int) -> None:
        if target.motors is None:
            raise self._refuse(ref, _NEEDS_NAMES)
        ids = sorted(m.id for m in target.motors)
        if value not in ids:
            raise self._refuse(ref, f"ID {value} is not one of this bus's motor IDs: {ids}.")
        if value == current:
            raise self._refuse(ref, f"The motor is already ID {current}.")

    def _device(self, shown: Mapping[str, Any]) -> str:
        target = shown["target"]
        if target.get("device_label"):
            return str(target["device_label"])
        who = (target["subject"] or {}).get("name")
        serial = target["identity"].get("serial") or target["identity"].get("port_note")
        return single_line(f"{who + ', ' if who else ''}USB adapter {serial or ''}".strip(), 80)

    def rows(self, stored: Mapping[str, Any]) -> list[dict[str, Any]]:
        shown = stored["shown"]
        rows = [
            _line_row("Device", self._device(shown)),
            _line_row("Motor ID", shown["from_id"]),
            _line_row("Field", _WORDS[shown["field"]]),
            _line_row("Value", shown["value"]),
        ]
        if shown["area"] == "eeprom":
            rows += [
                _line_row("Unlock its memory", "Solus does it first"),
                _line_row("Lock it again", "Solus does it after"),
            ]
        return rows

    def card(self, stored: dict[str, Any]) -> Card:
        shown = stored["shown"]
        motor, value, device = shown["from_id"], shown["value"], chip(self._device(shown), 80)
        if shown["field"] == "id":
            title, primary = f"Approve: set motor ID {motor} to {value}", "Set the ID"
            receipt = f"Motor {motor} is now ID {value}"
        else:
            title, primary = f"Approve: turn torque off on motor {motor}", "Turn torque off"
            receipt = f"Torque is off on motor {motor}"
        what = f"{_WORDS[shown['field']]} to {value}"
        body = f"On {device}, motor {motor}: {what}. This {shown['consequence']}."
        more = "Solus checks the motor first and reads the value back after. It is not retried."
        if shown["field"] == "torque_enable":
            more = "The arm goes limp and can fall: hold it. " + more
        return Card(
            **fitted(
                {
                    "kind": "approval",
                    "title": title,
                    "body": body,
                    "more": more,
                    "primary": primary,
                    "secondary": "Cancel",
                    "receipt": receipt,
                }
            )
        )

    async def run(self, shown: Mapping[str, Any]) -> dict[str, Any]:
        target = await self._target(
            {"device_ref": shown["target"]["device_ref"], **shown["choice"]}
        )
        ref = target.device_ref
        try:  # held from this check until the write is done: no routine can start in the gap
            release = ROUTINES.hold_bus(ref)
        except RoutineRefused:
            raise self._refuse(ref, ROUTINE_MOVING_WORDS) from None
        try:
            return await self._write_held(shown, target)
        finally:
            release()

    async def _write_held(self, shown: Mapping[str, Any], target: Any) -> dict[str, Any]:
        ref = target.device_ref
        if _stable(target.stamp()) != _stable(shown["target"]):
            raise self._refuse(ref, _CHANGED)
        routed = {"routed": await routed_delay(self, target) is not None}
        handle = None
        try:
            handle = await bus_route.open_bus_owned(
                self.local,
                target.route,
                ref,
                target.driver_id,
                target.params,
                project_id=self.project_id,
                user_id=self.user_id,
            )
            work = asyncio.ensure_future(asyncio.to_thread(self._apply, handle, shown, target))
            work.add_done_callback(lambda t: t.cancelled() or t.exception())
            result: dict[str, Any] = await asyncio.wait_for(asyncio.shield(work), DEADLINE_S)
        except DeviceBusyError as exc:
            raise self._refuse(ref, busy_words(exc), ToolErrorCode.UNAVAILABLE) from None
        except TimeoutError:
            raise ToolException(
                _UNCERTAIN.format(words=WRITE_UNKNOWN_WORDS), code=ToolErrorCode.TOOL_ERROR
            ) from None
        except ToolException:
            raise
        except Exception as exc:
            if (mapped := _bus_error(exc)) is None:
                raise
            logger.warning("bus write failed project=%s device=%s: %s", self.project_id, ref, exc)
            raise mapped from None
        finally:
            if handle is not None:
                await asyncio.to_thread(handle.close)
        async with self.sessions() as session:
            await self._emit(
                session,
                [
                    (
                        "hardware.bus_written",
                        {k: result[k] for k in ("field", "verified", "skipped")} | routed,
                    )
                ],
            )
            await session.commit()
        if shown["field"] == "torque_enable" and result["verified"]:
            await clear_stopped_notice(
                self.sessions,
                self.project_id,
                self.user_id,
                (shown["target"]["subject"] or {}).get("id"),
            )
        return result

    def _apply(self, handle: Any, shown: Mapping[str, Any], target: Any) -> dict[str, Any]:
        """Blocking: the responder check for an ID write, then the one write."""
        field, current, value = shown["field"], shown["from_id"], shown["value"]
        if field == "id":
            ids = sorted({*SCAN_IDS, current, *(m["id"] for m in shown["target"]["motors"])})
            seen = handle.check(
                "exactly_one_responder", {"ids": ids, "not_ids": [], "models": shown["models"]}
            )
            found = [r["id"] for r in seen["responders"]]
            if len(found) > 1:
                raise ToolException(_MANY.format(n=len(found)), code=ToolErrorCode.INVALID_ARGS)
            if not seen["ok"] or found[0] != current:
                words = (
                    seen["line"] if not seen["ok"] else _SOLE.format(found=found[0], wanted=current)
                )
                raise ToolException(
                    f"{words.rstrip('.')}. Nothing was written.",
                    code=ToolErrorCode.INVALID_ARGS,
                )
        wrote = handle.write(current, field, value)
        return {
            "field": field,
            "id": current,
            "before": wrote["before"],
            "after": wrote["after"],
            "verified": wrote["verified"],
            "skipped": wrote["skipped"],
        }
