"""SOLUSDEV-326 P7-T11 — `hardware.save_calibration`: values Solus computed go into the motors and
into each part's PartCalibration, behind one card (ADR-043; docs/api/hardware.md "Servo buses and
guided steps"; docs/schemas/hardware-config.md "Calibration and cameras").

The model names a robot and one source (a finished guided calibration's `operation_id`, or an
authorized calibration file's `source_ref`) and sends no number. The values come from the readings
Solus kept, or from the file parsed by the codec of the config the robot was bound from; either way
they are checked against the driver's rules before the card parks and stored in `shown`.

Approval re-checks the adapter and every part's config version, then per motor: the driver's
blocker, torque reading 0, `apply_calibration` (which unlocks the motor's memory, writes offset and
limits, reads them back and locks it again: the card says so, ADR-043 point 1). Only a verified
motor's part gets `component.calibration` (provenance `user`, owner `solus`); any other motor and
its config are left as they were, named in the refusal, and no receipt is given for a partial save.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Mapping
from typing import Any, ClassVar, Final, NoReturn

from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.cards import fitted, single_line
from solus_api.agent.tools.hardware_bus_gate import (
    BusCard,
    BusTarget,
    bound_repo_config,
    bus_refusal,
    bus_target,
    busy_words,
)
from solus_api.agent.tools.hardware_bus_names import SAVE_CALIBRATION
from solus_api.agent.tools.hardware_bus_write import routed_delay
from solus_api.agent.tools.hardware_card_words import _counted, _line_row, _uuid
from solus_api.agent.tools.hardware_cards import CHANGED
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.contracts.action_gate import Card
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import bind_scope
from solus_api.hardware import guided
from solus_api.hardware.calibration_values import (
    VALUE_KEYS,
    calibrated_config,
    checked_values,
    limit_words,
    motor_ids,
)
from solus_api.hardware.guided import OPERATIONS, ROUTINE_MOVING_WORDS
from solus_api.hardware.inspections import authorized_sources
from solus_api.hardware.routines import ROUTINES, RoutineRefused
from solus_api.hardware.ssh_hosts import PREFIX
from solus_api.hardware.store import (
    hardware_entity,
    put_entity_config,
    read_entity_config,
    robot_root,
)
from solus_api.livebench.robot_link import bus_route
from solus_api.livebench.sessions import DeviceBusyError
from solus_api.models import GraphEntity
from solus_api.services.physical_robots import GraphChangeCounts

logger = logging.getLogger("solus.agent.tools.hardware_calibration")

_OP_PREFIX: Final = "solus:calibration/"
_WRONG_READINGS: Final = (
    "Those readings came from {where}, not this robot's adapter ({here}) and project. "
    "Nothing was written."
)
GONE: Final = "Those readings are gone (kept 30 minutes) or incomplete: calibrate again."
_NO_SERVO_BUS: Final = "That robot has no servo bus Solus can write to."
_NO_FILE_CODEC: Final = "Solus knows no calibration file for this robot's config."
_NOT_YOUR_FILE: Final = "That file is not one of your authorized sources."
_WRONG_ADAPTER: Final = "This adapter is not the one the card showed. Nothing was written."
_TORQUE_FIRST: Final = "Turn torque off first."
_LEFT_ALONE: Final = "Its motor and config were left unchanged."
_MAY_HAVE_CHANGED: Final = "Its motor may have changed; its config was left unchanged."
_LATE: Final = f"{guided.WRITE_UNKNOWN_WORDS} {_MAY_HAVE_CHANGED}"
_LATER: Final = f"Not written: an earlier motor did not confirm in time. {_LEFT_ALONE}"
MOTOR_DEADLINE_S: Final = 10.0  # one motor's calibration write (SOLUSDEV-330 P12)
_OPERATION_ID: Final = re.compile(r"[A-Za-z0-9_-]{1,64}")
_FULL_TURN_TOP: Final = 4095  # ponytail: the servo's last tick; ask the driver for a 2nd model


def _bus_words(exc: BaseException, *, wrote: bool) -> str:
    """A bus error in Solus words; one that carries none is logged and kept short."""
    words = getattr(exc, "words", None)
    if isinstance(words, str):
        changed = hasattr(exc, "may_have_changed")
        return f"{single_line(words, 200)} {_MAY_HAVE_CHANGED if changed else _LEFT_ALONE}"
    logger.error("calibration write failed: %s", type(exc).__name__, exc_info=exc)
    return f"The motor did not answer. {_MAY_HAVE_CHANGED if wrote else _LEFT_ALONE}"


class SaveCalibration(BusCard):
    name = SAVE_CALIBRATION
    working_line = "Preparing to save the calibration"
    description = (
        "Save a robot's calibration into its motors and parts: the readings of a finished guided "
        "calibration (operation_id) or an authorized calibration file (source_ref). Parks a card."
    )
    params = {
        "type": "object",
        "properties": {
            "robot_id": {"type": "string", "pattern": "^[0-9a-fA-F-]{36}$"},
            "operation_id": {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,64}$"},
            "source_ref": {"type": "string", "maxLength": 160},
        },
        "required": ["robot_id"],
        "oneOf": [{"required": ["operation_id"]}, {"required": ["source_ref"]}],
        "additionalProperties": False,
    }
    consent = "Write the shown calibration to the robot's motors and save it in its parts' configs"
    timeout: ClassVar[float | None] = 60.0

    def _refuse(
        self, message: str, code: ToolErrorCode = ToolErrorCode.INVALID_ARGS
    ) -> ToolException:
        return bus_refusal(self.project_id, self.user_id, None, message, code)

    # ---- plan: what the card shows, stamped once

    async def plan(self, args: Mapping[str, Any]) -> dict[str, Any]:
        operation, source_ref = args.get("operation_id"), args.get("source_ref")
        if (operation is None) == (source_ref is None):
            raise self._refuse("Send exactly one of operation_id or source_ref.")
        with bind_scope(self.scope()):
            async with self.sessions() as session:
                robot, target, joints = await self._resolve(session, _uuid(args["robot_id"]))
                rules = await asyncio.to_thread(self.local.bus_rules, target.driver_id)
                if operation is not None:
                    values, origin = self._kept(str(operation), target)
                    source, who = f"{_OP_PREFIX}{operation}", "The readings'"
                else:
                    values = await self._file(session, robot, str(source_ref))
                    source, who, origin = str(source_ref), "The file's", f"File {source_ref}"
                modes = await self._declared_modes(session, robot)
        self._check(values, rules, joints, who, robot.name)
        delay = await routed_delay(self, target)
        return {
            "robot": {"id": str(robot.id), "name": single_line(robot.name, 60)},
            "identity": target.identity,
            "device_label": target.device_label,
            "route": target.route,
            **({"delay": delay} if delay else {}),
            "source": source,
            "origin": origin,
            "joints": [
                {**j, "mode": j["mode"] or modes.get(str(j["id"])), **values[j["id"]]}
                for j in joints
            ],
        }

    def _check(
        self,
        values: Mapping[int, Mapping[str, int]],
        rules: Mapping[str, Any],
        joints: list[dict[str, Any]],
        who: str,
        robot: str,
    ) -> None:
        ids = [j["id"] for j in joints]
        if set(values) != set(ids):
            raise self._refuse(
                f"{who} motor IDs ({motor_ids(values)}) do not match "
                f"{single_line(robot, 60)}'s ({motor_ids(ids)})."
            )
        for joint in joints:
            words = limit_words(rules, joint["name"], values[joint["id"]])
            if words is not None:
                raise self._refuse(single_line(words, 200))

    def _kept(self, operation: str, target: BusTarget) -> tuple[dict[int, dict[str, int]], str]:
        """The readings of one finished calibration of this adapter, in this project, and a line
        saying where they came from."""
        found = _OPERATION_ID.fullmatch(operation)
        kept = OPERATIONS.readings(operation, self.user_id) if found else None
        if kept is not None and (
            str(kept.project_id) != str(self.project_id) or kept.device_ref != target.device_ref
        ):
            raise self._refuse(
                _WRONG_READINGS.format(
                    where=single_line(kept.device_ref, 60), here=target.device_ref
                )
            )
        try:
            values = {int(k): checked_values(v) for k, v in (kept.values if kept else {}).items()}
        except (KeyError, TypeError, ValueError):
            values = {}
        if kept is None or not values:
            self._no_readings()
        at = f"{kept.at:%H:%M}"
        return values, f"Guided steps on {single_line(kept.device_ref, 60)} at {at}"

    def _no_readings(self) -> NoReturn:
        raise self._refuse(GONE)

    async def _file(
        self, session: AsyncSession, robot: GraphEntity, source_ref: str
    ) -> dict[int, dict[str, int]]:
        listed = await asyncio.to_thread(
            authorized_sources, self.local, self.project_id, self.user_id
        )
        found = next((s for s in listed if s["source_ref"] == source_ref), None)
        if found is None:
            raise self._refuse(_NOT_YOUR_FILE, ToolErrorCode.NOT_FOUND)
        repo = await bound_repo_config(session, self.project_id, self.user_id, self.local, robot.id)
        raw = found["content"]
        text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        try:
            parsed = await asyncio.to_thread(
                self.local.parse_calibration_file, repo["parser_id"], text
            )
        except ValueError as exc:
            raise self._refuse(single_line(exc, 200)) from None
        if parsed is None:
            raise self._refuse(_NO_FILE_CODEC)
        return {
            e["id"]: {
                **{k: e[k] for k in VALUE_KEYS[:3]},
                "full_turn": int(e["range_min"] == 0 and e["range_max"] == _FULL_TURN_TOP),
            }
            for e in parsed["motors"].values()
        }

    async def _declared_modes(self, session: AsyncSession, robot: GraphEntity) -> dict[str, str]:
        """What the robot's bound config declares per address, when it still can be read."""
        try:
            repo = await bound_repo_config(
                session, self.project_id, self.user_id, self.local, robot.id
            )
        except ToolException:
            return {}
        parts = repo.get("parts", ())
        return {
            str(p["address"]): p["calibration_mode"] for p in parts if p.get("calibration_mode")
        }

    async def _resolve(
        self, session: AsyncSession, robot_id: Any
    ) -> tuple[GraphEntity, BusTarget, list[dict[str, Any]]]:
        """The robot, its adapter and, per motor, the part its bus row names (as this member)."""
        robot = await robot_root(session, self.project_id, robot_id)
        _, config = await read_entity_config(session, self.project_id, robot.id)
        refs = [b.device_ref for b in (config.identity if config else ()) if b.device_ref]
        refs = [ref for ref in refs if not ref.startswith(f"{PREFIX}:")]  # a robot computer
        if config is None or len(refs) != 1:
            raise self._refuse(_NO_SERVO_BUS)
        target = await bus_target(session, self.project_id, self.user_id, self.local, refs[0])
        if target.motors is None or (target.subject or {}).get("id") != str(robot.id):
            raise self._refuse("That adapter's motors are not this robot's.")
        rows = {r.address: r for r in config.bus_map if config.brain_of(r) == refs[0]}
        joints = []
        for motor in target.motors:  # ponytail: one read per motor; at most 32
            row = rows.get(str(motor.id))
            if row is None or row.part_entity_id is None:
                raise self._refuse(f"{motor.name} has no part to save a calibration on.")
            part = await hardware_entity(session, self.project_id, row.part_entity_id)
            entry, current = await read_entity_config(session, self.project_id, part.id)
            saved = current.component.calibration if current and current.component else None
            joints.append(
                {
                    "name": motor.name,
                    "id": motor.id,
                    "part_id": str(part.id),
                    "version": entry.config_version if entry else 0,
                    "mode": saved.mode.value if saved and saved.mode else None,
                }
            )
        return robot, target, joints

    # ---- the card

    def rows(self, stored: Mapping[str, Any]) -> list[dict[str, Any]]:
        rows = [
            _line_row(
                f"{j['name']} · ID {j['id']}",
                f"offset {j['homing_offset']} · range {j['range_min']}–{j['range_max']}"
                + (" · full turn" if j["full_turn"] else ""),
            )
            for j in stored["shown"]["joints"]
        ]
        if stored["shown"].get("device_label"):
            rows.append(_line_row("Device", stored["shown"]["device_label"]))
        rows.append(_line_row("Readings", stored["shown"]["origin"]))
        rows.append(_line_row("Each motor", "unlock its memory, write, read back, lock it again"))
        return rows

    def card(self, stored: dict[str, Any]) -> Card:
        shown = stored["shown"]
        joints = _counted(len(shown["joints"]), "joint")
        where = f" on {shown['device_label']}" if shown.get("device_label") else ""
        return Card(
            **fitted(
                {
                    "kind": "approval",
                    "title": "Approve: save this calibration",
                    "body": f"Homing offset and range for {joints}{where}. "
                    "Saved in .solus / environment / hardware and written to the motors.",
                    "more": "For each motor Solus unlocks its memory, writes the offset and "
                    "limits, reads them back and locks it again. Torque must be off. "
                    "Nothing is retried.",
                    "field": None,
                    "primary": "Save",
                    "secondary": "Redo",
                    "receipt": single_line(f"{shown['robot']['name']}: calibration saved", 160),
                }
            )
        )

    # ---- run: only what the card showed

    async def run(self, shown: Mapping[str, Any]) -> dict[str, Any]:
        joints = list(shown["joints"])
        target = await self._recheck(shown)
        routed = {"routed": await routed_delay(self, target) is not None}
        try:  # held until the motors are written: no routine can start in the gap
            release = ROUTINES.hold_bus(target.device_ref)
        except RoutineRefused:
            raise self._refuse(ROUTINE_MOVING_WORDS, ToolErrorCode.UNAVAILABLE) from None
        try:
            operation = str(shown["source"]).removeprefix(_OP_PREFIX)
            from_readings = str(shown["source"]).startswith(_OP_PREFIX)
            if from_readings:  # single use: a twin card parked from these readings finds them gone
                self._kept(operation, target)
            wrote, failed = await self._write_motors(target, joints)
        finally:
            release()
        saved = await self._save_configs(str(shown["source"]), joints, wrote, failed, routed)
        if from_readings and not failed:
            OPERATIONS.discard(operation)
        if failed:
            said = "; ".join(f"{name}: {why}" for name, why in failed.items())
            raise self._refuse(said, ToolErrorCode.TOOL_ERROR)
        return {"robot_id": shown["robot"]["id"], "joints": len(joints), "written": saved}

    async def _recheck(self, shown: Mapping[str, Any]) -> BusTarget:
        """The adapter and every part's version are what the card showed, or nothing is written."""
        with bind_scope(self.scope()):
            async with self.sessions() as session:
                _, target, now = await self._resolve(session, _uuid(shown["robot"]["id"]))
        card = shown["joints"]
        if target.identity != shown["identity"] or [(j["id"], j["part_id"]) for j in now] != [
            (j["id"], j["part_id"]) for j in card
        ]:
            raise self._refuse(_WRONG_ADAPTER, ToolErrorCode.UNAVAILABLE)
        if "route" not in shown or target.route != shown["route"]:  # another computer, or pre-P12
            raise self._refuse(CHANGED, ToolErrorCode.UNAVAILABLE)
        if [j["version"] for j in now] != [j["version"] for j in card]:
            raise self._refuse(CHANGED, ToolErrorCode.UNAVAILABLE)
        return target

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
        except DeviceBusyError as exc:
            raise self._refuse(busy_words(exc), ToolErrorCode.UNAVAILABLE) from None
        except Exception as exc:  # noqa: BLE001 — the adapter said no; nothing was written
            logger.error("calibration bus did not open: %s", type(exc).__name__, exc_info=exc)
            words = getattr(exc, "words", None)
            said = words if isinstance(words, str) else "Solus could not open the adapter."
            raise self._refuse(f"{single_line(said, 200)} Nothing was written.") from None

    async def _write_motors(
        self, target: BusTarget, joints: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], dict[str, str]]:
        handle = await self._open(target)
        wrote: list[dict[str, Any]] = []
        failed: dict[str, str] = {}
        try:
            for joint in joints:
                if _LATE in failed.values():
                    failed[joint["name"]] = _LATER
                    continue
                why = await self._apply(handle, joint)
                if why is None:
                    wrote.append(joint)
                else:
                    failed[joint["name"]] = why
        finally:
            await asyncio.to_thread(handle.close)
        return wrote, failed

    async def _apply(self, handle: Any, joint: dict[str, Any]) -> str | None:
        """None once the motor holds the values (read back); else why not, in Solus words."""
        servo = joint["id"]
        try:
            blocker = getattr(handle, "calibration_blocker", None)
            stopped = await asyncio.to_thread(blocker, servo) if callable(blocker) else None
            if stopped is not None:
                return f"{single_line(stopped, 200)} {_LEFT_ALONE}"
            torque = await asyncio.to_thread(handle.check, "torque_is_off", {"ids": [servo]})
            if not torque["ok"]:
                return f"{_TORQUE_FIRST} {_LEFT_ALONE}"
        except Exception as exc:  # noqa: BLE001 — logged by _bus_words
            return _bus_words(exc, wrote=False)
        values = {key: joint[key] for key in VALUE_KEYS}
        try:
            write = asyncio.to_thread(handle.apply_calibration, servo, values)
            done = await asyncio.wait_for(write, MOTOR_DEADLINE_S)
        except TimeoutError:
            return _LATE  # never retried; the motors after it are not written (_write_motors)
        except Exception as exc:  # noqa: BLE001 — logged by _bus_words
            return _bus_words(exc, wrote=True)
        return None if done["verified"] else f"It did not read back. {_MAY_HAVE_CHANGED}"

    async def _save_configs(
        self,
        source: str,
        joints: list[dict[str, Any]],
        wrote: list[dict[str, Any]],
        failed: dict[str, str],
        routed: dict[str, bool],
    ) -> int:
        """Each verified motor's part, at the version the card showed; one commit, one fan-out."""
        saved = 0
        versions: dict[str, int] = {}  # P12 review 3: the parts this run wrote, for R22
        with bind_scope(self.scope()):
            async with self.sessions() as session:
                for joint in wrote:
                    try:
                        await self._save_part(session, joint, source)
                        saved += 1
                        versions[str(joint["part_id"])] = int(joint["version"]) + 1
                    except APIError as exc:
                        logger.warning("calibration config not saved: %s", exc.message)
                        failed[joint["name"]] = (
                            "Its motor was written but its config was not saved: "
                            "it changed meanwhile."
                        )
                await bus_route.note_saved(session, self, versions, routed["routed"])
                counts = {"joints": len(joints), "written": saved, "failed": len(failed), **routed}
                await self._emit(session, [("hardware.calibration_saved", counts)])
                await session.commit()
        if saved:
            await self._publish(GraphChangeCounts(entities_updated=saved))
        return saved

    async def _save_part(self, session: AsyncSession, joint: dict[str, Any], source: str) -> None:
        part = await hardware_entity(session, self.project_id, _uuid(joint["part_id"]))
        _, current = await read_entity_config(session, self.project_id, part.id)
        await put_entity_config(
            session,
            self.project_id,
            part,
            calibrated_config(current, part.id, joint, source),
            expected_version=joint["version"],
            created_by=self.user_id,
        )
