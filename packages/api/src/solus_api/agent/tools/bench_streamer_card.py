"""SOLUSDEV-330 P10-17 — SOL's `bench.install_streamer` card (P10 spec 1.18, ADR-034 as amended).

Puts Live Bench's streamer on a robot computer the member connected, once per computer and digest,
with its carrier, ROS workspace (EXACTLY an approved folder) and telemetry port, kept in the stored
`shown` alone (`StreamerCardShown`, what a session reads). A call passes onboarding's public gates,
then ONE probe runs on the robot (`PROBES_PER_MINUTE` a person); a refusal parks nothing. Preview
and run replay the STORED arguments and refuse when the computer, its user or the digest changed;
the run installs, checks one launch's hello, says bye, regates and emits the event."""

from __future__ import annotations

import asyncio
import functools
import logging
import re
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Annotated, Any, ClassVar, Final, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.agent.cards import fitted, single_line
from solus_api.agent.preview_refusal import PreviewRefusal
from solus_api.agent.tools.bench_baseline_card import NEEDS_CARD, PROJECT_GONE
from solus_api.agent.tools.hardware_host_cards import ScanLimit
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolDescriptor, ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.contracts.action_gate import Card
from solus_api.core.errors import APIError
from solus_api.hardware.ssh_host_devices import RemoteTarget, gated_host, host_errors, regate
from solus_api.hardware.ssh_host_facts import USER_PATTERN
from solus_api.hardware.ssh_hosts import target
from solus_api.livebench.robot_link import link_types as lt
from solus_api.models import GraphEntity, Project, User
from solus_api.services.events import emit_event

logger = logging.getLogger("solus.agent.tools.bench_streamer_card")

CONSENT: Final = "Install Live Bench's streamer on the shown robot computer"
INSTALLED_EVENT: Final = "bench.streamer_installed"
CHANGED_SINCE: Final = "The robot computer or the streamer changed since this card. Ask SOL again."
AS_ROOT: Final = "Solus does not act as root on a robot computer: connect as an ordinary user."
BAD_ARGS: Final = (
    "bench.install_streamer takes host_id, and optionally carrier (udp or ssh_only), "
    "ros_workspace (an approved folder) and telemetry_port (1024 to 65535). Nothing was parked."
)
NOT_APPROVED: Final = (
    "ros_workspace must be exactly one of the folders you approved on this computer "
    "(hardware.approve_host_folder). Nothing was parked."
)
BAD_FOLDER: Final = (
    "That folder cannot be used as a ROS workspace: its path has a space or a shell character."
)
TOO_OFTEN: Final = (
    f"Solus looks at a robot computer for this card at most {lt.PROBES_PER_MINUTE} times a "
    "minute; wait a minute and ask again."
)
NOT_THIS_ONE: Final = "The streamer on the robot computer is not the one this card showed."
#: The facade's `StreamerStartError` outcomes, each one fixed Solus sentence (never ssh's text).
FAILURES: Final = {
    "python_old": "This computer's Python 3 is too old for the Live Bench streamer.",
    "install_failed": "The streamer could not be written on the robot computer.",
    "refused": "The robot computer refused the streamer: it runs only as an ordinary user.",
    "streamer_mismatch": NOT_THIS_ONE,
    "streamer_missing": "The streamer was not found on the robot computer after the install.",
    "timeout": "The robot computer's streamer did not answer in time.",
    "protocol": "The robot computer did not answer as the Live Bench streamer does.",
}
_BSC_TIMEOUT_S: Final = 120.0  # the install (60 s) and one launch (hello 20 s, end 3 s)
_BSC_WINDOW_S: Final = 60
_BSC_PROBES: Final = ScanLimit(per_window=lt.PROBES_PER_MINUTE, window_s=float(_BSC_WINDOW_S))
_BSC_BYTES_MAX: Final = 16 * 1024 * 1024  # the zipapp's size bound
_BSC_MIB, _BSC_GIB = 1024 * 1024, 1024 * 1024 * 1024
_BSC_UUID: Final = "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
_BSC_COMPUTER: Final = r"^[a-z_][a-z0-9_.-]{0,31}@[^\s@]{1,255}:[0-9]{1,5}$"
_BSC_GRAMMAR: Final = re.compile(lt.WORKSPACE_PATTERN)
_BSC_TARGET: Final = ("brain_id", "host", "user", "port")
_BSC_CODES: Final = {404: ToolErrorCode.NOT_FOUND, 409: ToolErrorCode.UNAVAILABLE}
_BSC_UDP: Final = "UDP, one port per session, encrypted (ChaCha20-Poly1305)"
_BSC_VIDEO: Final = {"hardware": "hardware H.264", "x264": "x264 (software)"}
_BSC_MORE: Final = (
    "Each session reads the ROS graph with a reader process, encodes video, opens one UDP port "
    "and keeps a recorded run's copy on the computer until Solus pulls it back."
)
_BSC_RECORDINGS: Final = (
    f"~/.solus/recordings/, at most {lt.ROBOT_RUN_CAP // _BSC_MIB} MB a run and "
    f"{lt.ROBOT_TOTAL_CAP // _BSC_GIB} GB in all, never below {lt.ROBOT_FREE_FLOOR // _BSC_GIB} "
    "GB free; removed only after Solus copies and checks them, or when you delete them"
)
_BSC_LIMITS: Final = (
    "No root, no service; nothing runs between sessions except while a recording is copied back"
)


def _bsc_workspace(value: str) -> str:
    """The robot's reader grammar: absolute, no `..`, none of space `;` `$` quote `\\` newline."""
    fits = 2 <= len(value) <= lt.WORKSPACE_MAX_CHARS and ".." not in value
    if not fits or _BSC_GRAMMAR.fullmatch(value) is None:
        raise ValueError("off the reader's grammar")
    return value


_Port = Annotated[int, Field(ge=1024, le=65535)]
_Carrier = Literal["udp", "ssh_only"]
_Can = Annotated[str, Field(pattern=lt.CAN_IFACE_PATTERN)]
_Workspace = Annotated[str, AfterValidator(_bsc_workspace)]  # its length bound included
_Strict = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)


class StreamerCardEncoders(BaseModel):
    model_config = _Strict
    h264: Literal["hardware", "x264"] | None
    vp8: bool
    jpeg: bool


class StreamerCardShown(BaseModel):
    """What the card shows and the approval replays (1.18, plus `can` for the Network row)."""

    model_config = _Strict
    brain_id: str = Field(pattern=_BSC_UUID)
    computer: str = Field(min_length=5, max_length=300, pattern=_BSC_COMPUTER)
    user: str = Field(pattern=USER_PATTERN)
    sha256: str = Field(pattern="^[0-9a-f]{64}$")
    bytes: int = Field(ge=1, le=_BSC_BYTES_MAX)
    carrier: _Carrier
    ros_workspace: _Workspace | None
    telemetry_port: _Port | None
    cipher: Literal["chacha20poly1305", "none"]
    encoders: StreamerCardEncoders
    distros: list[lt.DistroWord] = Field(max_length=len(lt.DISTROS))
    python: str = Field(pattern=r"^3\.[0-9]{1,3}\.[0-9]{1,3}$")
    can: list[_Can] = Field(max_length=lt.HELLO_CAN_MAX)


class StreamerCardArgs(BaseModel):
    """A call's arguments: the model's, and once parked the `shown` Solus stamped."""

    model_config = _Strict
    host_id: str = Field(pattern=_BSC_UUID)
    carrier: _Carrier = "udp"
    ros_workspace: str | None = Field(default=None, min_length=1, max_length=lt.WORKSPACE_MAX_CHARS)
    telemetry_port: _Port | None = None
    shown: StreamerCardShown | None = None


#: A PARKED call's arguments: the model's, plus `shown`; never the model's to send.
_BSC_STORED: Final = {**StreamerCardArgs.model_json_schema(), "required": ["host_id", "shown"]}


def _bsc_parsed(args: Mapping[str, Any]) -> StreamerCardArgs | None:
    """The arguments, validated as untrusted input (the model's, or a stored row's DB text)."""
    try:
        return StreamerCardArgs.model_validate(dict(args))
    except ValidationError:
        return None


def _bsc_stored(args: Mapping[str, Any]) -> StreamerCardShown:
    """A parked card's `shown`, for the brain its call named; else this runs only once approved."""
    held = _bsc_parsed(args)
    shown = None if held is None else held.shown
    if held is None or shown is None or shown.brain_id != held.host_id.lower():
        raise ToolException(NEEDS_CARD, code=ToolErrorCode.UNAUTHORIZED)
    return shown


def _bsc_folder(workspace: str | None, approved: tuple[str, ...]) -> None:
    """A named workspace is EXACTLY one of the approved folders and passes the reader's grammar."""
    if workspace is not None and workspace not in approved:
        raise ToolException(NOT_APPROVED, code=ToolErrorCode.INVALID_ARGS)
    try:
        _bsc_workspace("/." if workspace is None else workspace)  # "/.": none named, nothing
    except ValueError:
        raise ToolException(BAD_FOLDER, code=ToolErrorCode.INVALID_ARGS) from None


def _bsc_computer(spec: Mapping[str, Any]) -> str:
    host = str(spec["host"])
    return f"{spec['user']}@{f'[{host}]' if ':' in host else host}:{spec['port']}"


def _bsc_shown(
    ask: StreamerCardArgs, spec: Mapping[str, Any], built: Any, facts: Any
) -> StreamerCardShown:
    """The record's computer, the build's digest and the probe's facts (robot bytes: validated)."""
    held = facts if isinstance(facts, Mapping) else {}
    try:
        return StreamerCardShown.model_validate({
            "brain_id": str(spec["brain_id"]), "computer": _bsc_computer(spec),
            "user": str(spec["user"]), "sha256": built.sha256, "bytes": len(built.pyz),
            **ask.model_dump(include={"carrier", "ros_workspace", "telemetry_port"}),
            **{key: held.get(key) for key in ("cipher", "encoders", "distros", "can")},
            "python": ".".join(str(part) for part in held.get("py") or ()),
        })  # fmt: skip
    except (ValidationError, TypeError):
        logger.info("streamer card probe refused: reason=facts brain=%s", spec["brain_id"])
        raise ToolException(FAILURES["protocol"], code=ToolErrorCode.UNAVAILABLE) from None


def _bsc_same(shown: StreamerCardShown, spec: Mapping[str, Any], sha256: str) -> None:
    """The card's computer, user and digest are still the record's and the build's."""
    if spec["user"] == "root":
        raise ToolException(AS_ROOT, code=ToolErrorCode.UNAUTHORIZED)
    if (shown.computer, shown.user, shown.sha256) != (_bsc_computer(spec), spec["user"], sha256):
        logger.info("streamer card is stale brain=%s", shown.brain_id)
        raise ToolException(CHANGED_SINCE, code=ToolErrorCode.UNAVAILABLE)


@contextmanager
def _bsc_refusals(brain_id: uuid.UUID) -> Iterator[None]:
    """A robot computer's failure as one fixed sentence (onboarding's, or `FAILURES` by name)."""
    try:
        with host_errors():
            yield
    except ToolException:
        logger.info("streamer card refused by the robot computer brain=%s", brain_id)
        raise
    except Exception as exc:
        outcome = getattr(exc, "outcome", None)
        if type(exc).__name__ != "StreamerStartError" or not isinstance(outcome, str):
            raise
        word = outcome if outcome in FAILURES else "protocol"
        logger.info("streamer card failed: outcome=%s brain=%s", word, brain_id)
        code = ToolErrorCode.TIMEOUT if word == "timeout" else ToolErrorCode.UNAVAILABLE
        raise ToolException(FAILURES[word], code=code) from None


def _bsc_launch_check(streams: Any, target_: Mapping[str, Any], fingerprint: str, sha: str) -> bool:
    """One `link` launch: whether its hello names `sha` (then bye); always ended in this call."""
    started = streams.spawn_streamer(target_, fingerprint, sha, "link")
    try:
        hello = started.read_hello()
        matched = isinstance(hello, Mapping) and hello.get("sha") == sha
        if matched:
            started.bye()
        return matched
    finally:
        started.end()


def _bsc_network(shown: StreamerCardShown) -> str:
    words = "SSH only" if shown.carrier == "ssh_only" else _BSC_UDP
    if shown.carrier == "udp" and shown.cipher == "none":
        words = "SSH only: no cipher library on this computer"
    if shown.telemetry_port is not None:
        words += f"; 127.0.0.1:{shown.telemetry_port} for your code's telemetry"
    return f"{words}; reads CAN {', '.join(shown.can)}, never sends" if shown.can else words


def _bsc_ros(shown: StreamerCardShown) -> str:
    if not shown.distros:
        return "no ROS 2 found on this computer"
    words = [f"a reader process on {' or '.join(shown.distros)}, domain from the project "
             "settings or the computer's own", "this computer only"]  # fmt: skip
    if shown.ros_workspace is not None:
        words.append(f"workspace {shown.ros_workspace}")
    return "; ".join([*words, "its middleware opens its own local sockets while it runs"])


def _bsc_card_rows(shown: StreamerCardShown) -> list[dict[str, Any]]:
    """Every row the card shows, all of them (never "and N more")."""
    grouped = " ".join(shown.sha256[i : i + 8] for i in range(0, len(shown.sha256), 8))
    software = "VP8 (software)" if shown.encoders.vp8 else "none: numbers only"
    video = _BSC_VIDEO.get(shown.encoders.h264 or "") or software
    rows = {
        "Computer": shown.computer, "File": f"~/.solus/stream/ {grouped}",
        "Size": f"{shown.bytes} bytes",
        "Runs as": f"{shown.user}, over SSH, only during a session or a recording copy",
        "Network": _bsc_network(shown), "ROS": _bsc_ros(shown), "Video": video,
        "Recordings": _BSC_RECORDINGS, "Limits": _BSC_LIMITS,
    }  # fmt: skip
    return [{"label": k, "before": None, "after": single_line(v, 400)} for k, v in rows.items()]


class InstallStreamer:
    """`bench.install_streamer`, as the member, behind an approval card (the module docstring)."""

    name: ClassVar[str] = lt.INSTALL_STREAMER
    description: ClassVar[str] = (
        "Set up Live Bench streaming on a connected robot computer (host_id): installs a small "
        "streamer in ~/.solus/stream/ that runs only during a bench session or a recording copy. "
        "carrier ssh_only keeps data on SSH. ros_workspace: an approved folder. Parks a card."
    )
    params: ClassVar[dict[str, Any]] = {
        "type": "object", "additionalProperties": False, "required": ["host_id"],
        "properties": {
            "host_id": {"type": "string", "pattern": _BSC_UUID},
            "carrier": {"type": "string", "enum": ["udp", "ssh_only"]},
            "ros_workspace": {"type": "string", "minLength": 1,
                              "maxLength": lt.WORKSPACE_MAX_CHARS},
            "telemetry_port": {"type": "integer", "minimum": 1024, "maximum": 65535},
        },
    }  # fmt: skip
    stored_params: ClassVar[dict[str, Any]] = _BSC_STORED
    requires_complete_preview: ClassVar[bool] = True
    card_resumes: ClassVar[bool] = True

    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], project_id: uuid.UUID,
        user_id: uuid.UUID, local: Any,
    ) -> None:  # fmt: skip
        self.sessions, self.project_id = sessions, project_id
        self.user_id, self.local = user_id, local
        self.descriptor = ToolDescriptor(
            name=self.name, description=self.description, params=self.params,
            returns={"type": "object"}, timeout_seconds=_BSC_TIMEOUT_S,
            requires_confirmation=True, consent_summary=CONSENT,
        )  # fmt: skip

    def working(self, args: dict[str, Any]) -> str:
        return "Looking at the robot computer for Live Bench"

    async def stored_args(self, args: dict[str, Any]) -> dict[str, Any]:
        """The model's arguments with `shown`: gated, checked, ONE probe; a refusal parks none."""
        ask = _bsc_parsed(args)
        if ask is None or ask.shown is not None:
            raise ToolException(BAD_ARGS, code=ToolErrorCode.INVALID_ARGS)
        async with self.sessions() as session:
            remote, spec = await self._gate(session, ask.host_id)
            approved = await self._approved(session, remote.brain_id)
        _bsc_folder(ask.ros_workspace, approved)
        await self._take_probe()
        streams = self.local.robot_streams()
        built = await asyncio.to_thread(streams.build_streamer)
        target_ = {key: spec[key] for key in _BSC_TARGET}
        with _bsc_refusals(remote.brain_id):
            facts = await asyncio.to_thread(streams.probe_streamer, target_, remote.fingerprint)
        return {**args, "shown": _bsc_shown(ask, spec, built, facts).model_dump()}

    async def preview(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        """The stored `shown`'s rows while record and build match it (nothing reaches the robot)."""
        try:
            shown = _bsc_stored(args)
            async with self.sessions() as session:
                spec = await self._spec(session, uuid.UUID(shown.brain_id))
            built = await asyncio.to_thread(self.local.robot_streams().build_streamer)
            _bsc_same(shown, spec, built.sha256)
        except ToolException as exc:
            same = exc.message == CHANGED_SINCE
            words = exc.message if same else f"{exc.message.rstrip('.')}. Nothing was applied."
            raise PreviewRefusal(words) from None
        return _bsc_card_rows(shown)

    def card(self, stored: dict[str, Any]) -> Card:
        computer = _bsc_stored(stored).computer
        return Card(**fitted({
            "kind": "approval", "title": f"Approve: let Live Bench stream from {computer}",
            "body": f"Puts the Live Bench streamer in ~/.solus/stream/ on {computer}. It runs only "
                    "while a bench session from that computer is open, and while Solus copies a "
                    "recorded run back afterwards.",
            "more": _BSC_MORE, "primary": "Set up", "secondary": "Not now",
            "receipt": single_line(f"Live Bench can stream from {computer}", 160),
        }))  # fmt: skip

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        """The approved card's STORED call only: regated, rechecked, installed, tried, recorded."""
        shown = _bsc_stored(args)
        async with self.sessions() as session:
            remote, spec = await self._gate(session, shown.brain_id)
        streams = self.local.robot_streams()
        built = await asyncio.to_thread(streams.build_streamer)
        _bsc_same(shown, spec, built.sha256)
        target_, fingerprint = {key: spec[key] for key in _BSC_TARGET}, remote.fingerprint
        with _bsc_refusals(remote.brain_id):
            install = functools.partial(streams.install_streamer, built=built)
            await asyncio.to_thread(install, target_, fingerprint)
            check = functools.partial(_bsc_launch_check, streams, target_, fingerprint)
            matched = await asyncio.to_thread(check, shown.sha256)
        if not matched:
            logger.info("streamer card refused: reason=hello_digest brain=%s", remote.brain_id)
            raise ToolException(NOT_THIS_ONE, code=ToolErrorCode.TOOL_ERROR)
        async with self.sessions() as session:  # the owner gate again in the request that records
            await regate(session, self.project_id, self.user_id, self.local, remote)
            payload = {"brain_id": shown.brain_id, "bytes": shown.bytes, "carrier": shown.carrier,
                       "workspace": shown.ros_workspace is not None}  # fmt: skip
            await self._emit(session, INSTALLED_EVENT, payload)
        logger.info("streamer installed brain=%s project=%s", remote.brain_id, self.project_id)
        return {"host_id": shown.brain_id, "installed": True, "carrier": shown.carrier}

    async def _gate(
        self, session: AsyncSession, host_id: object
    ) -> tuple[RemoteTarget, dict[str, Any]]:
        """Onboarding's gate (nothing reaches the robot before it), then root refused."""
        remote = await gated_host(session, self.project_id, self.user_id, self.local, host_id)
        spec = await self._spec(session, remote.brain_id)
        if spec["user"] == "root":
            raise ToolException(AS_ROOT, code=ToolErrorCode.UNAUTHORIZED)
        return remote, spec

    async def _spec(self, session: AsyncSession, brain_id: uuid.UUID) -> dict[str, Any]:
        """The runner's target from Solus's record, for the member who connected it."""
        try:
            spec, _ = await target(session, self.project_id, self.user_id, self.local, brain_id)
        except APIError as exc:
            code = _BSC_CODES.get(exc.status_code, ToolErrorCode.TOOL_ERROR)
            raise ToolException(exc.message, code=code) from None
        return spec

    async def _approved(self, session: AsyncSession, brain_id: uuid.UUID) -> tuple[str, ...]:
        brain = await session.get(GraphEntity, brain_id)
        held = (None if brain is None else brain.attrs.get("approved_folders")) or []
        return (
            tuple(item for item in held if isinstance(item, str)) if isinstance(held, list) else ()
        )

    async def _take_probe(self) -> None:
        """A probe token; past them the event is committed in its own session, then refused."""
        if _BSC_PROBES.take(self.user_id):
            return
        logger.info("streamer card probe limited project=%s user=%s", self.project_id, self.user_id)
        async with self.sessions() as session:
            payload = {"budget": "robot_probe", "retry_after_seconds": _BSC_WINDOW_S}
            await self._emit(session, "rate_limit.exceeded", payload)
        raise ToolException(TOO_OFTEN, code=ToolErrorCode.UNAVAILABLE)

    async def _emit(self, session: AsyncSession, event: str, payload: dict[str, Any]) -> None:
        """One data event as the member, committed in `session`."""
        user = await session.get(User, self.user_id)
        project = await session.get(Project, self.project_id)
        if user is None or project is None:
            raise ToolException(PROJECT_GONE, code=ToolErrorCode.NOT_FOUND)
        emit_event(session, user=user, event_type=event, team_id=project.team_id,
                   project_id=self.project_id, payload=payload)  # fmt: skip
        await session.commit()


def register_bench_streamer_card(
    registry: ToolRegistry, sessions: async_sessionmaker[AsyncSession], project_id: uuid.UUID,
    *, user_id: uuid.UUID, local: Any,
) -> None:  # fmt: skip
    """The card beside the session tools, only with a local runner; it reads nothing of `local`."""
    registry.register(InstallStreamer(sessions, project_id, user_id, local))


__all__ = ["CONSENT", "INSTALLED_EVENT", "InstallStreamer", "StreamerCardArgs",
           "StreamerCardShown", "register_bench_streamer_card"]  # fmt: skip
