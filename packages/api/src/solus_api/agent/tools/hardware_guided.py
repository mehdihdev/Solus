"""SOLUSDEV-326 P7-T8 — `hardware.run_guided`: the plan the person approves once.

SOL proposes steps; Solus derives every name, ID, check and button (`guided_plan.derive_plan`) from
the bus gate's motor table and the driver's rules, and stamps the result as `shown`. The card shows
that plan, never SOL's raw steps. Approval runs the STORED arguments only: it re-resolves the
adapter, refuses if the device, its identity, the table or the plan changed, opens the bus under
the serial owner, starts the operation and parks step 0 (`hardware_guided_step`). With no motor
table the call parks the Problem card "Name the motors on this bus" instead: nothing runs on it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping
from dataclasses import asdict
from typing import Any, ClassVar, Final

from solus_api.agent.cards import chip, fitted, single_line
from solus_api.agent.tools.ask_user import imitates_solus
from solus_api.agent.tools.hardware_bus_gate import (
    NAMES_FIELD,
    NAMES_TITLE,
    BusCard,
    BusTarget,
    bus_refusal,
    bus_target,
    busy_words,
    card_device_words,
)
from solus_api.agent.tools.hardware_bus_names import RUN_GUIDED, STOP_LABEL
from solus_api.agent.tools.hardware_bus_write import routed_delay
from solus_api.agent.tools.hardware_card_words import _line_row, _refusal_of
from solus_api.agent.tools.hardware_guided_step import StepParking, running_for, step_words
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.turn_context import current_conversation_id
from solus_api.contracts.action_gate import Card
from solus_api.hardware.config import DEVICE_REF_PATTERN
from solus_api.hardware.guided import BUSY_WORDS, OPERATIONS, StartRefused
from solus_api.hardware.guided_plan import GuidedPlan, PlanRefused, derive_plan
from solus_api.hardware.sim_arm import device_words
from solus_api.livebench.robot_link import bus_route
from solus_api.livebench.sessions import DeviceBusyError

logger = logging.getLogger("solus.agent.tools.hardware_guided")

IMITATES: Final = "A step's words cannot imitate an approval or Solus's own words."
CHANGED: Final = "This adapter is not the one the card showed. Nothing was written."
NO_TABLE: Final = "Name the motors on this bus first. Nothing was written."
_SOURCE_KEYS: Final = ("config_id", "platform_id", "answer_id")
_TEXT_KEYS: Final = ("title", "say", "primary", "alternative")
_TEXT: Final = {"type": "string", "maxLength": 240}
_STEP: Final = {
    "type": "object",
    "properties": {
        "title": _TEXT,
        "say": _TEXT,
        "check": {"type": "string", "maxLength": 40},
        "write": {"type": "string", "maxLength": 20},
        "motor": {"type": "string", "maxLength": 40},
        "record": {"type": "string", "maxLength": 20},
        "primary": _TEXT,
        "alternative": _TEXT,
    },
    "required": ["title", "say"],
    "additionalProperties": False,
}


def _plain(value: Any) -> Any:
    """`value` as it reads back from its stored JSON (tuples become lists)."""
    return json.loads(json.dumps(value))


def _wire(plan: GuidedPlan) -> dict[str, Any]:
    wired: dict[str, Any] = _plain(asdict(plan))
    return wired


def _field_rules(wire: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """The driver's rules (wire dicts from the runner) as the plan deriver reads them."""
    from livebench.hardware.bus_ops import FieldRule  # lazy: livebench is never a declared dep

    return {
        name: FieldRule(
            **{
                **rule,
                "allowed": None if rule["allowed"] is None else frozenset(rule["allowed"]),
                "models": frozenset(rule["models"]),
            }
        )
        for name, rule in wire.items()
    }


def _source_words(target: Mapping[str, Any]) -> str:
    if target["source"] == "config":
        label = (target["config"] or {}).get("label") or (target["subject"] or {}).get("name")
        return str(label or "the robot's config")
    return "your answer" if target["source"] == "answer" else "the library definition"


class RunGuided(BusCard):
    name = RUN_GUIDED
    working_line = "Preparing guided steps on the adapter"
    consent = "Walk through the shown guided steps on the shown adapter, one approval at a time"
    description = (
        "Plan guided steps on a servo bus adapter (device_ref): 1 to 16 steps of {title, say, "
        "check?, write? set_id|torque_off, motor? (a name), record? middle|range, primary, "
        "alternative?}. Solus derives every ID, check and button. Parks a plan card; each step "
        "then asks the person again. Send at most one of config_id, platform_id, answer_id."
    )
    params: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "device_ref": {"type": "string", "pattern": DEVICE_REF_PATTERN, "maxLength": 160},
            **{key: {"type": "string", "maxLength": 80} for key in _SOURCE_KEYS},
            "steps": {"type": "array", "minItems": 1, "maxItems": 16, "items": _STEP},
        },
        "required": ["device_ref", "steps"],
        "additionalProperties": False,
    }

    # ---- plan (at park)

    async def plan(self, args: Mapping[str, Any]) -> dict[str, Any]:
        ref = str(args["device_ref"])
        steps = [dict(s) for s in args["steps"]]
        if any(imitates_solus({"title": s.get(k)}) for s in steps for k in ("title", "say")) or any(
            imitates_solus({"primary": s.get("primary"), "secondary": s.get("alternative")})
            for s in steps
        ):
            raise bus_refusal(self.project_id, self.user_id, ref, IMITATES)
        conversation = current_conversation_id()
        if conversation is None:
            raise _refusal_of(
                "Guided steps can only start inside a conversation.", ToolErrorCode.UNAVAILABLE
            )
        if running_for(self.user_id, ref):
            raise bus_refusal(self.project_id, self.user_id, ref, BUSY_WORDS)
        choice = {key: args[key] for key in _SOURCE_KEYS if key in args}
        target, plan = await self._derive(ref, choice, steps)
        delay = await routed_delay(self, target)
        return {
            "target": _plain(target.stamp()),
            "plan": None if plan is None else _wire(plan),
            "steps": steps,
            "choice": choice,
            "conversation_id": str(conversation),
            **({"delay": delay} if delay else {}),
        }

    async def _derive(
        self, ref: str, choice: Mapping[str, str], steps: list[dict[str, Any]]
    ) -> tuple[BusTarget, GuidedPlan | None]:
        async with self.sessions() as session:
            target = await bus_target(
                session, self.project_id, self.user_id, self.local, ref, **choice
            )
        if target.motors is None:
            return target, None
        wire = await asyncio.to_thread(self.local.bus_rules, target.driver_id)
        rules = _field_rules(wire)
        models = rules["id"].models if "id" in rules else frozenset()
        # ponytail: one model per bus (the allowlist is single-model); widen when a rule lists more.
        number = next(iter(sorted(models)), None)
        table = [{"name": m.name, "id": m.id, "model": number} for m in target.motors]
        try:
            plan = derive_plan(
                steps, table, rules, device_label=single_line(device_words(ref) or ref, 60)
            )
        except PlanRefused as refused:
            raise bus_refusal(self.project_id, self.user_id, ref, refused.words) from None
        return target, plan

    # ---- the card

    def rows(self, stored: Mapping[str, Any]) -> list[dict[str, Any]]:
        shown = stored["shown"]
        target, plan = shown["target"], shown["plan"]
        rows = [_line_row("Device", chip(card_device_words(target), 120))]
        if plan is None:
            return [*rows, _line_row("Needs", NAMES_TITLE)]
        rows.append(_line_row("Motors", f"{_source_words(target)} · {len(plan['motors'])} motors"))
        for index, step in enumerate(plan["steps"]):
            write = (step["write"]["field"], step["write"]["value"]) if step["write"] else None
            check = step["check"]["name"] if step["check"] else None
            rows.append(
                _line_row(
                    f"Step {index + 1} · {step['title']}",
                    step_words(check, write, step["record"]),
                )
            )
        return rows

    def card(self, stored: dict[str, Any]) -> Card:
        shown = stored["shown"]
        device = chip(card_device_words(shown["target"]), 120)
        plan = shown["plan"]
        if plan is None:
            return Card(
                **fitted(
                    {
                        "kind": "problem",
                        "title": NAMES_TITLE,
                        "body": f"Solus found no config or library entry for the motors on "
                        f"{device}. Type each name and its ID, like: shoulder_pan 1.",
                        "more": "Solus only accepts plain names and IDs from 1 to 253.",
                        "field": {"label": NAMES_FIELD, "value": ""},
                        "primary": "Use these",
                        "secondary": "Not now",
                        "receipt": "",
                    }
                )
            )
        return Card(
            **fitted(
                {
                    "kind": "approval",
                    "title": plan["summary_title"],
                    "body": f"On {device}: {len(plan['steps'])} steps, one motor at a time. "
                    f"{_writes_sentence(plan)}",
                    "more": "Each step asks again before it does anything. "
                    f"{STOP_LABEL} ends the steps at any point.",
                    "primary": "Approve",
                    "secondary": "Cancel",
                    "receipt": "",
                }
            )
        )

    # ---- approval

    async def run(self, shown: Mapping[str, Any]) -> dict[str, Any]:
        if shown["plan"] is None:
            raise _refusal_of(NO_TABLE, ToolErrorCode.UNAUTHORIZED)
        ref = shown["target"]["device_ref"]
        target, plan = await self._derive(ref, shown["choice"], shown["steps"])
        if (
            plan is None
            or _plain(target.stamp()) != shown["target"]
            or _wire(plan) != shown["plan"]
        ):
            raise bus_refusal(
                self.project_id, self.user_id, ref, CHANGED, ToolErrorCode.UNAVAILABLE
            )
        await routed_delay(self, target)
        handle = await self._open(target)
        try:
            op = await OPERATIONS.start(
                plan,
                handle,
                project_id=self.project_id,
                user_id=self.user_id,
                conversation_id=shown["conversation_id"],
                device_ref=ref,
                callbacks=StepParking(self.sessions),
                robot_id=(shown["target"]["subject"] or {}).get("id"),
            )
        except StartRefused as refused:
            await asyncio.to_thread(handle.close)
            raise bus_refusal(
                self.project_id, self.user_id, ref, refused.words, ToolErrorCode.UNAVAILABLE
            ) from None
        started = {"steps": len(plan.steps), "writes": plan.writes, "routed": bool(target.route)}
        async with self.sessions() as session:
            await self._emit(
                session,
                [("hardware.guided_started", started)],
            )
            await session.commit()
        return {"operation_id": op.id, "steps": len(plan.steps), "first": plan.steps[0].title}

    async def _open(self, target: BusTarget) -> Any:
        try:
            return await bus_route.open_bus_owned(
                self.local,
                target.route,
                target.device_ref,
                target.driver_id,
                target.params,
                project_id=self.project_id,
                user_id=self.user_id,
            )
        except DeviceBusyError as busy:
            raise bus_refusal(
                self.project_id,
                self.user_id,
                target.device_ref,
                busy_words(busy),
                ToolErrorCode.UNAVAILABLE,
            ) from None
        except Exception as exc:
            if not (hasattr(exc, "reason") and hasattr(exc, "words")):
                raise  # not a refusal Solus can word: the registry reports an unexpected failure
            raise bus_refusal(
                self.project_id,
                self.user_id,
                target.device_ref,
                str(exc.words),
                ToolErrorCode.UNAVAILABLE,
            ) from None


def _writes_sentence(plan: Mapping[str, Any]) -> str:
    fields = {s["write"]["field"] for s in plan["steps"] if s["write"]}
    if not fields:
        return "Nothing is written to the motors."
    if fields == {"torque_enable"}:
        return "Turns torque off on the motors: the arm goes limp."
    what = "IDs" if fields == {"id"} else "IDs and torque off"
    return f"Writes {what} to the motors' memory."
