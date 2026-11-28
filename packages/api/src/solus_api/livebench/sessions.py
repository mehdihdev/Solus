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
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from time import monotonic
from types import ModuleType
from typing import Any, Literal, Protocol, get_args
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from solus_api.agent.interfaces import TelemetryWindow, TelemetryWindowSummary
from solus_api.connectors.live import BatchCallback, LiveStatus
from solus_api.graph.packet import TelemetryPacket
from solus_api.graph.read_scope import system_view
from solus_api.graph.telemetry import TelemetryPlumbing
from solus_api.livebench import bench_session_index as index
from solus_api.livebench import session_parts as parts
from solus_api.livebench.bench_subject_types import (
    MAX_SUBJECT_PARTS,
    BenchSubject,
    ModelCallKind,
    SessionRecording,
    StartedVia,
)
from solus_api.livebench.device_busy import DeviceBusyError as DeviceBusyError
from solus_api.livebench.device_busy import SerialPurpose as SerialPurpose
from solus_api.livebench.looks.look_types import SessionLooksOut
from solus_api.livebench.runs.run_clock_types import RunClock
from solus_api.livebench.session_clock import SessionClocks
from solus_api.livebench.session_clock_types import ArrivalClock, ClockedPacket
from solus_api.livebench.session_link_stats import LinkStats
from solus_api.livebench.session_stream_types import MAX_SESSION_STREAM_ROWS, SessionStreamOut
from solus_api.livebench.session_view_types import SessionView as SessionView
from solus_api.models import utcnow

logger = logging.getLogger(__name__)

DEFAULT_MAX_ACTIVE_PER_PROJECT = 4
DEFAULT_ENDED_KEPT = 32
DEFAULT_DEVICE_IDS_KEPT = 64
#: SOLUSDEV-330 P1: the devices a session keeps as known to resolve (§6); a part past them is
#: remembered as unresolved for each of its ingests, so the bound fails closed.
DEFAULT_RESOLVED_KEPT = 1024
DEFAULT_WINDOW_SECONDS = 1.0
#: SOLUSDEV-321 P2-T3: channels a robot session remembers per resolved part (the evaluator's
#: reads), and how long a stop waits for the session's window evaluator once it is cancelled.
DEFAULT_CHANNELS_KEPT = 32
EVALUATOR_STOP_SECONDS = 5.0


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


def load_local() -> ModuleType | None:
    """The livebench local-source catalog, when installed on this server."""
    if importlib.util.find_spec("livebench") is None:
        return None
    return importlib.import_module("livebench.local")


class SessionObserver(Protocol):
    def add(self, packet: TelemetryPacket) -> list[dict[str, Any]]: ...

    def forget(self, device_id: str) -> None: ...  # its producer restarted (SOLUSDEV-330 P3)


class SessionEvaluator(Protocol):
    """What the manager starts on a robot session and cancels when the session ends."""

    def start(self, view: SessionView) -> asyncio.Task[None]: ...


class TappableConnection(Protocol):
    """The LiveConnection surface a session drives, plus the packet tap
    (structurally `PacketStreamLiveConnection` — no livebench import needed). The tap answers
    what the window aggregators see; None hands them the pumped packet (SOLUSDEV-330 P3)."""

    tap: Callable[[TelemetryPacket], Awaitable[Sequence[TelemetryPacket] | None]] | None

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
    #: the robot, the lone part, the one adopted robot of a sim session, else None
    robot_entity_id: UUID | None = None
    subject: BenchSubject | None = None
    #: the parts that resolved so far: at most `MAX_SUBJECT_PARTS`, sorted by their string form
    part_ids: list[UUID] = Field(default_factory=list)
    links: list[dict[str, Any]] = Field(default_factory=list)
    #: `mine` and `recording` are set per viewer where a session is presented, never here
    mine: bool = False
    started_via: StartedVia = "api"
    recording: SessionRecording | None = None
    streams: list[SessionStreamOut] = Field(
        default_factory=list, max_length=MAX_SESSION_STREAM_ROWS
    )
    #: SOLUSDEV-330 P7: model calls made for the session, per ModelCallKind; its owner only
    model_calls: dict[str, int] = Field(default_factory=dict)
    #: SOLUSDEV-330 P7: SOL's looks at a live local_media session's cameras; its owner only
    looks: SessionLooksOut | None = None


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
    person_attached: bool = False  # a person's open attached: no test's cleanup closes it (P9)
    #: False: the session names its subject and judges nothing, whatever resolves
    evaluate: bool = True
    evaluator_task: asyncio.Task[None] | None = None
    #: resolved part → channel → the event time the session first saw it
    parts: dict[UUID, dict[str, datetime]] = field(default_factory=dict)
    rested: set[UUID] = field(default_factory=set)  # the parts at rest, judged by none
    #: each resolved part, rooted once → the robot a lookup found for it, or None
    tried_parts: dict[UUID, UUID | None] = field(default_factory=dict)
    # SOLUSDEV-330 P1: what the session is of, who may attach to it, what it is judged under
    subject: BenchSubject | None = None
    started_via: StartedVia = "api"
    #: the boards this session opened: what makes it a holder a later start attaches to
    device_refs: frozenset[str] = frozenset()
    #: the picked parts, the only ones ingested; None takes everything that resolves
    only_parts: set[UUID] | None = None
    #: a real session started on a robot or a lone part: the root of every part, no lookup
    declared_root: UUID | None = None
    #: resolved part → the root it is judged under (its robot, else itself)
    roots: dict[UUID, UUID] = field(default_factory=dict)
    #: real sessions only: device ids that resolve to nothing yet (insertion-ordered set)
    raw_devices: dict[str, None] = field(default_factory=dict)
    #: device ids the session ingested as resolved, listed or not: what it knows as resolved
    resolved_devices: dict[str, None] = field(default_factory=dict)
    #: a packet of one more unresolved device was dropped at the cap (logged once)
    raw_capped: bool = False
    #: the evaluator's latest `SessionChecks`
    checks: Any = None
    #: model calls made for the session, per `ModelCallKind`
    model_calls: dict[str, int] = field(default_factory=dict)
    links: LinkStats = field(default_factory=LinkStats)  # SOLUSDEV-330 P2: per-source counters
    #: SOLUSDEV-330 P3: the session's time axis, and its observer; both set by the tap
    clocks: SessionClocks | None = None
    observer: SessionObserver | None = None

    def out(self, *, device_ids_kept: int) -> BenchSessionOut:
        status, link = index.state_of(self)
        now = monotonic() if self.clocks is None else self.clocks.mono_s()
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
            subject=self.subject,
            part_ids=sorted(list(self.parts)[:MAX_SUBJECT_PARTS], key=str),
            links=index.with_link_facts(  # P10: a robot computer's row reads its link's facts
                self.links.rows(self.device_refs, now, sim=self.mode == "sim", clocks=self.clocks),
                self.conn,
            ),
            started_via=self.started_via,
            streams=index.streams_of(self.conn),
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
        resolved_kept: int = DEFAULT_RESOLVED_KEPT,
        observer_factory: Callable[[], SessionObserver] | None = None,
        event_sink: Callable[[UUID, dict[str, Any], UUID | None], None] | None = None,
        evaluator_factory: Callable[[SessionView], SessionEvaluator] | None = None,
        robot_of_part: Callable[[UUID, UUID], Awaitable[UUID | None]] | None = None,
        clock: ArrivalClock | None = None,
    ) -> None:
        #: SOLUSDEV-330 P3: what a session reads its arrivals from, read when a session starts
        self.clock: ArrivalClock = clock or ArrivalClock()
        self._plumbing = plumbing
        self._observer_factory = observer_factory
        self._evaluator_factory = evaluator_factory
        self._robot_of_part = robot_of_part
        self._event_sink = event_sink
        self._cap = max_active_per_project
        self._device_ids_kept = device_ids_kept
        self._resolved_kept = resolved_kept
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
        subject: BenchSubject | None = None,
        device_refs: Iterable[str] = (),
        started_via: StartedVia = "api",
        only_parts: Iterable[UUID] | None = None,
        session_id: UUID | None = None,  # P10-14 (K31 c): an internal caller's id, never a client's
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
            id=session_id or uuid.uuid4(),
            project_id=project_id,
            mode=mode,
            provider=provider,
            label=label,
            created_at=utcnow(),
            device=device,
            robot_entity_id=robot_entity_id,
            owner_user_id=owner_user_id,
            evaluate=evaluate,
            subject=subject,
            started_via=started_via,
            device_refs=frozenset(device_refs),
            only_parts=None if only_parts is None else set(only_parts),
            declared_root=robot_entity_id if mode == "real" else None,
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
                conn.tap = self._tap_for(session, conn)
                handle = await conn.subscribe(TelemetryWindow(duration_seconds=window_seconds))
                if self._closing or session.ended_at is not None or task.cancelling():
                    raise asyncio.CancelledError
                conn.on_batch(handle, self._summary_sink(session))
                # a packet that landed while subscribing may have started it already
                session.evaluator_task = session.evaluator_task or self._start_evaluator(session)
        except BaseException:
            active.pop(session.id, None)  # a failed start never holds a slot
            if conn is not None:
                try:
                    await drain_task(asyncio.ensure_future(conn.aclose()))
                except Exception:
                    logger.warning("failed session connection cleanup: session=%s", session.id)
            if session.evaluator_task is not None:  # started by a packet before the failure
                session.evaluator_task.cancel()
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
        return self._declared(project_id, device_id, "channel_display", index.presentable)

    def _declared(
        self, project_id: UUID, device_id: str, fact: str, valid: Callable[[Any], bool]
    ) -> dict[str, Any]:
        """One device-fact table's entries for a device observed in this project's active
        sessions: malformed entries dropped, a name two sessions disagree on left out."""
        return index.declared(self._active.get(project_id, {}).values(), device_id, fact, valid)

    def _tap_for(
        self, session: _Session, conn: TappableConnection
    ) -> Callable[[TelemetryPacket], Awaitable[Sequence[TelemetryPacket]]]:
        """The session's tap (P3), closed over the session (§7): it stamps a packet's arrival
        before any await, puts it on the session's axis and answers what the window aggregators see
        (an unadmitted packet at its arrival, as sent in sim; `[]` while held; the placed ones)."""
        session.observer = self._observer_factory() if self._observer_factory else None
        refs, folds = session.device_refs, index.folds_view(conn)  # P10: read live, one row
        session.links = LinkStats(refs, carrier=index.carrier_of(session.provider), folds=folds)
        clocks = session.clocks = SessionClocks(
            self.clock, moves=session.mode == "real", stamps=index.stamps_of(conn)
        )
        clocks.follow_links(index.offsets_of(conn))  # P10: a robot link's measured offset

        async def tap(packet: TelemetryPacket) -> Sequence[TelemetryPacket]:
            arrival = clocks.arrival()  # first: nothing awaits before it
            if not await self._admitted(session, packet):  # the summaries keep one axis
                sim = session.mode == "sim"
                return (packet if sim else packet.model_copy(update={"timestamp": arrival.wall}),)
            self._expect(session, packet.device_id)
            items = clocks.place(packet, arrival, source=session.links.source_of(packet.device_id))
            taken = [await self._take(session, item) for item in items]
            return [stored for stored in taken if stored is not None]

        return tap

    async def _take(self, session: _Session, item: ClockedPacket) -> TelemetryPacket | None:
        """Ingest one placed packet, count it, observe it; the packet as stored (None: refused
        by a link's allow-list, K28, so it reaches no observer, ring or window)."""
        packet, link = item.packet, index.ingest_link(session, item.packet.device_id)  # P10
        result = await self._plumbing.ingest(
            session.project_id, packet, session_id=session.id, offset=item.offset, **link
        )
        found, at = result.entity_id is not None, item.arrival
        session.links.note(
            packet.device_id, packet.seq, at.mono_s, at.wall, resolved=found, restart=item.restart
        )
        if result.refused:
            session.unresolved += 1
            return None
        self._observe(session, item, result.packet, result.entity_id)
        await self._after_ingest(session, result.entity_id, result.packet)
        return result.packet

    def _observe(
        self, session: _Session, item: ClockedPacket, stored: TelemetryPacket, entity: UUID | None
    ) -> None:
        """The observer's events for a stored packet (a restart forgets its device first); any
        exception disables the observer for the rest of the session."""
        observer, device_id = session.observer, stored.device_id
        if observer is None or self._event_sink is None:
            return
        try:
            if item.restart:
                observer.forget(device_id)
            for event in observer.add(stored)[:128]:
                # SOLUSDEV-326: attributed as this session resolved its packet.
                mine = event.get("device_id") == device_id
                self._event_sink(session.project_id, event, entity if mine else None)
        except Exception:
            session.observer = None
            logger.warning("session observer unavailable: session=%s", session.id)

    async def _admitted(self, session: _Session, packet: TelemetryPacket) -> bool:
        """Whether the session takes this packet (SOLUSDEV-330 P1). Picked parts drop a packet
        that resolves to any other part. A real session that remembers its cap of unresolved
        devices drops a packet of one more (§6, fails closed): counted, never ingested. The cap
        is asked again once the device resolved to nothing, as the lookup waits."""
        kept, device_id = self._device_ids_kept, packet.device_id
        if session.only_parts is None and not index.raw_full(session, device_id, kept):
            return True
        source = index.alias_source_of(session.conn, device_id)  # P10: as `_take` ingests it
        entity = await self._plumbing.resolve(session.project_id, device_id, source=source)
        if entity is not None:  # resolved: never held back by the cap
            self._forget_raw(session, device_id)
            return session.only_parts is None or entity in session.only_parts
        if not index.raw_full(session, device_id, kept):
            return True
        session.unresolved += 1
        if not session.raw_capped:
            session.raw_capped = True
            logger.warning("unresolved device cap reached: session=%s", session.id)
        return False

    def _expect(self, session: _Session, device_id: str) -> None:
        """Before the ingest is awaited (§6, fails closed): a real session remembers a device
        it does not know as resolved (it ingested it so, listed or not) as unresolved, then
        lists it. So no read shows it to a teammate while it resolves or once its ingest raised."""
        if session.mode == "real" and not index.known_resolved(session, device_id):
            session.raw_devices.setdefault(device_id)
        if len(session.device_ids) < self._device_ids_kept:
            session.device_ids.setdefault(device_id)

    def _forget_raw(self, session: _Session, device_id: str) -> None:
        """A device a real session resolved is no session's unresolved device (§6): every
        session of the project that remembers it, active or ended, forgets it and lists it no
        longer (the one that ingests it lists it again, `_after_ingest`). A sim session
        resolves by its own aliases too, so it clears nothing."""
        if session.mode != "real":
            return
        ended = self._ended.get(session.project_id, ())
        for other in (session, *ended, *self._active.get(session.project_id, {}).values()):
            if device_id in other.raw_devices:
                del other.raw_devices[device_id]
                other.device_ids.pop(device_id, None)

    async def _after_ingest(
        self, session: _Session, entity: UUID | None, packet: TelemetryPacket
    ) -> None:
        """Count the packet; a device that resolved to nothing stays remembered (`_expect`) and
        is known as resolved no longer, one that resolved is forgotten, known as resolved
        (`resolved_kept` of them) and listed; root and note a resolved part, and start judging
        once the session has a root."""
        if entity is None:
            session.unresolved += 1
            session.resolved_devices.pop(packet.device_id, None)
            if session.mode == "real":  # a device known as resolved that resolves no longer
                session.raw_devices.setdefault(packet.device_id)
            return
        session.ingested += 1
        self._forget_raw(session, packet.device_id)
        if len(session.resolved_devices) < self._resolved_kept:
            session.resolved_devices.setdefault(packet.device_id)
        if len(session.device_ids) < self._device_ids_kept:  # also where another session's
            session.device_ids.setdefault(packet.device_id)  # resolve took it off the list
        kept = self._device_ids_kept
        await parts.root_part(session, entity, kept=kept, robot_of_part=self._robot_of_part)
        parts.note_part(session, entity, packet, kept=kept, channels_kept=DEFAULT_CHANNELS_KEPT)
        if session.evaluator_task is None:
            session.evaluator_task = self._start_evaluator(session)

    def _start_evaluator(self, session: _Session) -> asyncio.Task[None] | None:
        """The session's window evaluator (P2-T3) over its live parts; None without a factory, with
        `evaluate=False`, once ended or before a root (its robot, else its first part's root)."""
        root = session.robot_entity_id or next(iter(session.roots.values()), None)
        if self._evaluator_factory is None or not session.evaluate or root is None:
            return None
        if session.ended_at is not None:  # a packet flushed by the close judges nothing
            return None
        view = SessionView(
            project_id=session.project_id,
            session_id=session.id,
            robot_entity_id=root,
            owner_user_id=session.owner_user_id,
            parts=parts.LiveParts(session.parts, session.rested),
            sim=session.mode == "sim",
            roots=session.roots,
            checks=partial(self._keep_checks, session),
            ledger=partial(self._count_call, session),
        )
        return self._evaluator_factory(view).start(view)

    @staticmethod
    def _keep_checks(session: _Session, checks: Any) -> None:
        session.checks = checks

    @staticmethod
    def _count_call(session: _Session, kind: str) -> None:
        if kind not in get_args(ModelCallKind):
            raise ValueError(f"unknown model call kind: {kind!r}")
        session.model_calls[kind] = session.model_calls.get(kind, 0) + 1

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

    def holders(
        self, project_id: UUID, user_id: UUID, device_refs: Iterable[str]
    ) -> list[tuple[UUID, frozenset[str]]]:
        """The caller's own active sessions that have one of `device_refs` open now, oldest
        first, each with the asked refs it holds (a starting, ended or dead session is none)."""
        return index.holders(self._active.get(project_id, {}).values(), user_id, device_refs)

    def widen(
        self, project_id: UUID, session_id: UUID, part_ids: Iterable[UUID] | None
    ) -> BenchSessionOut:
        """Add picked parts to a session's ingest filter and `subject.part_ids`; None (a start that
        picked nothing) takes everything. Past `MAX_SUBJECT_PARTS`: `ValueError` and no change."""
        session = self._find(project_id, session_id)
        session.only_parts, session.subject = index.widened(
            session.only_parts, session.subject, part_ids
        )
        if session.clocks is not None:  # who stamps a joined device, as the start reads it
            session.clocks.add_stamps(index.stamps_of(session.conn))
        return session.out(device_ids_kept=self._device_ids_kept)

    def owner_of(self, project_id: UUID, session_id: UUID) -> UUID | None:
        """The member who started the session; None for one nobody owns."""
        return index.owner_of(self._find(project_id, session_id))

    def person_attached(self, project_id: UUID, session_id: UUID, *, mark: bool = False) -> bool:
        """Whether a person's open attached to the session (`mark` records that it did)."""
        session = self._find(project_id, session_id)
        session.person_attached = session.person_attached or mark
        return session.person_attached

    def roots_of(self, project_id: UUID, session_id: UUID) -> dict[UUID, UUID]:
        """Each resolved part of the session → the root it is judged under (a copy)."""
        return index.roots_of(self._find(project_id, session_id))

    def rest_part(self, project_id: UUID, session_id: UUID, part_id: UUID) -> bool:
        """The part leaves the parts judged until its next packet (`parts.rest_part`)."""
        return parts.rest_part(self._find(project_id, session_id), part_id)

    def raw_device_owners(self, project_id: UUID) -> dict[str, UUID | None]:
        """Each device a real session streams that resolves to nothing yet → that session's
        owner, for the active sessions and those still in the ended ring."""
        ended, active = self._ended.get(project_id, ()), self._active.get(project_id, {})
        return index.raw_device_owners((*ended, *active.values()))

    def clocks_of(self, project_id: UUID, session_id: UUID) -> list[RunClock]:
        """A run clock row a device the session's clock tracks (ended too); [] before its tap."""
        clocks = self._find(project_id, session_id).clocks
        return [] if clocks is None else clocks.run_rows()

    def note_checks(self, project_id: UUID, session_id: UUID, checks: Any) -> None:
        """Keep the session's latest `SessionChecks` (what could and could not be checked)."""
        self._keep_checks(self._find(project_id, session_id), checks)

    def checks(self, project_id: UUID, session_id: UUID) -> Any:
        """The session's latest `SessionChecks`; None before its first assessment."""
        return self._find(project_id, session_id).checks

    def note_model_call(self, project_id: UUID, session_id: UUID, kind: str) -> None:
        """Count one model call made for the session; `ValueError` for no `ModelCallKind`."""
        self._count_call(self._find(project_id, session_id), kind)

    def model_calls(self, project_id: UUID, session_id: UUID) -> dict[str, int]:
        """The session's model calls so far, per `ModelCallKind` (a copy)."""
        return dict(self._find(project_id, session_id).model_calls)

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
        dropped = session.clocks.drop_held() if session.clocks is not None else 0
        if dropped:  # SOLUSDEV-330 P3: held packets whose offset never settled are not ingested
            logger.info("held packets dropped: session=%s count=%d", session.id, dropped)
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
        """End active sessions whose pump has finished (duration, replay or a fatal link error):
        they hold no cap slot, port or subprocess. A reconnecting serial link is never swept."""
        for session in list(self._active.get(project_id, {}).values()):
            if session.conn is not None and session.conn.status() is LiveStatus.DISCONNECTED:
                await self._end(session)

    async def sweep(self, project_id: UUID) -> None:
        """What every start does first, for a caller that plans one: end the dead sessions."""
        await self._sweep_dead(project_id)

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
