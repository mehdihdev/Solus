"""SOLUSDEV-326 P8-T9 — `hardware.run_routine`: a short, bounded motion behind one approval card.

The model names a robot and a routine (jog, sweep, joint trajectory) or a sim Run to replay. Solus
derives everything else from stored sources: the caller's own live session, the joints' servo ids,
calibrated spans, config limits and the pose they are at now. `local.plan_routine` bounds the
request (above a cap it refuses, beyond a limit it clamps and shows `requested -> used`). The card
shows that plan; approval derives it all again, refuses if anything but the arm's pose changed (or
the pose moved more than 2 % of a span), files the Run first, starts the routine on the caller's
own session port and parks the server-driven running row (`hardware_routine_running`). Stop is that
row's reject. The routine's end stops the Run with the reason. Nothing here moves a servo itself.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Collection, Mapping
from typing import Any, ClassVar, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.agent.cards import fitted, single_line
from solus_api.agent.tools.hardware_bus_gate import BusCard, BusTarget, bus_refusal, bus_target
from solus_api.agent.tools.hardware_bus_names import DECIDING_CONFIRMATION, RUN_ROUTINE
from solus_api.agent.tools.hardware_card_words import _line_row, _uuid
from solus_api.agent.tools.hardware_routine_running import RoutineParking
from solus_api.agent.tools.hardware_routine_sim import sim_routine
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.agent.turn_context import current_conversation_id
from solus_api.contracts.action_gate import Card
from solus_api.core.errors import APIError
from solus_api.graph.findings import list_findings
from solus_api.graph.read_scope import bind_scope
from solus_api.hardware.config import HardwareConfig, unit_for_mode
from solus_api.hardware.routines import (
    ROUTINES,
    RUNS_FULL_WORDS,
    RoutineOperation,
    RoutineRefused,
)
from solus_api.hardware.runtime import brains_of, resolve_runtime_config
from solus_api.hardware.store import robot_root
from solus_api.livebench.findings.raised_fanout import RAISED, SEVERE, severe_ids
from solus_api.livebench.robot_link import bus_route
from solus_api.livebench.runs import service as runs_service
from solus_api.livebench.runs.models import RoutineRecord
from solus_api.livebench.sessions import SessionNotFoundError
from solus_api.models import GraphEntity, SolMode, User

logger = logging.getLogger("solus.agent.tools.hardware_routine")

LABEL_CAP: Final = 24
TITLE_WORDS: Final = 8
JOINTS_CAP: Final = 60
NOT_STARTED: Final = "not_started"
NO_SESSION: Final = (
    "Connect {robot} on Live Bench first: the run needs its live readings to stop safely."
)
#: Names no mode switch: the person has none since SOLUSDEV-327 (as modes.mode_refusal).
GUIDE_WORDS: Final = (
    "This turn only explains: Solus does not move hardware here. "
    "Describe the routine and its steps instead."
)
OPEN_FINDING: Final = (
    "Clear the open warning on {robot} first: Solus does not move it while one is open."
)
CHANGED: Final = "What this card showed has changed. Nothing moved."
DRIFT: Final = "The arm moved since this card; ask again."
DID_NOT_START: Final = "The routine did not start. Nothing moved."
RECORDING_FIRST: Final = (
    "Stop the recording of {robot} first: a routine files its own run. Nothing moved."
)
EVERY_JOINT: Final = "Put every joint this routine moves on Live Bench first."
NO_FRESH: Final = "{robot} has no fresh readings yet: wait a moment and ask again."
SIM_NOTE: Final = "Sim is evidence, not proof of safety."
_ID: Final = {"type": "string", "pattern": "^[0-9a-fA-F-]{36}$"}
_NUMBER: Final = {"type": "number"}
_SPEED: Final = {"type": "number", "exclusiveMinimum": 0}
_REQUEST_KEYS: Final = ("routine", "joint", "by", "speed", "sweep", "duration_s", "waypoints")
_SHAPES: Final = [
    {"properties": {"routine": {"const": "jog"}}, "required": ["routine", "joint", "by"]},
    {
        "properties": {"routine": {"const": "sweep"}},
        "required": ["routine", "sweep", "duration_s"],
    },
    {
        "properties": {"routine": {"const": "joint_trajectory"}},
        "required": ["routine", "duration_s", "waypoints"],
    },
    {"required": ["from_sim_run"], "not": {"required": ["routine"]}},
]
_POSITION: Final = {
    "type": "object",
    "properties": {"joint": _ID, "position": _NUMBER},
    "required": ["joint", "position"],
    "additionalProperties": False,
}
_WAYPOINT: Final = {
    "type": "object",
    "properties": {
        "t_s": _NUMBER,
        "positions": {"type": "array", "items": _POSITION, "maxItems": 8},  # MAX_ROUTINE_JOINTS
    },
    "required": ["t_s", "positions"],
    "additionalProperties": False,
}
_SWEEP: Final = {
    "type": "object",
    "properties": {"joint": _ID, "lower": _NUMBER, "upper": _NUMBER, "speed": _SPEED},
    "required": ["joint", "lower", "upper", "speed"],
    "additionalProperties": False,
}


def _is_bus_refusal(exc: BaseException) -> bool:
    return hasattr(exc, "reason") and hasattr(exc, "words")


def _joint_wire(
    part_id: str,
    label: str,
    servo: int,
    brain: HardwareConfig,
    pair: tuple[int, float, float] | None,
    live: Mapping[int, int],
) -> dict[str, Any]:
    """One joint as `local.plan_routine` reads it; an uncalibrated one has no span."""
    part = brain.parts.get(part_id)
    calibration = part.calibration if part is not None else None
    wire: dict[str, Any] = {"part_id": part_id, "label": label, "servo_id": servo}
    if part is None or calibration is None or pair is None:
        return {**wire, "unit": None, "span_lo": None, "span_hi": None, "start": None}
    _, zero, per = pair
    unit = unit_for_mode(calibration.mode)
    low, high = calibration.values.get("range_min"), calibration.values.get("range_max")
    ends = [] if low is None or high is None else sorted((v - zero) / per for v in (low, high))
    values = part.limits.values if part.limits is not None else {}
    return {
        **wire,
        "unit": unit,
        "span_lo": ends[0] if ends else None,
        "span_hi": ends[1] if ends else None,
        "start": (live[servo] - zero) / per if servo in live else None,
        "config_lo": values.get(f"position_min_{unit}"),
        "config_hi": values.get(f"position_max_{unit}"),
        "velocity_max": values.get("velocity_max"),
        "zero_tick": zero,
        "ticks_per_unit": per,
    }


def _title_form(plan: Mapping[str, Any]) -> str:
    """The card title's own words: Solus's, plus one label (untrusted text, cut)."""
    joints = plan["joints"]
    if plan.get("from_sim_run"):
        return "replay sim run"
    name = single_line(joints[0]["label"], LABEL_CAP)
    if plan["kind"] in ("jog", "sweep"):
        return f"{plan['kind']} {name}"
    return f"move {name}" if len(joints) == 1 else f"move {len(joints)} joints"


def _labels_line(plan: Mapping[str, Any]) -> str:
    names = ", ".join(single_line(j["label"], LABEL_CAP) for j in plan["joints"])
    return single_line(names, JOINTS_CAP)


class RunHardwareRoutine(BusCard):
    name = RUN_ROUTINE
    working_line = "Planning a short motion routine for the arm"
    consent = "Move the arm through the shown routine once, with Stop available"
    description = (
        "Move a robot's calibrated joints briefly, behind a card: jog {joint, by, speed?}, sweep "
        "{joint, lower, upper, speed}, joint_trajectory {duration_s, waypoints}, or from_sim_run. "
        "joint = part id. Needs robot_id."
    )
    params: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "robot_id": _ID,
            "routine": {"enum": ["jog", "sweep", "joint_trajectory"]},
            "joint": _ID,
            "by": _NUMBER,
            "speed": _SPEED,
            "sweep": _SWEEP,
            "duration_s": _NUMBER,
            "waypoints": {"type": "array", "items": _WAYPOINT, "maxItems": 16},  # MAX_WAYPOINTS
            "from_sim_run": _ID,
        },
        "required": ["robot_id"],
        "oneOf": _SHAPES,
        "additionalProperties": False,
    }
    timeout: ClassVar[float | None] = 30.0

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        project_id: uuid.UUID,
        user_id: uuid.UUID,
        local: Any,
        hub: Any,
        *,
        bench_sessions: Any,
        captures: Any,
        artifacts: Any,
        ttl_seconds: int = 3600,
    ) -> None:
        super().__init__(sessions, project_id, user_id, local, hub)
        self.bench_sessions, self.captures = bench_sessions, captures
        self.artifacts, self.ttl_seconds = artifacts, ttl_seconds

    # ---- plan (at park, and again at approval)

    def _refuse(
        self, words: str, code: ToolErrorCode = ToolErrorCode.INVALID_ARGS
    ) -> ToolException:
        return bus_refusal(self.project_id, self.user_id, None, words, code)

    async def plan(self, args: Mapping[str, Any]) -> dict[str, Any]:
        conversation = current_conversation_id()
        if conversation is None:
            raise self._refuse("A routine can only start inside a conversation.")
        shown, _ = await self._derive(dict(args))
        return {**shown, "conversation_id": str(conversation)}

    async def _derive(
        self, asked: dict[str, Any], starts: Mapping[str, float] | None = None
    ) -> tuple[dict[str, Any], dict[str, float]]:
        """`shown` and the live start pose of each joint. With `starts`, those are the start poses
        the plan is made from (the stored ones), so only the pose itself may differ at approval."""
        robot_id = _uuid(asked["robot_id"])
        with bind_scope(self.scope()):
            async with self.sessions() as session:
                robot = await self._robot(session, robot_id)
                await self._require_expert(session)
                name = single_line(robot.name, JOINTS_CAP)
                target, brain, live, bench = await self._arm(session, robot_id, name)
                wires = await self._wires(session, target, brain, live)
                shown = await self._plan_from(session, asked, wires, starts, robot_id, name)
                try:  # SOLUSDEV-330 P12: behind a computer the measured fit (R19, R5); here R22
                    delay = await bus_route.routine_fit(self.local, target, shown["plan"], live)
                    if delay is None:
                        await bus_route.calibrated_through(
                            session, self.project_id, self.user_id, brain, shown["plan"]["joints"]
                        )
                except bus_route.RouteRefusal as exc:
                    raise self._refuse(str(exc), exc.code) from None
        self._require_heard(shown["plan"], bench, name)  # at the plan and again at the launch
        shown.update(
            session_id=str(bench),
            device_ref=target.device_ref,
            device_label=target.device_label,
            asked=asked,
            route=target.route,
            **({"delay": delay} if delay else {}),
        )
        return shown, {k: float(w["start"]) for k, w in wires.items() if w["start"] is not None}

    async def _robot(self, session: AsyncSession, robot_id: uuid.UUID) -> GraphEntity:
        try:
            return await robot_root(session, self.project_id, robot_id)
        except APIError:
            raise self._refuse("No such robot.", ToolErrorCode.NOT_FOUND) from None

    async def _require_expert(self, session: AsyncSession) -> None:
        mode = await session.scalar(select(User.sol_mode).where(User.id == self.user_id))
        if mode is not SolMode.EXPERT:
            raise self._refuse(GUIDE_WORDS)

    def _active_real_sessions(self) -> list[Any]:
        # an app that bound no host (no live sessions) has none: the caller is told to connect
        if self.bench_sessions is None:
            return []
        return list(self.bench_sessions.list(self.project_id, status="active", mode="real"))

    async def _arm(
        self, session: AsyncSession, robot_id: uuid.UUID, name: str
    ) -> tuple[BusTarget, HardwareConfig, dict[int, int], uuid.UUID]:
        """The gate's target, the brain on it, the live ticks and the caller's session."""
        brains = brains_of(await resolve_runtime_config(session, self.project_id, robot_id))
        live: dict[str, uuid.UUID] = {
            str((s.device or {}).get("device_ref")): s.id
            for s in self._active_real_sessions()
            if s.robot_entity_id == robot_id and s.status == "active"
        }
        refs = bus_route.routed_refs(brains)  # SOLUSDEV-330 P12 (D1): a bus behind a robot computer
        if refs and self.bench_sessions is not None:
            robots = set(live.values())
            for sid, held in self.bench_sessions.holders(self.project_id, self.user_id, refs):
                live.update({r: sid for r in held if sid in robots and r not in live})
        bound = [b for b in brains if b.identity is not None]
        bound = bus_route.bus_brains(bound)  # an adapter behind a computer, never the computer
        mine = [b for b in bound if b.identity is not None and b.identity.device_ref in live]
        chosen = (mine or bound)[:1]
        if not chosen or chosen[0].identity is None:
            raise self._refuse(NO_SESSION.format(robot=name), ToolErrorCode.UNAVAILABLE)
        pick, ref = chosen[0], chosen[0].identity.device_ref
        target = await bus_target(session, self.project_id, self.user_id, self.local, ref)
        if not mine or (target.subject or {}).get("id") != str(robot_id):
            raise self._refuse(NO_SESSION.format(robot=name), ToolErrorCode.UNAVAILABLE)
        return target, pick, await self._ticks(ref, name, target.route), live[ref]

    async def _ticks(self, ref: str, name: str, route: Any = None) -> dict[int, int]:
        facade = bus_route.local_for(self.local, route)  # SOLUSDEV-330 P12: behind a computer
        try:
            ticks = await asyncio.to_thread(
                facade.live_ticks, ref, project_id=self.project_id, user_id=self.user_id
            )
        except Exception as exc:
            if not _is_bus_refusal(exc):
                raise
            words = NO_SESSION.format(robot=name)
            raise self._refuse(words, ToolErrorCode.UNAVAILABLE) from None
        if ticks is None:
            raise self._refuse(NO_FRESH.format(robot=name), ToolErrorCode.UNAVAILABLE)
        return dict(ticks)

    async def _wires(
        self, session: AsyncSession, target: BusTarget, brain: HardwareConfig, live: dict[int, int]
    ) -> dict[str, dict[str, Any]]:
        pairs = await asyncio.to_thread(self.local.tick_pairs, target.driver_id, brain)
        rows = [r for r in brain.bus_map if r.part_entity_id is not None]
        names = {
            e.id: e.name
            for e in await session.scalars(
                select(GraphEntity).where(
                    GraphEntity.project_id == self.project_id,
                    GraphEntity.id.in_([r.part_entity_id for r in rows]),
                )
            )
        }
        wires = {}
        for row in rows:
            key = str(row.part_entity_id)
            label = single_line(names.get(uuid.UUID(key), key), LABEL_CAP)
            servo = pairs[key][0] if key in pairs else int(row.address)
            wires[key] = _joint_wire(key, label, servo, brain, pairs.get(key), live)
        return wires

    async def _plan_from(
        self,
        session: AsyncSession,
        asked: Mapping[str, Any],
        wires: dict[str, dict[str, Any]],
        starts: Mapping[str, float] | None,
        robot_id: uuid.UUID,
        name: str,
    ) -> dict[str, Any]:
        if starts is not None:
            wires = {k: {**w, "start": starts.get(k, w["start"])} for k, w in wires.items()}
        sim = None
        if (run := asked.get("from_sim_run")) is not None:
            sim = await sim_routine(
                session,
                self.artifacts,
                project_id=self.project_id,
                user_id=self.user_id,
                robot_id=robot_id,
                run_id=_uuid(run),
                joints=wires,
                ttl_seconds=self.ttl_seconds,
            )
        request = sim.request if sim else {k: asked[k] for k in _REQUEST_KEYS if k in asked}
        planned = await asyncio.to_thread(
            self.local.plan_routine, request, list(wires.values()), sim.from_sim if sim else None
        )
        if "refusal" in planned:
            raise self._refuse(str(planned["refusal"]))
        await self._require_clear(session, robot_id, name)
        self._require_run_slot()
        return {
            "robot_id": str(robot_id),
            "robot_name": name,
            "plan": json.loads(json.dumps(planned["plan"])),
            "summary": planned["summary"],
            "rows": planned["rows"],
            "predicted": [list(row) for row in sim.rows] if sim else [],
            "sim": sim is not None,
        }

    async def _require_clear(self, session: AsyncSession, robot_id: uuid.UUID, name: str) -> None:
        open_ones, _ = await list_findings(
            session, self.project_id, severities=SEVERE, robot=robot_id, limit=1
        )
        if open_ones:
            raise self._refuse(OPEN_FINDING.format(robot=name), ToolErrorCode.UNAVAILABLE)

    def _require_heard(self, plan: Mapping[str, Any], bench: uuid.UUID, name: str) -> None:
        try:  # what the caller's session listens to: its resolved parts, as the evaluator judges
            if self.bench_sessions.owner_of(self.project_id, bench) != self.user_id:
                raise SessionNotFoundError(str(bench))  # a teammate's session is not judged
            heard = {str(part) for part in self.bench_sessions.roots_of(self.project_id, bench)}
        except SessionNotFoundError:
            raise self._refuse(NO_SESSION.format(robot=name), ToolErrorCode.UNAVAILABLE) from None
        if any(joint["part_id"] not in heard for joint in plan["joints"]):
            raise self._refuse(EVERY_JOINT, ToolErrorCode.UNAVAILABLE)

    def _require_run_slot(self) -> None:
        if _live_run_count(self.captures, self.project_id, None) >= runs_service.MAX_PROJECT_RUNS:
            raise self._refuse(RUNS_FULL_WORDS, ToolErrorCode.UNAVAILABLE)

    # ---- the card

    def rows(self, stored: Mapping[str, Any]) -> list[dict[str, Any]]:
        shown = stored["shown"]
        rows = [_line_row(r["label"], r["after"], r.get("before")) for r in shown["rows"]]
        if shown.get("device_label"):
            rows.insert(0, _line_row("Device", shown["device_label"]))
        return rows + [_line_row(label, text) for label, text in shown["predicted"]]

    def card(self, stored: dict[str, Any]) -> Card:
        shown = stored["shown"]
        plan = shown["plan"]
        title = " ".join(f"Approve: {_title_form(plan)}".split()[:TITLE_WORDS])
        where = f" ({shown['device_label']})" if shown.get("device_label") else ""
        body = (
            f"{single_line(shown['robot_name'], JOINTS_CAP)}{where}: {_labels_line(plan)} "
            f"· {float(plan['duration_s']):g} s. This moves the arm."
        )
        if shown["sim"]:
            body += f"\n{SIM_NOTE}"
        more = "Solus checks again on approval, writes every move itself, and Stop holds the arm."
        return Card(
            **fitted(
                {
                    "kind": "approval",
                    "title": title,
                    "body": body,
                    "more": more,
                    "primary": "Move the arm",
                    "secondary": "Cancel",
                    "receipt": "",
                }
            )
        )

    # ---- approval

    async def run(self, shown: Mapping[str, Any]) -> dict[str, Any]:
        stored = json.loads(json.dumps(shown))
        starts = {j["part_id"]: float(j["start"]) for j in stored["plan"]["joints"]}
        again, live = await self._derive(dict(stored["asked"]), starts)
        again["conversation_id"] = stored["conversation_id"]
        again.pop("delay", None)  # SOLUSDEV-330 P12: measured again; only the route must match
        stored.pop("delay", None)
        if json.loads(json.dumps(again)) != stored:
            raise self._refuse(CHANGED, ToolErrorCode.UNAVAILABLE)
        if _start_moved(stored["plan"], live):
            raise self._refuse(DRIFT, ToolErrorCode.UNAVAILABLE)
        run_id = await self._file_run(stored)
        maybe_moved: list[bool] = []  # a runner may exist: the Run closes "stopped", not unstarted
        try:
            started = await self._start(stored, run_id, maybe_moved)
        except BaseException as exc:
            await _close_run(self, run_id, "stopped" if maybe_moved else NOT_STARTED)
            if isinstance(exc, RoutineRefused):
                raise self._refuse(exc.words, ToolErrorCode.UNAVAILABLE) from None
            if isinstance(exc, ToolException | asyncio.CancelledError):
                raise
            logger.exception("routine did not start project=%s", self.project_id)
            raise self._refuse(DID_NOT_START, ToolErrorCode.UNAVAILABLE) from exc
        # the motion is registered: nothing from here on may close its Run as not started
        await self._announce(stored)
        return started

    async def _file_run(self, stored: Mapping[str, Any]) -> uuid.UUID:
        plan = stored["plan"]
        record = RoutineRecord(
            kind=plan["kind"],
            args={k: v for k, v in stored["asked"].items() if k != "robot_id"},
            bounds={
                "duration_s": plan["duration_s"],
                "joints": [
                    {k: j[k] for k in ("part_id", "lower", "upper", "speed", "unit", "bound")}
                    for j in plan["joints"]
                ],
            },
            torque_limit_fraction=plan["torque_limit_fraction"],
            approver_id=self.user_id,
            confirmation_id=self._confirmation_id(),
            from_sim_run=plan.get("from_sim_run"),
        )
        async with self.sessions() as session:
            try:
                info = await runs_service.start_run(
                    session,
                    project_id=self.project_id,
                    user_id=self.user_id,
                    robot_id=_uuid(stored["robot_id"]),
                    session_id=_uuid(stored["session_id"]),
                    name=single_line(f"Routine: {stored['summary']}", 120),
                    bench_sessions=self.bench_sessions,
                    captures=self.captures,
                    artifacts=self.artifacts,
                    routine=record,
                )
                await session.commit()
            except APIError as exc:
                await session.rollback()
                raise self._run_refusal(exc, stored["robot_name"]) from None
            except Exception:
                await session.rollback()
                raise
        return uuid.UUID(str(info.id))

    def _run_refusal(self, exc: APIError, robot: str) -> ToolException:
        if exc.code == "run_limit":
            return self._refuse(RUNS_FULL_WORDS, ToolErrorCode.UNAVAILABLE)
        if exc.code == "already_recording":
            return self._refuse(RECORDING_FIRST.format(robot=robot), ToolErrorCode.UNAVAILABLE)
        if exc.code in ("not_found", "session_inactive"):
            return self._refuse(NO_SESSION.format(robot=robot), ToolErrorCode.UNAVAILABLE)
        logger.warning("run refused project=%s code=%s", self.project_id, exc.code)
        return self._refuse(DID_NOT_START, ToolErrorCode.UNAVAILABLE)

    def _confirmation_id(self) -> str:
        """The card being approved: the decide route binds its id around the approve path."""
        found = DECIDING_CONFIRMATION.get()
        if found is None:
            logger.error(
                "a routine approval carried no confirmation id project=%s", self.project_id
            )
            raise self._refuse(DID_NOT_START, ToolErrorCode.UNAVAILABLE)
        return found

    async def _launch(self, op: RoutineOperation, stored: Mapping[str, Any]) -> Any:
        """Start the runner thread; the reservation outlives a cancel until the thread returns."""
        task = asyncio.ensure_future(
            asyncio.to_thread(
                bus_route.local_for(self.local, stored.get("route")).start_routine,
                stored["device_ref"],
                stored["plan"],
                project_id=self.project_id,
                user_id=self.user_id,
            )
        )
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            task.add_done_callback(lambda done: self._orphan(op, done))
            raise
        except Exception as exc:  # SOLUSDEV-330 P12: a routed start's refusal says why
            ROUTINES.release(op)
            words = getattr(exc, "words", None) if _is_bus_refusal(exc) else None
            if words is not None and stored.get("route") is not None:
                raise self._refuse(str(words), ToolErrorCode.UNAVAILABLE) from None
            raise
        except BaseException:
            ROUTINES.release(op)
            raise

    @staticmethod
    def _orphan(op: RoutineOperation, done: asyncio.Future[Any]) -> None:
        """A start whose caller was cancelled: stop the runner it returns, free the reservation."""
        ROUTINES.release(op)
        if not done.cancelled() and done.exception() is None:
            try:
                done.result().stop("stopped")
            except Exception:
                logger.exception("stopping an orphaned routine failed")

    async def _start(
        self, stored: Mapping[str, Any], run_id: uuid.UUID, maybe_moved: list[bool]
    ) -> dict[str, Any]:
        robot_id, project = _uuid(stored["robot_id"]), self.project_id

        async def heard(robot: uuid.UUID, ids: list[uuid.UUID]) -> None:
            await ROUTINES.on_raised(project, robot, ids)

        off = RAISED.listen(project, robot_id, heard)
        plan = {**stored["plan"], "summary": stored["summary"], "robot_name": stored["robot_name"]}
        try:
            # admit first: a refusal writes and moves nothing
            op = await ROUTINES.reserve(
                plan,
                project_id=project,
                user_id=self.user_id,
                conversation_id=stored["conversation_id"],
                robot_id=robot_id,
                device_ref=stored["device_ref"],
                run_id=str(run_id),
                callbacks=_Callbacks(self, run_id, off),
            )
            try:
                handle = await self._launch(op, stored)
            except asyncio.CancelledError:
                maybe_moved.append(True)  # the runner thread cannot be recalled; it is stopped
                raise
            maybe_moved.append(True)
            await ROUTINES.attach(op, handle)
        except BaseException:
            off()
            raise
        return {"routine_id": op.id, "run_id": str(run_id)}

    async def _announce(self, stored: Mapping[str, Any]) -> None:
        """The counts-only start event; its failure never undoes a routine that is moving."""
        plan = stored["plan"]
        payload = {
            "kind": plan["kind"],
            "joints": len(plan["joints"]),
            "duration_s": plan["duration_s"],
            "from_sim": bool(stored["sim"]),
            "routed": stored.get("route") is not None,  # SOLUSDEV-330 P12
        }
        try:
            async with self.sessions() as session:
                await self._emit(session, [("hardware.routine_started", payload)])
                await session.commit()
        except Exception:
            logger.exception("routine_started event failed project=%s", self.project_id)


def _start_moved(plan: Mapping[str, Any], live: Mapping[str, float]) -> bool:
    from livebench.recognition.active import START_DRIFT_FRACTION  # lazy, as above

    return any(
        j["part_id"] in live
        and abs(live[j["part_id"]] - j["start"]) > START_DRIFT_FRACTION * j["span"]
        for j in plan["joints"]
    )


def _live_run_count(captures: Any, project_id: Any, leave_out: str | None) -> int:
    return sum(
        1
        for c in captures.active.values()
        if str(c.project_id) == str(project_id) and str(c.info.id) != leave_out
    )


async def _close_run(tool: RunHardwareRoutine, run_id: uuid.UUID, reason: str) -> None:
    """Stop the routine's Run with `reason`; a failure is logged, never raised over the end."""
    try:
        async with tool.sessions() as session:
            await runs_service.stop_run(
                session,
                project_id=tool.project_id,
                run_id=run_id,
                captures=tool.captures,
                artifacts=tool.artifacts,
                ttl=tool.ttl_seconds,
                user_id=tool.user_id,
                end_reason=reason,
            )
            await session.commit()
    except Exception:
        logger.exception("stopping the routine's run failed run=%s reason=%s", run_id, reason)


class _Callbacks(RoutineParking):
    """The registry's callback set: the running row, findings, the run count, the Run's end."""

    def __init__(self, tool: RunHardwareRoutine, run_id: uuid.UUID, unsubscribe: Any) -> None:
        super().__init__(tool.sessions)
        self.tool, self.run_id, self.unsubscribe = tool, run_id, unsubscribe

    async def is_severe(self, op: RoutineOperation, ids: Collection[Any]) -> bool:
        return bool(await severe_ids(self.sessions, uuid.UUID(str(op.project_id)), ids))

    async def active_runs(self, project_id: Any, run_id: str) -> int:
        return _live_run_count(self.tool.captures, project_id, run_id)

    async def on_end(self, op: RoutineOperation, reason: str, detail: str | None) -> None:
        if callable(revoke := getattr(op.handle, "revoke", None)):
            revoke()  # SOLUSDEV-330 P12: a routed run's motion permit ends before anything else
        detail = bus_route.BR_SLOW_LINK if reason == "slow_link" and not detail else detail
        self.unsubscribe()
        try:
            await super().on_end(op, reason, detail)
        finally:
            await _close_run(self.tool, self.run_id, reason)
