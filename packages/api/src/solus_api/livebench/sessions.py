"""Bench sessions (SOLUSDEV-72): the server-side lifecycle of a local connection.

The route that `stream_live.py` promised — a session owns one tappable
LiveConnection, tees every pumped packet into the project's `TelemetryPlumbing`
(the existing §2.13 ingest sink; there is no second telemetry path), and exposes
start/list/detail/stop. State is in-memory and project-keyed, like the bench
event ring: live ephemeral lifecycle, no durable history by decision.

Tenant binding (§7): the tap closes over the ctx-derived `project_id` — never
anything a packet claims — so a stream can only ever feed its own project. The
manager knows nothing about providers; the router hands it an `open_conn`
closure built from `livebench.local` (loaded via `load_local`, an OPTIONAL
runtime import: the package arrow points livebench → solus-api, so a server
without livebench simply reports local sources unavailable).

The device exceptions are defined HERE, not in livebench, for the same reason:
the router must catch them without importing livebench; `livebench.local`
imports and raises them along the legal dependency direction.
"""

import asyncio
import importlib
import importlib.util
import logging
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from types import ModuleType
from typing import Any, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, ValidationError

from solus_api.agent.interfaces import TelemetryWindow, TelemetryWindowSummary
from solus_api.connectors.live import BatchCallback, LiveStatus
from solus_api.graph.packet import TelemetryPacket
from solus_api.graph.read_scope import system_view
from solus_api.graph.telemetry import TelemetryPlumbing
from solus_api.hardware.config import TelemetryChannel
from solus_api.models import utcnow

logger = logging.getLogger(__name__)

DEFAULT_MAX_ACTIVE_PER_PROJECT = 4
DEFAULT_ENDED_KEPT = 32
DEFAULT_DEVICE_IDS_KEPT = 64
DEFAULT_WINDOW_SECONDS = 1.0
#: SOLUSDEV-321 P2-T3: channels a robot session remembers per resolved part (the evaluator's
#: reads), and how long a stop waits for the session's window evaluator once it is cancelled.
DEFAULT_CHANNELS_KEPT = 32
EVALUATOR_STOP_SECONDS = 5.0


def _presentable(value: object) -> bool:
    """A `channel_display` entry a configured channel could have declared."""
    if not isinstance(value, dict) or not value or not set(value) <= {"display", "range"}:
        return False
    try:
        TelemetryChannel.model_validate({"name": "channel", **value})
    except ValidationError:
        return False
    return True


class TooManySessionsError(Exception):
    """The per-project active-session cap is hit — stop one first."""


class SessionNotFoundError(Exception):
    """No such session in this project (or not your project — same answer)."""


class SessionStillStartingError(Exception):
    """The session's connection is still opening; stop it once it lands."""


class DeviceNotFoundError(Exception):
    """No currently-enumerated device matches the requested identity."""


class AmbiguousDeviceError(Exception):
    """More than one device matches — refuse and show candidates, never guess."""

    def __init__(self, candidates: list[Any]) -> None:
        super().__init__(f"{len(candidates)} devices share this identity")
        self.candidates = candidates


#: What holds a serial device in the local runner (SOLUSDEV-326, livebench's serial owner).
SerialPurpose = Literal["session", "interrogation", "upload", "chip_read", "bus_operation"]
_HELD_BY: dict[str, str] = {
    "session": "a Live Bench session has it open",
    "interrogation": "Solus is listening to it",
    "upload": "firmware is being uploaded to it",
    "chip_read": "its chip is being read",
    "bus_operation": "a guided hardware step is using it",
}


_ANOTHER_PROGRAM = (
    "Another program is using this port. Close it (for example a serial monitor), then try again."
)
_PROGRAM_MAX_CHARS = 64


def _one_line(text: str | None) -> str | None:
    """Untrusted text as one printable line of at most 64 characters, or None when empty."""
    cleaned = " ".join("".join(c if c.isprintable() else " " for c in text or "").split())
    return cleaned[:_PROGRAM_MAX_CHARS].rstrip() or None


class DeviceBusyError(Exception):
    """Something else has the device open — busy is never silence (SOLUSDEV-326). `holder` names
    what, for the caller's own holder (the same member, in the same project); None for anyone
    else's — a teammate's, another project's, another program's — which is never named."""

    def __init__(
        self,
        device_ref: str,
        holder: SerialPurpose | None,
        program: str | None = None,
        *,
        another_program: bool = False,
    ) -> None:
        """`another_program`: a program outside Solus holds the port (not a teammate's holder,
        which stays unnamed); `program` names it when known — untrusted text, reduced to one
        printable line. Both only apply when `holder` is None."""
        self.program = _one_line(program) if holder is None else None
        if holder is not None:
            message = f"{device_ref} is busy: {_HELD_BY.get(holder, 'something else has it open')}."
        elif self.program:
            message = f"{self.program} is using this port. Close it, then try again."
        elif another_program:
            message = _ANOTHER_PROGRAM
        else:
            message = f"{device_ref} is busy: something else has it open."
        super().__init__(message)
        self.device_ref, self.holder = device_ref, holder

    def details(self) -> list[dict[str, str | None]]:
        return [{"device_ref": self.device_ref, "holder": self.holder, "program": self.program}]


def load_local() -> ModuleType | None:
    """The livebench local-source catalog, when installed on this server."""
    if importlib.util.find_spec("livebench") is None:
        return None
    return importlib.import_module("livebench.local")


class SessionObserver(Protocol):
    def add(self, packet: TelemetryPacket) -> list[dict[str, Any]]: ...


@dataclass(frozen=True)
class SessionView:
    """What a robot session's window evaluator reads (SOLUSDEV-321 P2-T3): the ids that bind the
    session — server-side, never anything a packet claims — and, LIVE as its packets resolve,
    each part with the event time of the first sample the session saw on each of its channels."""

    project_id: UUID
    session_id: UUID
    robot_entity_id: UUID
    owner_user_id: UUID | None
    parts: Mapping[UUID, Mapping[str, datetime]]
    #: SOLUSDEV-322 P5-T3: a simulated session — its findings say so in their evidence.
    sim: bool = False


class SessionEvaluator(Protocol):
    """What the manager starts on a robot session and cancels when the session ends."""

    def start(self, view: SessionView) -> asyncio.Task[None]: ...


class TappableConnection(Protocol):
    """The LiveConnection surface a session drives, plus the packet tap
    (structurally `PacketStreamLiveConnection` — no livebench import needed)."""

    tap: Callable[[TelemetryPacket], Awaitable[None]] | None

    async def subscribe(self, window: TelemetryWindow) -> str: ...

    def on_batch(self, handle: str, callback: BatchCallback) -> None: ...

    def status(self) -> LiveStatus: ...

    async def aclose(self) -> None: ...


async def drain_task(task: asyncio.Future[Any]) -> Any:
    """Finish owned resource cleanup even when its caller receives cancellation again."""
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            continue
        except Exception:
            break
    return task.result()


async def _acquire_connection(
    open_conn: Callable[[], Awaitable[TappableConnection]],
) -> TappableConnection:
    """Retain acquisition through cancellation, including non-cancellable worker threads."""
    opening = asyncio.ensure_future(open_conn())
    try:
        return await asyncio.shield(opening)
    except asyncio.CancelledError:
        try:
            connection = await drain_task(opening)
        except Exception as exc:
            logger.debug("cancelled connection acquisition failed: %s", type(exc).__name__)
        else:
            await drain_task(asyncio.ensure_future(connection.aclose()))
        raise


class BenchSessionOut(BaseModel):
    """Wire shape of one bench session (frozen contract with the desktop)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    mode: Literal["sim", "real"]
    provider: str
    status: Literal["starting", "active", "ended"]
    link: str
    label: str
    created_at: datetime
    ended_at: datetime | None
    device: dict[str, Any] | None
    device_ids: list[str]
    counts: dict[str, int]
    last_summary: dict[str, Any] | None
    robot_entity_id: UUID | None = None


@dataclass
class _Session:
    id: UUID
    project_id: UUID
    mode: Literal["sim", "real"]
    provider: str
    label: str
    created_at: datetime
    device: dict[str, Any] | None = None
    conn: TappableConnection | None = None  # None while starting
    ended_at: datetime | None = None
    ingested: int = 0
    unresolved: int = 0
    device_ids: dict[str, None] = field(default_factory=dict)  # insertion-ordered set
    last_summary: TelemetryWindowSummary | None = None
    robot_entity_id: UUID | None = None
    owner_user_id: UUID | None = None
    #: SOLUSDEV-326: False for a part bound on its own — its session names it, judges nothing
    evaluate: bool = True
    evaluator_task: asyncio.Task[None] | None = None
    #: robot sessions only: resolved part → channel → the event time the session first saw it
    parts: dict[UUID, dict[str, datetime]] = field(default_factory=dict)
    #: sim sessions only (P5-T3): each resolved part looked up once → its robot, or None
    tried_parts: dict[UUID, UUID | None] = field(default_factory=dict)

    def out(self, *, device_ids_kept: int) -> BenchSessionOut:
        if self.ended_at is not None:
            status: Literal["starting", "active", "ended"] = "ended"
            link = LiveStatus.DISCONNECTED.value
        elif self.conn is None:
            status = "starting"
            link = LiveStatus.DISCONNECTED.value
        else:
            status = "active"
            link = self.conn.status().value
        return BenchSessionOut(
            id=self.id,
            mode=self.mode,
            provider=self.provider,
            status=status,
            link=link,
            label=self.label,
            created_at=self.created_at,
            ended_at=self.ended_at,
            device=self.device,
            device_ids=sorted(list(self.device_ids)[:device_ids_kept]),
            counts={"ingested": self.ingested, "unresolved": self.unresolved},
            last_summary=(self.last_summary.model_dump(mode="json") if self.last_summary else None),
            robot_entity_id=self.robot_entity_id,
        )


async def _stop_evaluator(session: _Session) -> None:
    """Cancel the session's window evaluator and give it `EVALUATOR_STOP_SECONDS` to finish."""
    task = session.evaluator_task
    if task is None:
        return
    task.cancel()
    finished, _ = await asyncio.wait({task}, timeout=EVALUATOR_STOP_SECONDS)
    if not finished:
        logger.warning(
            "window evaluator did not stop within %ss: project=%s session=%s",
            EVALUATOR_STOP_SECONDS,
            session.project_id,
            session.id,
        )


class SessionManager:
    """In-memory, project-keyed bench sessions over tappable LiveConnections."""

    def __init__(
        self,
        plumbing: TelemetryPlumbing,
        *,
        max_active_per_project: int = DEFAULT_MAX_ACTIVE_PER_PROJECT,
        ended_kept: int = DEFAULT_ENDED_KEPT,
        device_ids_kept: int = DEFAULT_DEVICE_IDS_KEPT,
        observer_factory: Callable[[], SessionObserver] | None = None,
        event_sink: Callable[[UUID, dict[str, Any], UUID | None], None] | None = None,
        evaluator_factory: Callable[[SessionView], SessionEvaluator] | None = None,
        robot_of_part: Callable[[UUID, UUID], Awaitable[UUID | None]] | None = None,
    ) -> None:
        self._plumbing = plumbing
        self._observer_factory = observer_factory
        self._evaluator_factory = evaluator_factory
        self._robot_of_part = robot_of_part
        self._event_sink = event_sink
        self._cap = max_active_per_project
        self._device_ids_kept = device_ids_kept
        self._active: dict[UUID, dict[UUID, _Session]] = {}
        self._ended: dict[UUID, deque[_Session]] = {}
        self._ended_kept = ended_kept
        self._starting: set[asyncio.Task[Any]] = set()
        self._closing = False
        self.on_ended: Callable[[UUID, UUID], Awaitable[None]] | None = None
        self._ending: dict[UUID, asyncio.Task[None]] = {}

    async def start(
        self,
        project_id: UUID,
        *,
        mode: Literal["sim", "real"],
        provider: str,
        label: str,
        open_conn: Callable[[], Awaitable[TappableConnection]],
        window_seconds: float = DEFAULT_WINDOW_SECONDS,
        device: dict[str, Any] | None = None,
        robot_entity_id: UUID | None = None,
        owner_user_id: UUID | None = None,
        evaluate: bool = True,
    ) -> BenchSessionOut:
        if self._closing:
            raise RuntimeError("Session manager is shutting down")
        await self._sweep_dead(project_id)
        if self._closing:
            raise RuntimeError("Session manager is shutting down")
        active = self._active.setdefault(project_id, {})
        if len(active) >= self._cap:
            raise TooManySessionsError(f"{self._cap} sessions already active in this project")
        # Reserve synchronously — no await between the cap check and the insert,
        # so two concurrent starts cannot both pass the cap on one event loop.
        session = _Session(
            id=uuid.uuid4(),
            project_id=project_id,
            mode=mode,
            provider=provider,
            label=label,
            created_at=utcnow(),
            device=device,
            robot_entity_id=robot_entity_id,
            owner_user_id=owner_user_id,
            evaluate=evaluate,
        )
        active[session.id] = session
        task = asyncio.current_task()
        assert task is not None
        self._starting.add(task)
        conn: TappableConnection | None = None
        try:
            # SOLUSDEV-326: the pump, the tap and the evaluator outlive the request that starts
            # them and copy its ContextVars; they ingest and judge in the system view.
            with system_view():
                conn = await _acquire_connection(open_conn)
                if self._closing or session.ended_at is not None or task.cancelling():
                    raise asyncio.CancelledError
                conn.tap = self._tap_for(session)
                handle = await conn.subscribe(TelemetryWindow(duration_seconds=window_seconds))
                if self._closing or session.ended_at is not None or task.cancelling():
                    raise asyncio.CancelledError
                conn.on_batch(handle, self._summary_sink(session))
                session.evaluator_task = self._start_evaluator(session)
        except BaseException:
            active.pop(session.id, None)  # a failed start never holds a slot
            if conn is not None:
                try:
                    await drain_task(asyncio.ensure_future(conn.aclose()))
                except Exception:
                    logger.warning("failed session connection cleanup: session=%s", session.id)
            raise
        finally:
            self._starting.discard(task)
        session.conn = conn
        logger.info(
            "bench session started: project=%s session=%s provider=%s",
            project_id,
            session.id,
            provider,
        )
        return session.out(device_ids_kept=self._device_ids_kept)

    def channel_roles(self, project_id: UUID, device_id: str) -> dict[str, str]:
        """Read exact plugin evidence only for a device observed in this active project session."""
        return self._declared(
            project_id, device_id, "channel_roles", lambda role: role in ("primary", "diagnostic")
        )

    def channel_display(self, project_id: UUID, device_id: str) -> dict[str, dict[str, Any]]:
        """The config's per-channel display and display range (SOLUSDEV-326), read like roles."""
        return self._declared(project_id, device_id, "channel_display", _presentable)

    def _declared(
        self, project_id: UUID, device_id: str, fact: str, valid: Callable[[Any], bool]
    ) -> dict[str, Any]:
        """One device-fact table's entries for a device observed in this project's active
        sessions: malformed entries dropped, a name two sessions disagree on left out."""
        candidates: list[dict[str, Any]] = []
        for session in self._active.get(project_id, {}).values():
            if session.conn is None or device_id not in session.device_ids:
                continue
            facts = getattr(session.conn, "device_facts", None)
            table = facts.get(fact) if isinstance(facts, dict) else None
            declared = table.get(device_id) if isinstance(table, dict) else None
            candidates.append(
                {
                    name: value
                    for name, value in declared.items()
                    if isinstance(name, str) and valid(value)
                }
                if isinstance(declared, dict)
                else {}
            )
        if not candidates:
            return {}
        return {
            name: value
            for name, value in candidates[0].items()
            if all(other.get(name) == value for other in candidates[1:])
        }

    def _tap_for(self, session: _Session) -> Callable[[TelemetryPacket], Awaitable[None]]:
        # Closes over the ctx-derived project id — never packet content (§7).
        project_id = session.project_id
        observer = self._observer_factory() if self._observer_factory else None

        async def tap(packet: TelemetryPacket) -> None:
            nonlocal observer
            if len(session.device_ids) < self._device_ids_kept:
                session.device_ids.setdefault(packet.device_id)
            result = await self._plumbing.ingest(
                project_id,
                packet,
                session_id=session.id,
                source=session.provider if session.mode == "sim" else None,
            )
            if observer is not None and self._event_sink is not None:
                try:
                    for event in observer.add(packet)[:128]:
                        # SOLUSDEV-326: attributed as this session resolved its packet.
                        mine = event.get("device_id") == packet.device_id
                        self._event_sink(project_id, event, result.entity_id if mine else None)
                except Exception:
                    observer = None
                    logger.warning("session observer unavailable: session=%s", session.id)
            if result.entity_id is None:
                session.unresolved += 1
            else:
                session.ingested += 1
                if session.mode == "sim":
                    await self._adopt_robot(session, result.entity_id)
                if session.robot_entity_id is not None:
                    self._note_part(session, result.entity_id, packet)

        return tap

    async def _adopt_robot(self, session: _Session, part_id: UUID) -> None:
        """P5-T3: a sim session binds to the robot of its first resolved part and starts the
        evaluator; a part of a second robot un-binds it — one session judges one robot or none.
        Each part is looked up once; a lookup that fails binds nothing."""
        if self._robot_of_part is None or part_id in session.tried_parts:
            return
        session.tried_parts[part_id] = None
        try:
            robot = await self._robot_of_part(session.project_id, part_id)
        except Exception:
            logger.warning(
                "robot lookup failed: project=%s session=%s", session.project_id, session.id
            )
            return
        if robot is None:
            return
        session.tried_parts[part_id] = robot
        robots = {found for found in session.tried_parts.values() if found is not None}
        if len(robots) == 1 and session.robot_entity_id is None:
            session.robot_entity_id = robot
            session.evaluator_task = self._start_evaluator(session)
        elif len(robots) > 1 and session.robot_entity_id is not None:
            logger.warning(
                "sim session streams parts of two robots; adopting none: project=%s session=%s",
                session.project_id,
                session.id,
            )
            session.robot_entity_id = None
            await _stop_evaluator(session)
            session.evaluator_task = None

    def _note_part(self, session: _Session, part_id: UUID, packet: TelemetryPacket) -> None:
        """Remember a resolved part's channels and the event time each began, bounded: at most
        `device_ids_kept` parts of `DEFAULT_CHANNELS_KEPT` channels (P2-T3)."""
        channels = session.parts.get(part_id)
        if channels is None:
            if len(session.parts) >= self._device_ids_kept:
                return
            channels = session.parts[part_id] = {}
        for name in packet.values:
            if name not in channels and len(channels) < DEFAULT_CHANNELS_KEPT:
                channels[name] = packet.timestamp

    def _start_evaluator(self, session: _Session) -> asyncio.Task[None] | None:
        """The window evaluator of a robot session (P2-T3); none without a robot or a factory."""
        if (
            self._evaluator_factory is None
            or session.robot_entity_id is None
            or not session.evaluate
        ):
            return None
        view = SessionView(
            project_id=session.project_id,
            session_id=session.id,
            robot_entity_id=session.robot_entity_id,
            owner_user_id=session.owner_user_id,
            parts=session.parts,
            sim=session.mode == "sim",
        )
        return self._evaluator_factory(view).start(view)

    def _summary_sink(self, session: _Session) -> BatchCallback:
        async def sink(summary: TelemetryWindowSummary) -> None:
            session.last_summary = summary

        return sink

    def _find(self, project_id: UUID, session_id: UUID) -> _Session:
        session = self._active.get(project_id, {}).get(session_id)
        if session is None:
            for ended in self._ended.get(project_id, ()):
                if ended.id == session_id:
                    return ended
            raise SessionNotFoundError(str(session_id))
        return session

    def get(self, project_id: UUID, session_id: UUID) -> BenchSessionOut:
        return self._find(project_id, session_id).out(device_ids_kept=self._device_ids_kept)

    def list(
        self,
        project_id: UUID,
        *,
        status: Literal["active", "ended"] | None = None,
        mode: Literal["sim", "real"] | None = None,
    ) -> list[BenchSessionOut]:
        sessions: list[_Session] = [
            *self._active.get(project_id, {}).values(),
            *self._ended.get(project_id, ()),
        ]
        out = [s.out(device_ids_kept=self._device_ids_kept) for s in sessions]
        if status is not None:
            wanted = {"active": ("active", "starting"), "ended": ("ended",)}[status]
            out = [o for o in out if o.status in wanted]
        if mode is not None:
            out = [o for o in out if o.mode == mode]
        return sorted(out, key=lambda o: o.created_at)

    async def stop(self, project_id: UUID, session_id: UUID) -> BenchSessionOut:
        session = self._find(project_id, session_id)
        if session.ended_at is not None:  # concurrent callers also wait for teardown
            ending = self._ending.get(session.id)
            if ending is not None:
                await drain_task(ending)
            return session.out(device_ids_kept=self._device_ids_kept)
        if session.conn is None:
            raise SessionStillStartingError(str(session_id))
        await self._end(session)
        return session.out(device_ids_kept=self._device_ids_kept)

    async def _end(self, session: _Session) -> None:
        ending = self._ending.get(session.id)
        if ending is None:
            ending = asyncio.create_task(self._close_session(session))
            self._ending[session.id] = ending
        try:
            await drain_task(ending)
        finally:
            if ending.done():
                self._ending.pop(session.id, None)

    async def _close_session(self, session: _Session) -> None:
        # Bookkeeping FIRST, synchronously — no await between the ended_at check
        # in `stop` and these lines, so a concurrent second stop sees `ended_at`
        # set and returns idempotently instead of double-closing the connection
        # or appending the session to the ended ring twice.
        conn = session.conn
        session.ended_at = utcnow()
        self._active.get(session.project_id, {}).pop(session.id, None)
        self._ended.setdefault(session.project_id, deque(maxlen=self._ended_kept)).append(session)
        await _stop_evaluator(session)  # cancelled before any await: judging stops with the stop
        if conn is not None:
            try:
                # aclose only — it cancels the pump and flushes the pending partial
                # window (the contract's teardown); unsubscribe would KeyError.
                await conn.aclose()
            except Exception as exc:
                # The session IS ended; a teardown error must not 500 the stop.
                logger.warning(
                    "bench session close failed: project=%s session=%s error=%s",
                    session.project_id,
                    session.id,
                    type(exc).__name__,
                )
        if self.on_ended is not None:
            await self.on_ended(session.project_id, session.id)

    async def _sweep_dead(self, project_id: UUID) -> None:
        """End active sessions whose pump has finished (duration elapsed, replay
        exhausted, fatal link error) — they must not hold cap slots, ports, or
        subprocesses. A reconnecting serial link keeps its pump alive and is
        never swept."""
        for session in list(self._active.get(project_id, {}).values()):
            if session.conn is not None and session.conn.status() is LiveStatus.DISCONNECTED:
                await self._end(session)

    async def aclose_all(self) -> None:
        """Shutdown teardown: close every active session's pump/subprocesses/ports."""
        self._closing = True
        starting = list(self._starting)
        for task in starting:
            task.cancel()
        await asyncio.gather(*starting, return_exceptions=True)
        for project_sessions in list(self._active.values()):
            for session in list(project_sessions.values()):
                await self._end(session)

        for ending in list(self._ending.values()):
            await drain_task(ending)
