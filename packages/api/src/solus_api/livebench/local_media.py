"""SOLUSDEV-330 P5-11: the `local_media` provider, cameras on this computer (P5 spec 1.4, decision
27; docs/api/bench-sessions.md section 15).

A real session of camera parts, fed by the app's media socket (`media_socket.py`, P5-15): the
socket hands each measure packet to `LocalMediaConnection.feed`, the connection's pump hands it
to the session's tap (the one ingest, like any packet), and the socket keeps one stream row per
camera on `connection.streams`, which the session record carries (`bench_session_index.
streams_of`). No window summary is built: a `local_media` session's `last_summary` stays None.

Rules: who may start (LM1, `local_media_start`), the caller's own session of the asked cameras'
root is attached to, widened by the cameras it lacks up to 8 (LM2), else one opens (LM3), one
start of a (project, person, root) at a time; the pump (LM4); the device facts
say a host stamps every camera's data (LM5); the session's end ends every stream and closes
every video sink the socket handed over (LM7). Nothing is stored while no run records (LM8).

The start imports the service's private helpers at module top; the service imports this module
inside `open_bench_session` only, so no import cycle exists.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime
from typing import Final
from uuid import UUID
from weakref import WeakValueDictionary

from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.interfaces import TelemetryWindow
from solus_api.connectors.live import BatchCallback, LiveStatus
from solus_api.core.errors import APIError
from solus_api.graph.packet import TelemetryPacket
from solus_api.hardware.device_watch import watcher_wanted
from solus_api.hardware.store import read_entity_config
from solus_api.livebench.bench_session_service import (
    SessionOpening,
    _emit_session,
    _mapped_start,
    _presented,
)
from solus_api.livebench.bench_subject_types import (
    BenchActor,
    BenchDeps,
    LocalMediaRealConfig,
    StartedSession,
)
from solus_api.livebench.bench_subjects import PartsPlan, resolve_parts, subject_of
from solus_api.livebench.media_units import VideoSink
from solus_api.livebench.session_stream_types import (
    MAX_SESSION_STREAMS,
    MediaOpen,
    SessionStreamOut,
)
from solus_api.livebench.session_streams import SessionStreams, StreamRefusedError
from solus_api.livebench.sessions import DEFAULT_WINDOW_SECONDS, BenchSessionOut
from solus_api.models import GraphEntity, utcnow

logger = logging.getLogger(__name__)

LOCAL_MEDIA: Final = "local_media"
#: packets waiting for the pump; a feed past it is refused and counted
LOCAL_MEDIA_QUEUE_MAX: Final = 1024
CAMERAS_NEED_LOCAL: Final = "Cameras on this computer need the local API"
NOT_A_CAMERA: Final = "A picked part is not a camera: it declares no video channel."
NO_DEVICE_KEY: Final = "A picked camera has no device key, so nothing it streams would reach it."
TOO_MANY_CAMERAS: Final = f"A session holds at most {MAX_SESSION_STREAMS} cameras."
#: why an open is refused by the connection (words only)
NOT_A_CAMERA_OF: Final = "not_a_camera_of_the_session"
SESSION_ENDED: Final = "session_ended"
_LM_HANDLE: Final = "local-media"
_LM_PUMP: Final = "local-media-pump"
_LM_KEY_CHARS: Final = 512  # SessionStreamOut.device_id
_LM_LABEL: Final = "Camera on this computer · {name}"

_LmTap = Callable[[TelemetryPacket], Awaitable[Sequence[TelemetryPacket] | None]]


class LocalMediaConnection:
    """One `local_media` session's connection (structurally `sessions.TappableConnection`).
    `cameras`: each camera part → its device key. It reads connected from its start, streaming
    while a stream is live, and disconnected only once closed, so no sweep ends it."""

    provider = LOCAL_MEDIA

    def __init__(self, *, cameras: Mapping[UUID, str], registry: LocalMediaRegistry) -> None:
        self.tap: _LmTap | None = None
        self.streams = SessionStreams()
        #: the session it is bound as (`LocalMediaRegistry.bind`), for its log lines
        self.session_id: UUID | None = None
        self._cameras = dict(cameras)
        self._registry = registry
        self._queue: asyncio.Queue[TelemetryPacket] = asyncio.Queue(LOCAL_MEDIA_QUEUE_MAX)
        self._sinks: dict[UUID, VideoSink] = {}
        self._callbacks: dict[str, BatchCallback] = {}
        self._pump: asyncio.Task[None] | None = None
        self._closed = False
        self._refused = 0
        self._tap_failed = False
        self._fed = self._taken = 0  # packets queued, and packets the pump took
        #: per key, a callback waiting for the packets queued before it (`after_queued`)
        self._after: dict[UUID, tuple[int, Callable[[], object]]] = {}

    @property
    def device_facts(self) -> dict[str, dict[str, str]]:
        """A host stamps every camera's data (LM5): the session clock reads `host` for them."""
        return {"stamps": {key: "host" for key in self._cameras.values()}}

    @property
    def cameras(self) -> dict[UUID, str]:
        return dict(self._cameras)

    def add_cameras(self, cameras: Mapping[UUID, str]) -> None:
        """A widened session's new cameras (LM2): each may open a stream, and its device key
        reads `stamps: host` in the device facts."""
        self._cameras = {**self._cameras, **cameras}

    @property
    def closed(self) -> bool:
        return self._closed

    def feed(self, packets: Sequence[TelemetryPacket]) -> int:
        """Queue each packet for the pump; the count refused (the queue full, or closed). Never
        raises and never waits."""
        refused = 0
        for packet in packets:
            try:
                if self._closed:
                    raise asyncio.QueueFull
                self._queue.put_nowait(packet)
                self._fed += 1
            except asyncio.QueueFull:
                refused += 1
        if refused:
            self._note_refused(refused)
        return refused

    def _note_refused(self, count: int) -> None:
        if self._refused == 0:
            logger.warning(
                "local media packets refused: session=%s count=%d", self.session_id, count
            )
        self._refused += count

    def open_stream(self, open: MediaOpen, at: datetime) -> SessionStreamOut:
        """A live stream row of one camera of this session, keyed by its part's device key.
        Raises `StreamRefusedError` for a part that is no camera of it, once it closed, and as
        `SessionStreams.open` refuses."""
        key = self._cameras.get(open.part_id)
        if self._closed:
            raise StreamRefusedError(SESSION_ENDED)
        if key is None:
            raise StreamRefusedError(NOT_A_CAMERA_OF)
        return self.streams.open(
            part_id=open.part_id,
            device_id=key,
            kind=open.kind,
            codec=open.codec,
            width=open.width,
            height=open.height,
            fps=open.fps,
            at=at,
        )

    def adopt_sink(self, stream_id: UUID, sink: VideoSink) -> None:
        """Keep a sink the socket opened, so the session's end closes it too."""
        self._sinks[stream_id] = sink

    def release_sink(self, stream_id: UUID) -> None:
        """Forget a sink the socket closed itself; an unknown one is a no-op."""
        self._sinks.pop(stream_id, None)

    async def subscribe(self, window: TelemetryWindow) -> str:
        """Start the pump (once); the window is not read: no summaries are built (LM4)."""
        if self._pump is None and not self._closed:
            self._pump = asyncio.create_task(self._pump_packets(), name=_LM_PUMP)
        return _LM_HANDLE

    def on_batch(self, handle: str, callback: BatchCallback) -> None:
        """Registered and never called: a `local_media` session's `last_summary` stays None."""
        self._callbacks[handle] = callback

    async def unsubscribe(self, handle: str) -> None:
        self._callbacks.pop(handle, None)

    def status(self) -> LiveStatus:
        if self._closed:
            return LiveStatus.DISCONNECTED
        live = any(row.status == "live" for row in self.streams.rows())
        return LiveStatus.STREAMING if live else LiveStatus.CONNECTED

    async def _pump_packets(self) -> None:
        while True:
            packet = await self._queue.get()
            tap = self.tap
            if tap is not None:
                await self._tapped(tap, packet)
            self._taken += 1
            due = [key for key, (at, _) in self._after.items() if at <= self._taken]
            for key in due:
                self._call(self._after.pop(key)[1])

    def after_queued(self, key: UUID, then: Callable[[], object]) -> None:
        """Call `then` once every packet queued before now went through the tap; at once when
        none waits or no pump runs; never once closed. One waits per key (a later call replaces
        it), so they stay within the cameras. A `then` that raises is logged; nothing raises."""
        if self._closed:
            return
        if self._pump is None or self._taken >= self._fed:
            self._call(then)
            return
        self._after[key] = (self._fed, then)

    def _call(self, then: Callable[[], object]) -> None:
        try:
            then()
        except Exception as exc:
            logger.warning(
                "local media call after the queue failed: session=%s error=%s",
                self.session_id,
                type(exc).__name__,
            )

    async def _tapped(self, tap: _LmTap, packet: TelemetryPacket) -> None:
        """One packet into the session's tap; a raise is logged once and the pump goes on."""
        try:
            await tap(packet)
        except Exception as exc:
            if not self._tap_failed:
                self._tap_failed = True
                logger.warning(
                    "local media tap failed: session=%s error=%s",
                    self.session_id,
                    type(exc).__name__,
                )

    async def aclose(self) -> None:
        """End every live stream `session_ended`, close every adopted sink (each failure
        logged, the rest still closed), stop the pump, leave the registry. Idempotent."""
        if self._closed:
            return
        self._closed = True
        self._after = {}  # the session ended: nothing rests in it any more
        ended = self.streams.end_all("session_ended", utcnow())
        sinks, self._sinks = list(self._sinks.items()), {}
        for stream_id, sink in sinks:
            await self._close_sink(stream_id, sink)
        if self._pump is not None:
            self._pump.cancel()
            await asyncio.wait({self._pump})
        self._registry.drop(self)
        logger.info(
            "local media closed: session=%s streams_ended=%d sinks=%d refused=%d",
            self.session_id,
            len(ended),
            len(sinks),
            self._refused,
        )

    async def _close_sink(self, stream_id: UUID, sink: VideoSink) -> None:
        try:
            await sink.close()
        except Exception as exc:
            logger.warning(
                "video sink close failed: session=%s stream=%s error=%s",
                self.session_id,
                stream_id,
                type(exc).__name__,
            )


class LocalMediaRegistry:
    """The `local_media` connections of this process, by (project, session): how the media
    socket finds a session's connection (`app.state.bench_media`)."""

    def __init__(self) -> None:
        self._conns: dict[tuple[UUID, UUID], LocalMediaConnection] = {}
        self._start_locks: WeakValueDictionary[tuple[UUID, UUID, UUID], asyncio.Lock] = (
            WeakValueDictionary()
        )

    def start_lock(self, project_id: UUID, user_id: UUID, root_id: UUID) -> asyncio.Lock:
        """The lock one person's starts of one root take (LM2): held only while a start holds
        or waits on it, so a free one is not kept."""
        key = (project_id, user_id, root_id)
        lock = self._start_locks.get(key)
        if lock is None:
            lock = self._start_locks[key] = asyncio.Lock()
        return lock

    def bind(self, project_id: UUID, session_id: UUID, conn: LocalMediaConnection) -> None:
        """Bind a started session's connection; a closed one is never bound."""
        if conn.closed:
            return
        conn.session_id = session_id
        self._conns[(project_id, session_id)] = conn

    def get(self, project_id: UUID, session_id: UUID) -> LocalMediaConnection | None:
        return self._conns.get((project_id, session_id))

    def drop(self, conn: LocalMediaConnection) -> None:
        for key in [key for key, bound in self._conns.items() if bound is conn]:
            del self._conns[key]


def _lm_media(deps: BenchDeps) -> LocalMediaRegistry:
    """The registry, on a local API only (LM1): else `503 source_unavailable`."""
    media = deps.media
    if media is None or not watcher_wanted(deps.settings.app_env, deps.local):
        raise APIError(503, "source_unavailable", CAMERAS_NEED_LOCAL)
    return media


async def _lm_is_camera(db: AsyncSession, project_id: UUID, part: GraphEntity) -> bool:
    _, config = await read_entity_config(db, project_id, part.id)
    component = config.component if config is not None else None
    return component is not None and any(row.display == "video" for row in component.telemetry)


async def _lm_cameras(
    db: AsyncSession, project_id: UUID, parts: Sequence[GraphEntity]
) -> dict[UUID, str]:
    """Each picked part → its device key. A part with no `video` channel is `422 not_a_camera`
    and one with no device key `422 no_device_key`; neither names the part."""
    cameras: dict[UUID, str] = {}
    for part in parts:
        if not await _lm_is_camera(db, project_id, part):
            raise APIError(422, "not_a_camera", NOT_A_CAMERA)
        key = part.external_ref
        if not key or len(key) > _LM_KEY_CHARS:
            raise APIError(422, "no_device_key", NO_DEVICE_KEY)
        cameras[part.id] = key
    return cameras


def _lm_of_root(record: BenchSessionOut, root_id: UUID) -> bool:
    """An active `local_media` session of the root."""
    if record.provider != LOCAL_MEDIA or record.status != "active" or record.subject is None:
        return False
    return record.subject.root_id == root_id


def _lm_own(
    deps: BenchDeps, actor: BenchActor, root_id: UUID, media: LocalMediaRegistry
) -> tuple[BenchSessionOut, LocalMediaConnection] | None:
    """The caller's own active `local_media` session of the root and its bound connection;
    None when there is none (a teammate's is never theirs)."""
    manager, project_id = deps.manager, actor.project_id
    for record in manager.list(project_id, status="active"):
        conn = media.get(project_id, record.id) if _lm_of_root(record, root_id) else None
        if conn is not None and manager.owner_of(project_id, record.id) == actor.user.id:
            return record, conn
    return None


def _lm_widened(
    deps: BenchDeps,
    project_id: UUID,
    record: BenchSessionOut,
    cameras: Mapping[UUID, str],
    conn: LocalMediaConnection,
) -> BenchSessionOut:
    """The session after the asked cameras it lacks join it (LM2): its ingest filter, its
    subject and its connection. Past `MAX_SESSION_STREAMS` cameras it is `422
    validation_error` and nothing changes. The connection takes them first, so the widen
    stamps their device keys `host` in the session's clock (LM5), as a start does."""
    held = record.subject.part_ids if record.subject is not None else []
    if len({*held, *cameras}) > MAX_SESSION_STREAMS:
        raise APIError(422, "validation_error", TOO_MANY_CAMERAS)
    conn.add_cameras(cameras)
    widened = deps.manager.widen(project_id, record.id, list(cameras))
    logger.info(
        "local media widened: project=%s session=%s cameras=%d",
        project_id,
        record.id,
        len(conn.cameras),
    )
    return widened


async def _lm_attached(
    deps: BenchDeps,
    db: AsyncSession,
    actor: BenchActor,
    plan: PartsPlan,
    cameras: Mapping[UUID, str],
) -> StartedSession | None:
    """The caller's own session of the root (LM2), widened by the asked cameras it lacks, and
    presented; None when there is none. Nothing opens and no event is emitted."""
    media, project_id, user_id = _lm_media(deps), actor.project_id, actor.user.id
    own = _lm_own(deps, actor, plan.root.id, media)
    if own is None:
        return None
    record, conn = own
    if not set(cameras) <= set(conn.cameras):
        record = _lm_widened(deps, project_id, record, cameras, conn)
    logger.info("local media attached: project=%s session=%s", project_id, record.id)
    shown = await _presented(deps, db, project_id, record, user_id, user_id)
    return StartedSession(record=shown, attached=True)


def _lm_opening(
    plan: PartsPlan, cameras: Mapping[UUID, str], media: LocalMediaRegistry
) -> tuple[SessionOpening, list[LocalMediaConnection]]:
    """What opens (LM3), and the list its opener puts the connection it builds in."""
    root, picked = plan.root, tuple(part.id for part in plan.parts)
    subject = subject_of(
        "parts" if plan.robot else "part", root=root.id, name=root.name, part_ids=picked
    )
    built: list[LocalMediaConnection] = []

    async def open_local_media() -> LocalMediaConnection:
        conn = LocalMediaConnection(cameras=cameras, registry=media)
        built.append(conn)
        return conn

    label = _LM_LABEL.format(name=subject.name)
    opening = SessionOpening(open_local_media, label, None, subject, root_id=root.id, picked=picked)
    return opening, built


async def _lm_start(deps: BenchDeps, actor: BenchActor, opening: SessionOpening) -> BenchSessionOut:
    """The session manager's start, with the keywords `bench_session_service._start` passes."""
    return await deps.manager.start(
        actor.project_id,
        mode="real",
        provider=LOCAL_MEDIA,
        label=opening.label,
        open_conn=opening.open_conn,
        window_seconds=DEFAULT_WINDOW_SECONDS,
        device=None,
        robot_entity_id=opening.root_id,
        owner_user_id=actor.user.id,
        evaluate=True,
        subject=opening.subject,
        device_refs=opening.refs,
        started_via=actor.via,
        only_parts=opening.picked,
    )


async def local_media_start(
    deps: BenchDeps, db: AsyncSession, actor: BenchActor, cfg: LocalMediaRealConfig
) -> StartedSession:
    """Start (or attach to, or widen) the caller's `local_media` session of the asked cameras'
    root, presented for the caller. Refusals, in order: no local API (`503`), the parts
    (`resolve_parts`: `404`, `422 subject_split`), a part that is no camera and a camera with no
    device key (`422`), a widen past 8 cameras (`422`). One person's starts of one root run one
    at a time (`LocalMediaRegistry.start_lock`), so two never open two sessions."""
    media = _lm_media(deps)
    project_id = actor.project_id
    plan = await resolve_parts(db, project_id, cfg.part_ids)
    cameras = await _lm_cameras(db, project_id, plan.parts)
    async with media.start_lock(project_id, actor.user.id, plan.root.id):
        attached = await _lm_attached(deps, db, actor, plan, cameras)
        if attached is not None:
            return attached
        return await _lm_opened(deps, db, actor, plan, cameras)


async def _lm_opened(
    deps: BenchDeps,
    db: AsyncSession,
    actor: BenchActor,
    plan: PartsPlan,
    cameras: Mapping[UUID, str],
) -> StartedSession:
    """A new session of the asked cameras (LM3), bound, emitted and presented."""
    media, project_id = _lm_media(deps), actor.project_id
    opening, built = _lm_opening(plan, cameras, media)
    record = await _mapped_start(lambda: _lm_start(deps, actor, opening), LOCAL_MEDIA)
    if built:
        media.bind(project_id, record.id, built[-1])
    logger.info(
        "local media started: project=%s session=%s cameras=%d", project_id, record.id, len(cameras)
    )
    _emit_session(db, actor, "bench.session_started", record)
    shown = await _presented(deps, db, project_id, record, actor.user.id, actor.user.id)
    return StartedSession(record=shown)
