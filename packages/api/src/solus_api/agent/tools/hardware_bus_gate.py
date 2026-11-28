"""SOLUSDEV-326 P7-T7 — the card base and the write gates the servo-bus tools share.

`bus_target` is the one answer to "may this member write to this bus, and which motors does it
carry?". The model sends a source choice only (`config_id`, `platform_id` or `answer_id`, at most
one), never a name or a number: names and IDs come from an authorized repo config, else the
matching library definition, else the person's stored answer to the card "Name the motors on this
bus". With none of the three, `BusTarget.motors` is None: the caller parks that asking card.
Every table is untrusted data and is checked before anything parks.

Who may write (ADR-043 clarification (a), Q3 = A): a device enumerated on THIS machine now, whose
machine the caller registered; unbound, it counts as the caller's, bound it must be hardware the
caller can see that they onboarded or that records no onboarder. `BusCard` is `HostCard` without
SSH: `plan` stamps `shown` at park, `rows`/`card` are pure functions of it, `invoke` runs only an
approved card. An adapter behind a robot computer goes through `bus_route` (SOLUSDEV-330 P12).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from collections.abc import Awaitable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import timedelta
from typing import Any, ClassVar, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.cards import single_line
from solus_api.agent.confirmations import _complete_preview
from solus_api.agent.preview_refusal import PreviewRefusal
from solus_api.agent.tools.hardware_card_words import _refusal_of, _uuid
from solus_api.agent.tools.hardware_cards import _HardwareCard
from solus_api.agent.tools.hardware_onboarding import _tool_refusal
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import resolve_scope
from solus_api.hardware.bindings import binding_subjects
from solus_api.hardware.config import FieldProvenance
from solus_api.hardware.detect import bound_repo_config_ids, detected_devices_wire
from solus_api.hardware.inspections import INSPECTIONS, authorized_sources
from solus_api.hardware.library import load_library
from solus_api.hardware.sim_arm import device_words
from solus_api.hardware.ssh_hosts import require_owner
from solus_api.hardware.store import read_entity_config
from solus_api.livebench.robot_link import bus_route
from solus_api.models import ConversationTurn, GraphEntity, ToolConfirmation, TurnRole

logger = logging.getLogger("solus.agent.tools.hardware_bus_gate")

NAMES_TITLE: Final = "Name the motors on this bus"
NAMES_FIELD: Final = "Motor names and IDs"
MAX_MOTORS: Final = 32
MAX_ROWS: Final = 50
FIRST_ID, LAST_ID = 1, 253  # 0 is no motor and 254 is everyone at once
_NAME: Final = re.compile(r"[A-Za-z0-9_.-]{1,40}")
_ANSWER_ITEM: Final = re.compile(r"\s*(\S+)\s+(\d{1,4})\s*")
_ANSWER_SLACK: Final = timedelta(seconds=60)
_NOT_YOURS: Final = "That answer is not one of yours here."
_UNKNOWN_CONFIG: Final = "That config is not one of your authorized sources."
_NO_BUS: Final = "Solus cannot write to this device's bus."
_NO_INSPECTION: Final = "Inspect the device first: call hardware.inspect_device."
_ROBOT_COMPUTER: Final = (
    "That adapter is not connected to this computer or to a robot computer you connected."
)
_HELD_WORDS: Final = {
    "session": "Live Bench has this adapter open. Stop it there first.",
    "bus_operation": "Guided steps are using this adapter.",
}


@dataclass(frozen=True)
class BusMotor:
    name: str
    id: int
    model: str | None


@dataclass(frozen=True)
class BusTarget:
    """What a card stamps as `shown`: Solus's reading of one adapter and the motors on it."""

    device_ref: str
    identity: dict[str, Any]
    driver_id: str
    params: dict[str, Any]
    subject: dict[str, str] | None
    motors: tuple[BusMotor, ...] | None  # None: ask the person (NAMES_TITLE)
    config: dict[str, Any] | None
    source: str  # "config" | "library" | "answer" | "none"
    gate: str  # "owner" | "onboarder"
    device_label: str | None = None  # "Simulated arm" for the dev simulator, else None
    route: dict[str, Any] | None = None  # behind a robot computer (bus_route), else None

    def stamp(self) -> dict[str, Any]:
        return asdict(self)


def bus_refusal(
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    device_ref: str | None,
    message: str,
    code: ToolErrorCode = ToolErrorCode.INVALID_ARGS,
) -> ToolException:
    """A refusal the model reads, with a structured log line for whoever asks why."""
    logger.info(
        "bus write refused project=%s user=%s device=%s reason=%s",
        project_id,
        user_id,
        single_line(device_ref, 160) if device_ref else None,
        single_line(message, 200),
    )
    return _refusal_of(message, code)


def busy_words(exc: BaseException) -> str:
    """Why the adapter is not free, in Solus words; only the caller's own holder is named."""
    holder = str(getattr(exc, "holder", None))
    return _HELD_WORDS.get(holder, "Something else has this adapter open.")


def _shown_text(value: object) -> str:
    return single_line(value, 60)


def checked_motor_table(
    rows: Sequence[tuple[object, object, object]], where: str
) -> tuple[BusMotor, ...]:
    """The table as motors, or a ValueError naming `where` (never the offending text)."""
    if not rows or len(rows) > MAX_MOTORS:
        raise ValueError(f"{where} names no motors or more than {MAX_MOTORS}.")
    motors: list[BusMotor] = []
    seen: set[int] = set()
    for name, ident, model in rows:
        if not isinstance(name, str) or _NAME.fullmatch(name) is None:
            raise ValueError(f"{where} has a motor name Solus does not accept.")
        text = str(ident)
        number = int(text) if text.isascii() and text.isdigit() else -1
        if not FIRST_ID <= number <= LAST_ID:
            raise ValueError(f"{where} has a motor ID outside {FIRST_ID} to {LAST_ID}.")
        if number in seen:
            raise ValueError(f"{where} repeats ID {number}.")
        seen.add(number)
        motors.append(BusMotor(name, number, None if model is None else single_line(model, 40)))
    return tuple(motors)


def _answer_rows(text: str) -> list[tuple[str, str, None]]:
    rows = []
    for item in text.split(","):
        found = _ANSWER_ITEM.fullmatch(item)
        if found is None:
            raise ValueError("The answer must look like: shoulder_pan 1, shoulder_lift 2.")
        rows.append((found[1], found[2], None))
    return rows


class _BusGate:
    """One resolution of `bus_target`, bound to its caller."""

    def __init__(
        self, session: AsyncSession, project_id: uuid.UUID, user_id: uuid.UUID, local: Any
    ) -> None:
        self.session, self.project_id, self.user_id, self.local = (
            session,
            project_id,
            user_id,
            local,
        )
        self.routed: bus_route.RoutedDevice | None = None

    async def routed_call[T](self, device_ref: str, step: Awaitable[T]) -> T:
        try:
            return await step
        except bus_route.RouteRefusal as exc:
            raise self.refuse(device_ref, str(exc), exc.code) from None

    def refuse(
        self, device_ref: str | None, message: str, code: ToolErrorCode = ToolErrorCode.INVALID_ARGS
    ) -> ToolException:
        return bus_refusal(self.project_id, self.user_id, device_ref, message, code)

    async def route(self, device_ref: str) -> dict[str, Any] | None:
        if self.routed is None:
            return None
        args = (self.session, self.project_id, self.user_id, self.local, self.routed)
        return await self.routed_call(device_ref, bus_route.computer_route(*args))

    async def device(self, device_ref: str) -> dict[str, Any]:
        raw = await asyncio.to_thread(self.local.detect_devices)
        found = next((d for d in detected_devices_wire(raw) if d["device_ref"] == device_ref), None)
        routed = bus_route.routed_device(self, device_ref, here=found is not None)
        self.routed = await self.routed_call(device_ref, routed)
        if self.routed is not None:
            return self.routed.detected
        if found is None:
            raise self.refuse(device_ref, _ROBOT_COMPUTER, ToolErrorCode.UNAVAILABLE)
        return found

    async def owner(self, device_ref: str) -> None:
        try:
            await require_owner(self.session, self.project_id, self.user_id, self.local)
        except APIError as exc:
            error = _tool_refusal(exc)
            raise self.refuse(device_ref, str(error), error.code) from None

    async def bound(
        self, device_ref: str
    ) -> tuple[GraphEntity, tuple[BusMotor, ...] | None, str | None, dict[str, Any]] | None:
        """The subject that binds the device, its mapped motors and its driver; None if unbound."""
        if self.routed is not None:  # behind a robot computer: the stricter who-rule first
            await self.routed_call(device_ref, bus_route.routed_rule(self, self.routed))
        found = (await binding_subjects(self.session, self.project_id, [device_ref])).get(
            device_ref
        )
        if found is None:
            return None
        scope = await resolve_scope(self.session, self.project_id, self.user_id)
        if scope.hides(found.attrs):  # never named: as if it were not there
            raise self.refuse(device_ref, "Hardware not found.", ToolErrorCode.NOT_FOUND)
        by = found.attrs.get("onboarded_by")  # none recorded counts as the caller's (Q3 = A)
        if by is not None and by != str(self.user_id):
            raise self.refuse(
                device_ref,
                "Only the person who added it can change its motors.",
                ToolErrorCode.UNAUTHORIZED,
            )
        _, config = await read_entity_config(self.session, self.project_id, found.id)
        if config is None:
            return found, None, None, {}
        brain = next((b for b in config.identity if b.device_ref == device_ref), None)
        protocol = brain.protocol if brain is not None else None
        rows = [r for r in config.bus_map if config.brain_of(r) == device_ref]
        names = {
            e.id: e.name
            for e in await self.session.scalars(
                select(GraphEntity).where(
                    GraphEntity.project_id == self.project_id,
                    GraphEntity.id.in_([r.part_entity_id for r in rows if r.part_entity_id]),
                )
            )
        }
        motors = None
        if rows:
            try:
                motors = checked_motor_table(
                    [
                        (
                            names.get(r.part_entity_id) if r.part_entity_id else None,
                            r.address,
                            r.model,
                        )
                        for r in rows
                    ],
                    f"The config of {_shown_text(found.name)}",
                )
            except ValueError as exc:
                raise self.refuse(device_ref, str(exc)) from None
        driver = protocol.driver_id if protocol else None
        return found, motors, driver, dict(protocol.params) if protocol else {}

    async def configs(self) -> list[dict[str, Any]]:
        sources = await asyncio.to_thread(
            authorized_sources, self.local, self.project_id, self.user_id
        )
        parsed: list[dict[str, Any]] = await asyncio.to_thread(
            self.local.parse_repo_configs, sources, member=str(self.user_id)
        )
        return parsed

    async def answered(self, device_ref: str, answer_id: str) -> tuple[BusMotor, ...]:
        """The person's stored answer to the asking card: read from the turn, never the model's."""
        try:
            asked = _uuid(answer_id)
        except APIError:
            raise self.refuse(device_ref, _NOT_YOURS) from None
        card = await self.session.scalar(
            select(ToolConfirmation).where(
                ToolConfirmation.id == asked,
                ToolConfirmation.project_id == self.project_id,
                ToolConfirmation.user_id == self.user_id,
            )
        )
        field = (card.card or {}).get("field") if card is not None else None
        if (
            card is None
            or card.conversation_id is None
            or (field or {}).get("label") != NAMES_FIELD
        ):
            raise self.refuse(device_ref, _NOT_YOURS)
        # ponytail: an edit turn names its label, not its card; the first one after this card was
        # parked (and not long past its expiry) is its answer. Add question_id to attrs.answer if
        # two asking cards in one conversation ever overlap.
        turn = await self.session.scalar(
            select(ConversationTurn)
            .where(
                ConversationTurn.conversation_id == card.conversation_id,
                ConversationTurn.project_id == self.project_id,
                ConversationTurn.role == TurnRole.USER,
                ConversationTurn.created_at >= card.created_at,
                ConversationTurn.created_at <= card.expires_at + _ANSWER_SLACK,
                ConversationTurn.attrs["answer"]["edit"].astext == "true",
                ConversationTurn.attrs["answer"]["label"].astext == NAMES_FIELD,
            )
            .order_by(ConversationTurn.created_at)
            .limit(1)
        )
        prefix = f"{NAMES_FIELD}: "
        if turn is None or not turn.content.startswith(prefix):
            raise self.refuse(device_ref, _NOT_YOURS)
        try:
            typed = json.loads(turn.content[len(prefix) :])
            return checked_motor_table(_answer_rows(str(typed)), "Your answer")
        except ValueError as exc:
            raise self.refuse(device_ref, str(exc)) from None

    def platforms(self, device_ref: str, driver_id: str, platform_id: str | None) -> list[Any]:
        found = load_library().platforms
        if platform_id is None:
            return [p for p in found.values() if p.driver_id == driver_id]
        chosen = found.get(platform_id)
        if chosen is None or chosen.driver_id != driver_id:
            raise self.refuse(device_ref, "That platform is not one for this bus.")
        return [chosen]

    async def motors(
        self,
        device_ref: str,
        driver_id: str,
        *,
        config_id: str | None,
        platform_id: str | None,
        answer_id: str | None,
    ) -> tuple[tuple[BusMotor, ...] | None, dict[str, Any] | None, str]:
        """The table and its source: config, else library, else None (ask the person)."""
        if answer_id is not None:
            return await self.answered(device_ref, answer_id), None, "answer"
        if platform_id is None:
            chosen = await self._config(device_ref, driver_id, config_id)
            if chosen is not None:
                return self._config_motors(device_ref, chosen), _stamped_config(chosen), "config"
        fits = self.platforms(device_ref, driver_id, platform_id)
        if len(fits) > 1:
            names = ", ".join(sorted(p.id for p in fits))
            raise self.refuse(
                device_ref, f"Several library platforms fit. Call again with platform_id: {names}."
            )
        if not fits:
            return None, None, "none"
        parts = load_library().parts
        rows = [(s.role, s.address, parts[s.part].name) for s in fits[0].parts]
        try:
            return checked_motor_table(rows, f"The library platform {fits[0].id}"), None, "library"
        except ValueError as exc:
            raise self.refuse(device_ref, str(exc)) from None

    async def _config(
        self, device_ref: str, driver_id: str, config_id: str | None
    ) -> dict[str, Any] | None:
        configs = await self.configs()
        taken = await bound_repo_config_ids(self.session, self.project_id)
        if config_id is not None:
            found = next((c for c in configs if c["config_id"] == config_id), None)
            if found is None:
                raise self.refuse(device_ref, _UNKNOWN_CONFIG)
            if found["config_id"] in taken or found.get("protocol_hint") != driver_id:
                raise self.refuse(device_ref, "That config is not one for this bus.")
            return found
        fits = [
            c
            for c in configs
            if c.get("protocol_hint") == driver_id and c["config_id"] not in taken
        ]
        if len(fits) > 1:
            pairs = "; ".join(
                f"{_shown_text(c['config_id'])} ({_shown_text(c['label'])})" for c in fits
            )
            raise self.refuse(
                device_ref, f"Several configs fit this bus: {pairs}. Call again with config_id."
            )
        return fits[0] if fits else None

    def _config_motors(self, device_ref: str, config: dict[str, Any]) -> tuple[BusMotor, ...]:
        rows = [(p["name"], p["address"], p.get("model")) for p in config["parts"]]
        try:
            return checked_motor_table(rows, f"The config {_shown_text(config['label'])}")
        except ValueError as exc:
            raise self.refuse(device_ref, str(exc)) from None


def _stamped_config(config: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "config_id": _shown_text(config["config_id"]),
        "label": _shown_text(config["label"]),
        "parser_id": _shown_text(config["parser_id"]),
        "params": dict(config.get("params") or {}),
    }


async def bus_target(
    session: AsyncSession,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    local: Any,
    device_ref: str,
    *,
    config_id: str | None = None,
    platform_id: str | None = None,
    answer_id: str | None = None,
) -> BusTarget:
    """The adapter and motors a bus tool may act on, or a ToolException saying why not."""
    gate = _BusGate(session, project_id, user_id, local)
    if sum(x is not None for x in (config_id, platform_id, answer_id)) > 1:
        raise gate.refuse(device_ref, "Send at most one of config_id, platform_id or answer_id.")
    detected = await gate.device(device_ref)
    await gate.owner(device_ref)
    held = await gate.bound(device_ref)
    route = await gate.route(device_ref)
    mapped: tuple[BusMotor, ...] | None = None
    subject: dict[str, str] | None = None
    driver_id: str | None = None
    params: dict[str, Any] = {}
    if held is not None:
        found, mapped, driver_id, params = held
        subject = {"id": str(found.id), "name": _shown_text(found.name)}
    if driver_id is None:
        inspection = INSPECTIONS.latest(project_id, user_id, device_ref)
        if inspection is None:
            raise gate.refuse(device_ref, _NO_INSPECTION, ToolErrorCode.UNAVAILABLE)
        driver_id, params = inspection.proposal.driver_id, dict(inspection.proposal.params)
    if not driver_id or not await _driver_has_rules(local, driver_id):
        raise gate.refuse(device_ref, _NO_BUS, ToolErrorCode.UNAVAILABLE)
    motors: tuple[BusMotor, ...] | None
    if mapped is not None and config_id is platform_id is answer_id is None:
        motors, config, source = mapped, None, "config"
    else:
        motors, config, source = await gate.motors(
            device_ref,
            driver_id,
            config_id=config_id,
            platform_id=platform_id,
            answer_id=answer_id,
        )
    return BusTarget(
        device_ref=device_ref,
        identity=_adapter_identity(detected),
        driver_id=driver_id,
        params={k: params[k] for k in ("baud", "protocol_version") if k in params},
        subject=subject,
        motors=motors,
        config=config,
        source=source,
        gate="onboarder" if held is not None else "owner",
        device_label=device_words(device_ref),
        route=route,
    )


def card_device_words(target: Mapping[str, Any]) -> str:
    """What a card calls a stamped target's device: its label ("Simulated arm"), else its ref."""
    return str(target.get("device_label") or target["device_ref"])


async def _driver_has_rules(local: Any, driver_id: str) -> bool:
    try:
        return bool(await asyncio.to_thread(local.bus_rules, driver_id))
    except (LookupError, ValueError):
        return False


def _adapter_identity(device: Mapping[str, Any]) -> dict[str, Any]:
    identity = device.get("identity") or {}
    path = device.get("last_seen_path")
    return {
        "vid": identity.get("vid", device.get("vid")),
        "pid": identity.get("pid", device.get("pid")),
        "serial": identity.get("binding"),
        "port_note": single_line(path, 120) if path else None,
    }


async def bound_repo_config(
    session: AsyncSession,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    local: Any,
    robot_id: uuid.UUID,
) -> dict[str, Any]:
    """The repo config a robot was bound from, re-parsed from the member's authorized sources."""
    scope = await resolve_scope(session, project_id, user_id)
    robot = await session.get(GraphEntity, robot_id)
    if (
        robot is None
        or robot.project_id != project_id
        or robot.deleted_at
        or scope.hides(robot.attrs)
    ):
        raise bus_refusal(project_id, user_id, None, "Robot not found.", ToolErrorCode.NOT_FOUND)
    _, config = await read_entity_config(session, project_id, robot_id)
    wanted = {
        r.source
        for r in (config.provenance.values() if config else ())
        if r.by is FieldProvenance.REPO and r.source
    }
    sources = await asyncio.to_thread(authorized_sources, local, project_id, user_id)
    parsed = await asyncio.to_thread(local.parse_repo_configs, sources, member=str(user_id))
    found = next((c for c in parsed if c["config_id"] in wanted), None)
    if found is None:
        raise bus_refusal(
            project_id,
            user_id,
            None,
            "Solus cannot read the robot's config file any more: authorize it again.",
            ToolErrorCode.UNAVAILABLE,
        )
    return dict(found)


class BusCard(_HardwareCard):
    """A write to a servo bus behind a card, on this machine (the module docstring). `shown` is
    what Solus stamped when the call parked; preview and card read nothing else."""

    stamps = ("shown",)
    working_line: ClassVar[str]

    async def plan(self, args: Mapping[str, Any]) -> dict[str, Any]:
        """The Solus state this call's card is built from (a refusal parks nothing)."""
        raise NotImplementedError

    async def run(self, shown: Mapping[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def rows(self, stored: Mapping[str, Any]) -> list[dict[str, Any]]:
        """At most `MAX_ROWS` rows, a pure function of the stored arguments."""
        raise NotImplementedError

    def working(self, args: dict[str, Any]) -> str:
        return self.working_line  # Solus's own words; never a model value

    async def stored_args(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            return {**args, "shown": await self.plan(args)}
        except APIError as exc:
            raise _tool_refusal(exc) from None

    async def preview(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        try:
            rows = [*self.rows(args), *bus_route.route_rows(args.get("shown") or {})]
        except ToolException as exc:
            raise PreviewRefusal(f"{exc} Nothing was applied.") from None
        if len(rows) > MAX_ROWS or not _complete_preview(rows):
            raise PreviewRefusal("This change does not fit on one card. Nothing was parked.")
        return rows

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        if "shown" not in args:
            raise _refusal_of(
                "This runs only once the person approves its card.", ToolErrorCode.UNAUTHORIZED
            )
        try:
            return await self.run(args["shown"])
        except APIError as exc:
            raise _tool_refusal(exc) from None
