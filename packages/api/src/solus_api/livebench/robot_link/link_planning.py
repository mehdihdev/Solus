"""SOLUSDEV-330 P10-14 — the robot opener (P10 spec 1.13, 1.14, 1.16, 1.18; K24, K28).

`plan_links` is pure: per robot computer it runs the gates (a local API; `ssh_hosts.target`: the
owner of this machine who may see the brain and connected it; no root login; an approved install
card for the streamer this API builds now, `streamer_choice`) and reads the card. It spawns and
counts nothing. A failed gate is kept and raised by `LinkRunner.open_robot` for the computer and
every brain behind it. `LinkRunner.open_robot` takes the link-start token, then launches the
streamer (the one place ssh is spawned); CAN behind it reads its link's frame feed, serial goes
through onboarding's relay, listen-only. No log line names a computer's login, host or address.
"""

from __future__ import annotations

import asyncio
import logging
import math
import socket
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from functools import partial
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.tools.tool import ToolException
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import bind_scope, resolve_scope
from solus_api.hardware import ssh_host_devices, ssh_hosts
from solus_api.hardware.config import HardwareConfig, TransportKind
from solus_api.hardware.topology import endpoint_id
from solus_api.livebench.bench_part_view_computers import note_streamer_build
from solus_api.livebench.looks.still_broker import still_broker_of
from solus_api.livebench.robot_link import link_connection as lc
from solus_api.livebench.robot_link import link_offer as lo
from solus_api.livebench.robot_link import link_types as lt
from solus_api.livebench.robot_link.link_control import LinkProcess
from solus_api.livebench.robot_link.link_events import LinkEventScope, LinkEventSink
from solus_api.livebench.robot_link.link_stills import robot_stills_factory
from solus_api.models import ConfirmationStatus, ToolConfirmation
from solus_api.services.events import emit_event

if TYPE_CHECKING:
    from solus_api.hardware.local_runtime import SessionPlan
    from solus_api.livebench.bench_subject_types import BenchActor

logger = logging.getLogger(__name__)

STREAMER_MISSING: Final = (
    "Live Bench streaming is not set up on this robot computer. Ask SOL to set it up."
)
NOT_AS_ROOT: Final = "Solus does not act as root on a robot computer: connect as an ordinary user."
LOCAL_ONLY: Final = "Live Bench streams from a robot computer only on a local API."
LINK_TOO_OFTEN: Final = "Too many robot computer streams started this minute; wait a minute."
LINK_START_FAILED: Final = "Live Bench could not start streaming from this robot computer."
NOT_READ_BEHIND: Final = "Live Bench reads only serial and CAN devices behind a robot computer."
LINK_OPENING: Final = (
    "Live Bench is already starting a stream from this robot computer: wait for it."
)
LINK_WINDOW_S: Final = 60.0
LINK_RESOLVE_S = 3.0  # the stored address's one lookup (a test may shorten it)
_LP_END_GRACE_S: Final = 1.0  # a launch its link never owned: stdin closed, then its group killed
_LP_OPENING: set[tuple[uuid.UUID, uuid.UUID]] = set()  # (person, computer) starts now opening
_LP_ENDING: set[asyncio.Task[None]] = set()  # late launches being ended (a cancelled start's)
_LP_CARDS: Final = 8  # approved cards read for one computer and digest, newest first
_LP_BUDGET: Final = "robot_link_start"
_LP_CAN, _LP_SERIAL = TransportKind.USB_CAN, TransportKind.USB_SERIAL
_LP_BOUND: Final = SimpleNamespace(state=None)  # the app state: its settings, `robot_pulls`


def bind_link_app(state: Any) -> None:
    """The app state at the API's startup, None at its shutdown (unbound: `LOCAL_ONLY`)."""
    _LP_BOUND.state = state


class LinkStarts:
    """`LINK_STARTS_PER_MINUTE` link starts per person in a sliding minute, in this process."""

    def __init__(self, per_window: int = lt.LINK_STARTS_PER_MINUTE, window_s: float = LINK_WINDOW_S,
                 clock: Callable[[], float] = time.monotonic) -> None:  # fmt: skip
        self._per_window, self._window_s, self._clock = per_window, window_s, clock
        self._seen: dict[uuid.UUID, deque[float]] = {}

    def take(self, user_id: uuid.UUID) -> int | None:
        """Count one start; None when it may go, else the seconds until it may (nothing taken)."""
        now = self._clock()
        seen = self._seen.setdefault(user_id, deque())
        while seen and now - seen[0] >= self._window_s:
            seen.popleft()
        if len(seen) >= self._per_window:
            return max(1, math.ceil(self._window_s - (now - seen[0])))
        seen.append(now)
        return None


LINK_STARTS = LinkStarts()


class _LpProcess:
    """A launched streamer's ssh process as the link reads it: its pipes as asyncio streams."""

    def __init__(self, started: Any, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                 transports: tuple[asyncio.BaseTransport, ...]) -> None:  # fmt: skip
        self.stdout, self.stdin = reader, writer
        self._started, self._transports = started, transports

    def close(self) -> None:
        for transport in self._transports:
            transport.close()

    async def wait(self) -> object:
        code = await asyncio.to_thread(self._started.proc.wait)
        self.close()
        return code

    def kill_group(self) -> None:
        self._started.kill_group()
        self.close()


async def streamer_link_process(started: Any) -> LinkProcess:
    """P10-07's launched `StreamerProcess` as the link's process: its pipes as asyncio streams."""
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=lt.CONTROL_LINE_MAX + 64)
    read = asyncio.StreamReaderProtocol(reader)
    out, _ = await loop.connect_read_pipe(lambda: read, started.proc.stdout)
    protocol = asyncio.StreamReaderProtocol(asyncio.StreamReader())
    try:
        inp, _ = await loop.connect_write_pipe(lambda: protocol, started.proc.stdin)
    except BaseException:  # K34 b: off the loop before any thread closes the file under it
        out.close()
        raise
    writer = asyncio.StreamWriter(inp, protocol, None, loop)
    return _LpProcess(started, reader, writer, (out, inp))


@dataclass(frozen=True, slots=True)
class LinkSeams:
    """A launched streamer as the link's process, and the link's decoder (None: its own child)."""

    process: Callable[[Any], Awaitable[LinkProcess]] = streamer_link_process
    decoder: lc.DecoderFactory | None = None


LINK_SEAMS = LinkSeams()


class _LpChoice(BaseModel):
    """The fields of a card's stored `shown` (1.18) a session reads, re-validated: DB text."""

    model_config = ConfigDict(extra="ignore", frozen=True, hide_input_in_errors=True)
    brain_id: uuid.UUID
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    carrier: Literal["udp", "ssh_only"]
    ros_workspace: str | None = Field(default=None, max_length=512)
    telemetry_port: int | None = Field(default=None, ge=1024, le=65535)


async def streamer_choice(
    db: AsyncSession, project_id: uuid.UUID, user_id: uuid.UUID, brain_id: uuid.UUID, sha256: str
) -> dict[str, Any] | None:
    """The newest approved install card of this member for this computer and digest (1.18)."""
    shown, card = ToolConfirmation.args["shown"], ToolConfirmation
    stmt = select(card.args).where(
        card.project_id == project_id, card.user_id == user_id, card.tool == lt.INSTALL_STREAMER,
        card.status == ConfirmationStatus.APPROVED,
        shown["brain_id"].as_string() == str(brain_id), shown["sha256"].as_string() == sha256,
    ).order_by(card.created_at.desc(), card.id.desc()).limit(_LP_CARDS)  # fmt: skip
    for args in await db.scalars(stmt):
        try:
            choice = _LpChoice.model_validate(args.get("shown") if isinstance(args, dict) else None)
        except ValidationError:
            continue
        if (choice.brain_id, choice.sha256) == (brain_id, sha256):
            return choice.model_dump(include={"carrier", "ros_workspace", "telemetry_port"})
    return None


@dataclass(frozen=True, slots=True)
class LinkGate:
    """One robot computer as planning left it: its refusal, or what its link opens with."""

    ref: str
    brain_id: uuid.UUID
    refusal: APIError | None = None
    target: Mapping[str, Any] = field(default_factory=dict, repr=False)
    fingerprint: str = field(default="", repr=False)
    sha: str = ""
    ssh_only: bool = False
    settings: lo.OfferSettings = lo.OfferSettings()


async def _lp_passed(local: Any, db: AsyncSession, actor: BenchActor, gate: LinkGate) -> LinkGate:
    """The gates in their order; each failure is its own `APIError`. Nothing reaches the robot."""
    from solus_api.hardware.device_watch import watcher_wanted  # imports the route stack

    state = _LP_BOUND.state
    if state is None or not watcher_wanted(state.settings.app_env, local):
        raise APIError(503, "source_unavailable", LOCAL_ONLY)
    project_id, user_id = actor.project_id, actor.user.id
    target, fingerprint = await ssh_hosts.target(db, project_id, user_id, local, gate.brain_id)
    if target.get("user") == "root":
        raise APIError(409, message=NOT_AS_ROOT)
    sha = (await asyncio.to_thread(local.robot_streams().build_streamer)).sha256
    note_streamer_build(sha)  # L7: part views compare install cards with it (no build there)
    choice = await streamer_choice(db, project_id, user_id, gate.brain_id, sha)
    if choice is None:
        raise APIError(409, "streamer_missing", STREAMER_MISSING)
    settings = await lo.read_offer_settings(db, project_id, actor.team_id, choice)
    return LinkGate(gate.ref, gate.brain_id, target=target, fingerprint=fingerprint, sha=sha,
                    ssh_only=choice["carrier"] == "ssh_only", settings=settings)  # fmt: skip


async def _lp_gate(local: Any, db: AsyncSession, actor: BenchActor, ref: str) -> LinkGate:
    gate = LinkGate(ref, endpoint_id(actor.project_id, ref))
    try:
        return await _lp_passed(local, db, actor, gate)
    except APIError as refusal:
        logger.info("robot link refused in planning: reason=%s brain=%s user=%s",
                    refusal.code, gate.brain_id, actor.user.id)  # fmt: skip
        return LinkGate(ref, gate.brain_id, refusal=refusal)


async def plan_links(
    local: Any, db: AsyncSession, actor: BenchActor, plan: SessionPlan
) -> tuple[Any, Mapping[str, str | None] | None]:
    """The runner and `routed` for `prepare_session` (1.14): `(local, None)` with no robot
    computer, else a `LinkRunner` and each computer's ref mapped to None. Pure: no ssh, no count."""
    brains = [brain.identity for brain in plan.config.per_brain() if brain.identity is not None]
    refs = dict.fromkeys(ident.device_ref for ident in brains if ident.kind is TransportKind.SSH)
    if not refs:
        return local, None
    gates = {ref: await _lp_gate(local, db, actor, ref) for ref in refs}
    runner = LinkRunner(local, actor=actor, plan=plan, gates=gates, bind=db.bind)
    return runner, dict.fromkeys(gates)


def session_for(runner: Any, session_id: uuid.UUID | None = None) -> uuid.UUID | None:
    """The session a `LinkRunner` opens (fresh, or an attach's), for its stills; else None."""
    if not isinstance(runner, LinkRunner):
        return None
    runner._session = session_id or uuid.uuid4()
    return runner._session


@dataclass(slots=True)
class _LpTopics:
    """W4: a session's planned topics by computer; planned one at a time (never both empty)."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    by: dict[str, frozenset[str]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class _LpPlanner:
    """`LinkPlanner`: `link_offer`'s plan (W4: other computers' topics `taken`), landing set."""

    bind: Any
    project_id: uuid.UUID
    user_id: uuid.UUID
    robot_id: uuid.UUID
    brain_ref: str
    topics: _LpTopics = field(default_factory=_LpTopics)

    async def plan(self, hello: lt.StreamerHello, offered: lt.StreamerOffered | None) -> Any:
        async with self.topics.lock, AsyncSession(self.bind, expire_on_commit=False) as db:
            by, ref = self.topics.by, self.brain_ref
            taken = frozenset().union(*(topics for k, topics in by.items() if k != ref))
            inputs = lo.OfferInputs(self.project_id, self.robot_id, ref, taken=taken)
            with bind_scope(await resolve_scope(db, self.project_id, self.user_id)):
                plan = await lo.plan_offer(db, inputs, hello, offered)
            by[ref] = frozenset(t.topic for t in plan.topics)
            return plan

    async def landing(self) -> frozenset[uuid.UUID]:
        async with AsyncSession(self.bind, expire_on_commit=False) as db:
            with bind_scope(await resolve_scope(db, self.project_id, self.user_id)):
                return await lo.landing_set(db, self.project_id, self.robot_id)


def _lp_host_sentence(error: Exception) -> str | None:
    """Onboarding's one fixed sentence for a robot computer's own failure, else None."""
    try:
        with ssh_host_devices.host_errors():
            raise error
    except ToolException as said:
        return said.message
    except Exception:  # noqa: BLE001 - not the computer's own outcome
        return None


def _lp_refusal(error: Exception) -> APIError:
    """A launch or link start that failed, as one fixed sentence (never ssh's or the robot's)."""
    outcome = getattr(error, "outcome", None)  # a word of P10-07's or onboarding's closed set
    logger.info("robot link start failed: error=%s outcome=%s", type(error).__name__, outcome)
    if outcome == "streamer_missing":
        return APIError(409, "streamer_missing", STREAMER_MISSING)
    return APIError(503, "source_unavailable", _lp_host_sentence(error) or LINK_START_FAILED)


async def _lp_udp(host: str, port: int) -> list[tuple[str, int]]:
    """The stored address resolved once, on this laptop, bounded: each family's first numeric
    answer in resolver order (the transport greets each, K34 c); an OSError when none (SSH)."""
    async with asyncio.timeout(LINK_RESOLVE_S):
        found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_DGRAM)
    firsts: dict[int, tuple[str, int]] = {}
    for family, *_, address in found:
        firsts.setdefault(family, (str(address[0]), port))
    if not firsts:
        raise OSError("unresolved")
    return list(firsts.values())


async def _lp_end(started: Any) -> None:
    """A launch its link never owned: ended through its own process (stdin, then its group)."""
    try:
        await asyncio.to_thread(started.end, _LP_END_GRACE_S)
    except Exception as exc:  # noqa: BLE001 - the start's own outcome is what the caller reads
        logger.warning("robot link launch could not be ended: error=%s", type(exc).__name__)


def _lp_late(launch: asyncio.Future[Any]) -> None:
    """A cancelled start's launch that landed after all: ended, held until it is."""
    if launch.cancelled() or launch.exception() is not None:
        return
    ending = asyncio.ensure_future(_lp_end(launch.result()))
    _LP_ENDING.add(ending)
    ending.add_done_callback(_LP_ENDING.discard)


async def _lp_spawn(streams: Any, gate: LinkGate) -> Any:
    """The launch off the loop; a cancel meanwhile ends the process when it lands."""
    launch = asyncio.ensure_future(asyncio.to_thread(
        streams.spawn_streamer, dict(gate.target), gate.fingerprint, gate.sha, "link"))  # fmt: skip
    try:
        return await asyncio.shield(launch)
    except asyncio.CancelledError:
        launch.add_done_callback(_lp_late)
        raise


class _LpRelayed:
    """A relayed serial board: its device facts are its relay's own; a refused send ends it. When
    a servo bus's gate ended it (R13 or R6, P12-15), a `link` entry for its own ref says why, in
    one of the closed list's sentences (`LinkRowFacts.error`); nothing before."""

    def __init__(self, ref: str, brain: str, gated: Callable[[str, str], Any]) -> None:
        self._ref, self._loop = ref, asyncio.get_running_loop()
        self._brain, self._gated = brain, gated  # the gate's key: (computer's brain id, ref)
        self._inner: Any = None
        self._ending: asyncio.Future[Any] | None = None
        self._why: str | None = None  # the gate's sentence, set on the loop at the end

    def over(self, inner: Any) -> _LpRelayed:
        self._inner = inner
        return self

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._inner, name)

    @property
    def tap(self) -> Any:
        return getattr(self._inner, "tap", None)

    @tap.setter
    def tap(self, value: Any) -> None:
        setattr(self._inner, "tap", value)  # noqa: B010 - the inner connection's own tap

    @property
    def device_facts(self) -> dict[str, Any]:
        facts = getattr(self._inner, "device_facts", None)
        own = facts if isinstance(facts, dict) else {}
        if self._why is None:
            return own
        return {**own, "link": {self._ref: lt.LinkRowFacts(carrier="ssh", error=self._why)}}

    def refused(self) -> None:
        """Called from the driver's thread when a frame was refused. A servo bus's gate is read
        here, while it is still open, for the sentence it ended the device with."""
        words = getattr(self._gated(self._brain, self._ref), "ended_with", None)
        self._loop.call_soon_threadsafe(self._end, words if isinstance(words, str) else None)

    def _end(self, words: str | None = None) -> None:
        self._why = self._why or words
        if self._ending is None and self._inner is not None:
            logger.warning("relayed board ended: ref=%s gated=%s", self._ref, words is not None)
            self._ending = asyncio.ensure_future(self._inner.aclose())


class LinkRunner:
    """The local runner of a robot with a robot computer (1.14); every other name is `local`'s."""

    def __init__(self, local: Any, *, actor: BenchActor, plan: SessionPlan,
                 gates: Mapping[str, LinkGate], bind: Any) -> None:  # fmt: skip
        self._local, self._actor, self._plan, self._bind = local, actor, plan, bind
        self._gates = dict(gates)
        self._behind: dict[str, tuple[str, TransportKind, str]] = {}
        for brain, stored in zip(plan.config.per_brain(), plan.owner.identity, strict=True):
            if brain.identity is not None and stored.via in self._gates:
                ident = brain.identity
                self._behind[ident.device_ref] = (stored.via, ident.kind, ident.binding)
        self._feeds: dict[tuple[str, str], Any] = {}
        self._session: uuid.UUID | None = None  # `session_for`: the session its link's stills are
        self._topics = _LpTopics()  # W4: one topic, one computer of this session

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._local, name)

    def listen_restarts(self, device_ref: str) -> Any:
        """Blocking. A relayed board: the computer says; its error raises (counted restarting)."""
        behind = self._behind.get(device_ref)
        if behind is None:
            return False if device_ref in self._gates else self._local.listen_restarts(device_ref)
        gate = self._gates[behind[0]]
        if behind[1] is not _LP_SERIAL or gate.refusal is not None:
            return False  # a CAN bus is only read; a refused computer opens nothing
        host = self._local.hosts().host(dict(gate.target), gate.fingerprint)
        return self._local.robot_streams().listen_restarts_remote(host, device_ref)

    async def open_robot(self, config: dict[str, Any], *, project_id: uuid.UUID,
                         user_id: uuid.UUID | None = None) -> Any:  # fmt: skip
        document = HardwareConfig.model_validate(config)
        ref = document.identity.device_ref if document.identity is not None else ""
        if ref in self._gates:
            return await self._open_link(self._gates[ref], project_id)
        behind = self._behind.get(ref)
        if behind is None:
            return await self._local.open_robot(config, project_id=project_id, user_id=user_id)
        gate, account = self._gates[behind[0]], user_id or self._actor.user.id
        if gate.refusal is not None:
            raise gate.refusal
        if behind[1] is _LP_CAN:
            feed, streams = self._feed(gate.ref, behind[2]), self._local.robot_streams()
            return await asyncio.to_thread(streams.open_link_can, document, feed,
                                           project_id=project_id, user_id=account)  # fmt: skip
        if behind[1] is not _LP_SERIAL:
            raise APIError(422, "validation_error", NOT_READ_BEHIND)
        return await self._open_relayed(gate, document, ref, project_id, account)

    def _feed(self, computer: str, iface: str) -> Any:
        return self._feeds.setdefault((computer, iface), self._local.robot_streams().FrameFeed())

    async def _open_relayed(self, gate: LinkGate, document: HardwareConfig, ref: str,
                            project_id: uuid.UUID, user_id: uuid.UUID) -> _LpRelayed:  # fmt: skip
        streams = self._local.robot_streams()
        relayed = _LpRelayed(ref, str(gate.brain_id), streams.gated)
        try:
            host = await asyncio.to_thread(self._local.hosts().host, dict(gate.target),
                                           gate.fingerprint)  # fmt: skip
            inner = await asyncio.to_thread(streams.open_relayed, host, document,
                                            project_id=project_id, user_id=user_id,
                                            on_refused=relayed.refused)  # fmt: skip
        except streams.RemoteBusRefusedError as refused:  # R6: the servo bus was not quiet at open
            raise APIError(409, "bus_refused", refused.words) from None
        except Exception as error:
            sentence = _lp_host_sentence(error)
            if sentence is None:
                raise
            raise APIError(503, "source_unavailable", sentence) from None
        return relayed.over(inner)

    async def _take_start(self) -> None:
        """One link-start token (1.16), else the refusal, its event committed in its own session."""
        user = self._actor.user
        retry = LINK_STARTS.take(user.id)
        if retry is None:
            return
        async with AsyncSession(self._bind, expire_on_commit=False) as own:
            emit_event(own, user=user, event_type="rate_limit.exceeded",
                       team_id=self._actor.team_id, project_id=self._actor.project_id,
                       payload={"budget": _LP_BUDGET, "retry_after_seconds": retry})  # fmt: skip
            await own.commit()
        logger.info("robot link start rate limited: user=%s retry_after=%s", user.id, retry)
        raise APIError(429, "rate_limited", LINK_TOO_OFTEN, headers={"Retry-After": str(retry)})

    async def _open_link(self, gate: LinkGate, project_id: uuid.UUID) -> lc.RobotLinkConnection:
        """Every gate passed: one opener per person and computer, the token, then the launch."""
        if gate.refusal is not None:
            raise gate.refusal
        opening = (self._actor.user.id, gate.brain_id)
        if opening in _LP_OPENING:  # no await between this check and the add below
            logger.info("robot link start refused: reason=opening brain=%s user=%s",
                        gate.brain_id, self._actor.user.id)  # fmt: skip
            raise APIError(409, message=LINK_OPENING)
        _LP_OPENING.add(opening)
        try:
            await self._take_start()
            return await self._launch(gate, project_id)
        finally:
            _LP_OPENING.discard(opening)

    async def _launch(self, gate: LinkGate, project_id: uuid.UUID) -> lc.RobotLinkConnection:
        """The launch (ssh), then the link's start; what was launched and not yet the link's is
        ended here, on a failure or a cancel alike."""
        streams, seams, stills = self._local.robot_streams(), LINK_SEAMS, self._stills(project_id)
        try:
            started = await _lp_spawn(streams, gate)
        except Exception as error:
            raise _lp_refusal(error) from None
        process: LinkProcess | None = None
        try:
            process = await seams.process(started)
            conn = lc.RobotLinkConnection(
                process, self._setup(gate, started, seams),
                udp_target=partial(_lp_udp, str(gate.target.get("host"))),
                recording_factory=self._recording(gate, project_id), stills_factory=stills,
            )  # fmt: skip
        except BaseException as error:
            if isinstance(process, _LpProcess):  # K34 b: its pipes off the loop, then the files
                process.close()
            await _lp_end(started)
            if not isinstance(error, Exception):
                raise
            raise _lp_refusal(await asyncio.to_thread(started.exit_error)) from None
        try:
            await conn.start()  # from here the link owns the process: its start ends it on failure
        except Exception:
            self._topics.by.pop(gate.ref, None)  # W4: a computer that did not start streams none
            raise _lp_refusal(await asyncio.to_thread(started.exit_error)) from None
        logger.info("robot link opened: brain=%s user=%s ssh_only=%s", gate.brain_id,
                    self._actor.user.id, gate.ssh_only)  # fmt: skip
        return conn

    def _stills(self, project_id: uuid.UUID) -> Any:
        state, session = _LP_BOUND.state, self._session  # P10-27S: the owner's stills, its session
        return None if state is None or session is None else robot_stills_factory(
            still_broker_of(state), user_id=self._actor.user.id, project_id=project_id,
            session_id=session)  # fmt: skip

    def _setup(self, gate: LinkGate, started: Any, seams: LinkSeams) -> lc.RobotLinkSetup:
        planner = _LpPlanner(self._bind, self._actor.project_id, self._actor.user.id,
                             self._plan.subject_id, gate.ref, self._topics)  # fmt: skip
        mine = (gate.ref, _LP_CAN)
        cans = [i for computer, kind, i in self._behind.values() if (computer, kind) == mine]
        extra: dict[str, Any] = {} if seams.decoder is None else {"decoder_factory": seams.decoder}
        if (session := self._session) is not None:  # X2: the session's owner's link events
            actor = self._actor
            extra["events"] = LinkEventSink(LinkEventScope(
                bind=self._bind, user_id=actor.user.id, team_id=actor.team_id,
                project_id=actor.project_id, session_id=session))  # fmt: skip
        return lc.RobotLinkSetup(
            brain_id=gate.brain_id, brain_ref=gate.ref, nonce=started.nonce, sha=gate.sha,
            planner=planner, settings=gate.settings, ssh_only=gate.ssh_only,
            can_feeds={iface: self._feed(gate.ref, iface) for iface in cans}, **extra,
        )  # fmt: skip

    def _recording(self, gate: LinkGate, project_id: uuid.UUID) -> lc.AttachmentFactory | None:
        """P10-19's attachment of the robot's recording, when this app has its pull service."""
        make = getattr(getattr(_LP_BOUND.state, "robot_pulls", None), "recording_for", None)
        if not callable(make):
            return None
        return partial(make, user_id=self._actor.user.id, project_id=project_id,
                       brain_id=gate.brain_id)  # fmt: skip
