"""Local source catalog for the bench-session routes (SOLUSDEV-72).

What is on THIS machine, honestly: simulators probed without importing them, and
serial devices keyed by USB serial number rather than tty path. The API loads
this module through an optional runtime import (no declared dependency — the
package arrow points livebench → solus-api), so a server without livebench
reports every local source unavailable instead of lying or crashing.

Identity rule (the safety property): a `real` session binds to a device by its
USB serial, resolved here to the `/dev/serial/by-id` symlink that EMBEDS that
serial — so a reconnect after re-enumeration reopens the same physical arm, never
whatever inherited its old tty number. Identical or absent serials refuse with
candidates rather than guess (RBT-03 posture); an explicit, still-enumerated
user-confirmed path is the only way past that refusal.

Factories lazy-import their heavy modules: listing availability must never pay
for (or crash on) `import mujoco`.
"""

import asyncio
import dataclasses
import hashlib
import importlib.util
import logging
import os
import re
import shutil
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast
from uuid import UUID

from solus_api.hardware.config import (
    TRANSPORT_PREFIX,
    FieldProvenance,
    HardwareConfig,
    ProtocolBinding,
    ProvenanceRecord,
    TransportBinding,
    TransportKind,
)
from solus_api.livebench.sessions import (
    AmbiguousDeviceError,
    DeviceNotFoundError,
    SerialPurpose,
)

from livebench.hardware.cameras import CameraDevice, enumerate_cameras
from livebench.recognition.passive import (
    PORT_BINDING_PREFIX,
    PortIdentity,
    binding_key,
    enumerate_usb_serial,
)
from livebench.sim.gazebo_family import family_on_disk
from livebench.telemetry.stream_live import PacketStreamLiveConnection

if TYPE_CHECKING:
    from livebench.hardware.bus_ops import BusHandle
    from livebench.hardware.connection import RobotConnection
    from livebench.hardware.registries import Registries
    from livebench.hardware.replay import Recording
    from livebench.hardware.repo_config import RepoConfigMatch, RepoParserRegistry

__all__ = [
    "AmbiguousDeviceError",
    "DeviceNotFoundError",
    "available_simulators",
    "list_devices",
    "resolve_serial_device",
    "open_mujoco",
    "open_gazebo",
    "open_mcap",
    "open_replay",
    "open_robot",
    "open_serial",
    "detect_devices",
    "hosts",
    "propose_device",
    "pause_serial",
    "open_bus",
    "bus_rules",
    "parse_repo_configs",
    "list_cameras",
]

logger = logging.getLogger(__name__)

#: Where an Isaac Sim build normally lives on a dev box; overridable per call.
DEFAULT_ISAAC_ROOT = Path.home() / "isaacsim"

#: LB-01's hinged rod: real physics (gravity swings it from rest, `qvel` climbs),
#: small enough to compile instantly. The one-click demo scene.
DEMO_SCENE_NAME = "demo"
DEMO_SCENE_XML = """
<mujoco model="demo">
  <option timestep="0.002" gravity="0 0 -9.81"/>
  <worldbody>
    <body name="arm" pos="0 0 1">
      <joint name="rod" type="hinge" axis="0 1 0"/>
      <geom name="rod_geom" type="capsule" fromto="0 0 0 0.5 0 0" size="0.02" mass="1"/>
    </body>
  </worldbody>
</mujoco>
"""

_DEFAULT_BAUD = 115200


@dataclass(frozen=True)
class SimulatorAvailability:
    """One simulator's honest presence claim on this machine."""

    kind: str
    available: bool
    reason: str | None = None


@dataclass(frozen=True)
class LocalDevice:
    """One enumerated serial device plus its stable-identity facts."""

    identity: PortIdentity
    by_id_path: str | None
    ambiguous: bool


def available_simulators(
    *,
    find_spec: Callable[[str], object | None] = importlib.util.find_spec,
    which: Callable[[str], str | None] = shutil.which,
    isaac_root: Path = DEFAULT_ISAAC_ROOT,
    env: Mapping[str, str] | None = None,
) -> list[SimulatorAvailability]:
    """Probe-only: no simulator module is imported to answer "is it here?"."""
    mujoco_present = find_spec("mujoco") is not None
    gazebo_family = _gazebo_family(which, os.environ if env is None else env)
    isaac_present = isaac_root.is_dir()
    return [
        SimulatorAvailability(
            kind="mujoco",
            available=mujoco_present,
            reason=None if mujoco_present else "mujoco is not installed on this machine",
        ),
        SimulatorAvailability(
            kind="gazebo",
            available=gazebo_family is not None,
            # SOLUSDEV-322: the family is named here only; which family SOL may drive comes
            # from the machine's derived `simulators` attr, never from this process's probe.
            reason=(
                f"Gazebo detected ({gazebo_family} family)"
                if gazebo_family
                else (
                    "Gazebo is not installed (no `gz`, `ign` or `gzserver` CLI under "
                    "SOLUS_GAZEBO_PATH or on PATH)"
                )
            ),
        ),
        SimulatorAvailability(
            kind="isaac",
            available=False,  # never a startable session provider (ADR-014: read its data)
            reason=(
                "Isaac Sim detected — stream live via the Isaac direct script, "
                "or replay an MCAP recording"
                if isaac_present
                else "Isaac Sim is not installed on this machine"
            ),
        ),
    ]


#: Newest family first: a modern `gz` (Harmonic+), `ign` (Fortress), then classic Gazebo 11.
_GAZEBO_FAMILY_BINARIES = (
    ("gz", "gz"),
    ("ign", "ignition"),
    ("gzserver", "classic"),
    ("gazebo", "classic"),
)


def _gazebo_family(which: Callable[[str], str | None], env: Mapping[str, str]) -> str | None:
    """`SOLUS_GAZEBO_PATH` (where the session providers resolve binaries) is authoritative;
    PATH is only a detection fallback (P8 finding F1). Looks at files, runs nothing."""
    return family_on_disk(env) or next(
        (family for exe, family in _GAZEBO_FAMILY_BINARIES if which(exe)), None
    )


def _by_id_map(by_id_dir: Path) -> dict[str, str]:
    """`realpath(device) → by-id symlink` for every stable serial alias present."""
    if not by_id_dir.is_dir():
        return {}
    mapping: dict[str, str] = {}
    for link in sorted(by_id_dir.iterdir()):
        try:
            mapping[str(link.resolve())] = str(link)
        except OSError:  # a vanished symlink mid-scan is not an error
            continue
    return mapping


def list_devices(
    *,
    identities: list[PortIdentity] | None = None,
    by_id_dir: Path = Path("/dev/serial/by-id"),
    by_id: Mapping[str, str] | None = None,
) -> list[LocalDevice]:
    """Enumerated USB-serial devices with by-id paths and ambiguity flags. `by_id` (realpath →
    alias) replaces the read of `by_id_dir`: a robot computer's devices carry the ones its
    relay listed.

    A device is ambiguous when it has no binding key or shares it with another
    device — exactly the cases where binding cannot discriminate and the UI must
    make the user pick explicitly.
    """
    found = enumerate_usb_serial() if identities is None else identities
    aliases = _by_id_map(by_id_dir) if by_id is None else by_id
    counts = Counter(key for identity in found if (key := binding_key(identity)) is not None)
    return [
        LocalDevice(
            identity=identity,
            by_id_path=aliases.get(identity.device),
            ambiguous=(key := binding_key(identity)) is None or counts[key] > 1,
        )
        for identity in found
    ]


def resolve_serial_device(
    serial_number: str | None,
    *,
    identities: list[PortIdentity] | None = None,
    by_id_dir: Path = Path("/dev/serial/by-id"),
    confirmed_device_path: str | None = None,
    vid: int | None = None,
    pid: int | None = None,
    by_id: Mapping[str, str] | None = None,
) -> str:
    """The path to OPEN for one physical device, bound by USB serial (or, for a
    serial-less device, its `port-<location>` position — see `binding_key`).

    Prefers the `/dev/serial/by-id` alias (stable across re-enumeration, and it
    embeds the serial — reopening it re-verifies identity by construction).
    Refuses rather than guesses: unknown binding, duplicated binding, or a
    binding-less device without an explicit confirmed pick all raise. A port
    binding names the PORT, so when the caller knows the bound device's vid/pid
    whatever sits there now must still carry them — else reconnect it to verify.
    """
    devices = list_devices(identities=identities, by_id_dir=by_id_dir, by_id=by_id)
    if serial_number is None:
        if confirmed_device_path is None:
            raise DeviceNotFoundError("no serial number and no user-confirmed device path")
        live = {d.identity.device for d in devices} | {
            d.by_id_path for d in devices if d.by_id_path
        }
        if confirmed_device_path not in live:
            raise DeviceNotFoundError(
                f"confirmed path {confirmed_device_path!r} is not an enumerated device"
            )
        return confirmed_device_path
    matches = [d for d in devices if binding_key(d.identity) == serial_number]
    if not matches:
        raise DeviceNotFoundError(f"no device with binding {serial_number!r}")
    if vid is not None and pid is not None and serial_number.startswith(PORT_BINDING_PREFIX):
        matches = [d for d in matches if (d.identity.vid, d.identity.pid) == (vid, pid)]
        if not matches:
            raise DeviceNotFoundError(
                f"{serial_number!r} now fronts a different device — reconnect it to verify"
            )
    if len(matches) > 1:
        if confirmed_device_path is not None and any(
            confirmed_device_path in (d.identity.device, d.by_id_path) for d in matches
        ):
            return confirmed_device_path
        raise AmbiguousDeviceError(matches)
    chosen = matches[0]
    return chosen.by_id_path or chosen.identity.device


# ── factories (lazy imports: listing never pays for these) ──────────────────────


#: MJCF constructs that reach the filesystem. User-supplied XML must never read
#: the host: `<include file=…>` / asset `file=` are an arbitrary-read + existence
#: oracle, and the *dir attributes re-root relative reads. Token scan, fail
#: closed — ponytail: a denylist over the raw text beats trusting an XML walk to
#: enumerate every file-bearing element across mujoco versions.
_MJCF_FILE_PATTERN = re.compile(
    r"(<include|file\s*=|meshdir|texturedir|assetdir|modelfiledir)", re.IGNORECASE
)


def _reject_file_referencing_mjcf(xml: str) -> None:
    match = _MJCF_FILE_PATTERN.search(xml)
    if match is not None:
        raise ValueError(
            f"mjcf_xml may not reference files on disk (found {match.group(1).lower()!r})"
        )


async def open_mujoco(
    *,
    project_id: UUID,
    duration_seconds: float,
    scene_name: str = DEMO_SCENE_NAME,
    xml: str | None = None,
    sample_hz: float = 50.0,
) -> PacketStreamLiveConnection:
    """A realtime MuJoCo connection. `realtime` is forced on and the duration is
    required: a non-realtime run busy-loops the hosting event loop forever."""
    from livebench.sim.connections import MuJoCoSimConnection

    if xml is not None:
        _reject_file_referencing_mjcf(xml)

    def build() -> MuJoCoSimConnection:  # model compile is sync — off-loop
        try:
            return MuJoCoSimConnection(
                xml if xml is not None else DEMO_SCENE_XML,
                scene_name=scene_name,
                start_time=datetime.now(UTC),
                sample_hz=sample_hz,
                duration_seconds=duration_seconds,
                realtime=True,
                project_id=project_id,
            )
        except ValueError as exc:
            # The compiler's own text can leak host details for probing inputs —
            # log it, return a fixed message (routes echo ValueError bodies).
            logger.warning("MuJoCo compile failed: %s", str(exc)[:500])
            raise ValueError("invalid MuJoCo model XML (compile failed)") from None

    return await asyncio.to_thread(build)


async def open_gazebo(
    topics: list[str],
    *,
    project_id: UUID,
    family: str | None = None,
    world: str | None = None,
    model: str | None = None,
) -> PacketStreamLiveConnection:
    """A Gazebo topic connection for the installed (or named) family; `world` + `model` add the
    model's joint_state stream. Raises `GazeboNotAvailableError` when no binary is under
    `SOLUS_GAZEBO_PATH`. The family probe runs subprocesses — off-loop."""
    from livebench.sim.connections import GazeboSimConnection

    if family is not None and family not in ("classic", "ignition", "gz"):
        raise ValueError("unknown Gazebo family")
    fam = cast("Literal['classic', 'ignition', 'gz'] | None", family)
    return await asyncio.to_thread(
        lambda: GazeboSimConnection(
            topics, project_id=project_id, family=fam, world=world, model=model
        )
    )


async def open_mcap(
    path: Path, *, project_id: UUID, topics: list[str] | None = None
) -> PacketStreamLiveConnection:
    """An MCAP replay connection (the Isaac read-path, and any recorded run)."""
    from livebench.sim.connections import McapReplaySimConnection

    return McapReplaySimConnection(path, topics=topics, project_id=project_id)


async def open_serial(
    serial_number: str | None,
    *,
    project_id: UUID,
    user_id: UUID | None = None,
    baud: int = _DEFAULT_BAUD,
    confirmed_device_path: str | None = None,
    driver_id: str | None = None,
    driver_params: Mapping[str, Any] | None = None,
) -> PacketStreamLiveConnection:
    """A serial robot connection bound by USB serial (see `resolve_serial_device`), claimed as
    `user_id`'s session in `project_id` (SOLUSDEV-326). The blocking pyserial open runs off-loop.
    With a `driver_id` the link opens through the protocol-driver registry (SOLUSDEV-248) instead
    of the passive LB-06 line reader."""
    from livebench.telemetry.robot import SerialRobotConnection

    if driver_id is not None:
        if serial_number is None:
            raise ValueError("a driver session binds by USB serial number")
        document = HardwareConfig(
            robot_entity_id=UUID(int=0),
            identity=TransportBinding(kind=TransportKind.USB_SERIAL, binding=serial_number),
            protocol=ProtocolBinding(
                driver_id=driver_id, params={"baud": baud, **dict(driver_params or {})}
            ),
            provenance={
                "identity": ProvenanceRecord(by=FieldProvenance.DETECTED),
                "protocol": ProvenanceRecord(by=FieldProvenance.USER),
            },
        )
        return await open_robot(
            document.model_dump(mode="json"), project_id=project_id, user_id=user_id
        )

    # The serial owner's key (SOLUSDEV-326): the device ref every other open of this device uses.
    usb = TRANSPORT_PREFIX[TransportKind.USB_SERIAL]

    def _open() -> PacketStreamLiveConnection:
        # Enumeration + the pyserial open both block — resolve AND open off-loop.
        device = resolve_serial_device(serial_number, confirmed_device_path=confirmed_device_path)
        # A pick by path is keyed by the binding of the device enumerated there, so a pause or
        # an upload reservation under `usb:port-…` sees it; a by-id link is followed to its node.
        key = serial_number or next(
            (
                binding_key(identity)
                for identity in enumerate_usb_serial()
                if identity.device in (device, os.path.realpath(device))
            ),
            None,
        )
        return SerialRobotConnection.open(
            device,
            baud,
            project_id=project_id,
            user_id=user_id,
            device_ref=f"{usb}:{key}" if key else None,
        )

    return await asyncio.to_thread(_open)


def _read_unmoved(path: Path, max_bytes: int | None) -> "Recording | None":
    """The capture at `path`, read off-loop and at most `max_bytes` long; None when `path` is no
    longer its own `resolve()`. The API hands it over resolved, so a symlink there now is a swap,
    and so is a symlink loop, whose error would name the server's path: only its type is logged."""
    from livebench.hardware.replay import load_recording

    try:
        moved = path.resolve() != path
    except (OSError, RuntimeError) as exc:
        logger.warning("replay recording could not be re-checked: %s", type(exc).__name__)
        moved = True
    return None if moved else load_recording(path, max_bytes=max_bytes)


async def open_replay(config: Mapping[str, Any], *, project_id: UUID) -> "RobotConnection":
    """DEV ONLY (SOLUSDEV-321 P2-T4): a recorded capture opened as a configured robot, so the
    pane and the window evaluator can be driven with no hardware. `config` carries the robot's
    HardwareConfig as `document` (its protocol the driver the capture is decoded with), the
    capture's `recording` path (the API has confined it and hands over the resolved one), the
    `max_bytes` it checked the file against (the read is bounded by it too) and `realtime`
    (pace the frames by their recorded times; the default).

    The capture opens through the SAME transport → driver → part-routing path as a live robot;
    only the transport differs. It is registered, for this one connection, on a scratch registry
    (never the process-wide one) and the link does not reconnect: a replay is not restarted.
    A capture of another device than the robot's is refused — the robot's parts would be fed by
    a stranger's frames, or by none — and what the file says, and where it is, is never echoed
    or logged: a refusal logs the exception's type only."""
    from livebench.hardware import registries as hardware_registries
    from livebench.hardware.channel import TransportRegistry
    from livebench.hardware.connection import open_robot_connection
    from livebench.hardware.replay import replay_opener

    document = HardwareConfig.model_validate(config["document"])
    path = Path(config["recording"])
    try:
        recording = await asyncio.to_thread(_read_unmoved, path, config.get("max_bytes"))
    except (OSError, LookupError, TypeError, ValueError, RecursionError) as exc:  # M75: deep nest
        logger.warning("replay recording unreadable: %s", type(exc).__name__)
        raise ValueError("the recording could not be read") from None
    if recording is None:
        raise ValueError("the recording moved after it was checked")
    identity = recording.identity
    if document.identity is None or (identity.kind, identity.binding) != (
        document.identity.kind,
        document.identity.binding,
    ):
        raise ValueError("the recording was captured from another device than this robot's")
    transports = TransportRegistry()
    transports.register(
        identity.kind, replay_opener(recording, realtime=bool(config.get("realtime", True)))
    )
    return await asyncio.to_thread(
        open_robot_connection,
        document,
        project_id=project_id,
        transports=transports,
        drivers=hardware_registries.default_registries().drivers,
        reconnect=False,
    )


def _detected_wire(device: Any) -> dict[str, Any]:
    """DetectedDevice → plain dict (crosses the optional-import boundary duck-typed)."""
    return {
        "transport": device.transport.value,
        "device_ref": device.device_ref,
        "identity": device.identity.model_dump(mode="json") if device.identity else None,
        "level": device.level,
        "board": device.board,
        "board_class": device.board_class,
        "mcu_known": device.mcu_known,
        "confidence": device.confidence,
        "evidence": [m.model_dump(mode="json") for m in device.evidence],
        "ambiguous": device.ambiguous,
        "last_seen_path": device.last_seen_path,
        "vid": device.vid,
        "pid": device.pid,
        "headline": device.headline,
        "identity_basis": device.identity_basis,
    }


def _repo_match_wire(match: Any) -> dict[str, Any]:
    return {
        "config_id": match.config_id,
        "parser_id": match.parser_id,
        "label": match.label,
        "source": match.source,
        "protocol_hint": match.protocol_hint,
        "parts": [
            {
                "name": part.name,
                "address": part.address,
                "model": part.model,
                "calibration_mode": (
                    part.calibration_mode.value if part.calibration_mode is not None else None
                ),
                "calibration": part.calibration,
                "calibration_source": part.calibration_source,
            }
            for part in match.parts
        ],
        "port_hint": match.port_hint,
        "calibration_source": match.calibration_source,
        "params": dict(match.params),
    }


def _proposal_wire(proposal: Any) -> dict[str, Any]:
    return {
        "device_ref": proposal.device_ref,
        "identity": proposal.identity.model_dump(mode="json") if proposal.identity else None,
        "level": proposal.level,
        "summary": proposal.summary,
        "driver_id": proposal.driver_id,
        "params": dict(proposal.params),
        "rows": [
            {
                "id": row.id,
                "subject": row.subject,
                "address": row.address,
                "model": row.model,
                "proposed_function": row.proposed_function,
                "confidence": row.confidence,
                "evidence": [m.model_dump(mode="json") for m in row.evidence],
                "provenance": row.provenance,
            }
            for row in proposal.rows
        ],
        "repo_matches": [_repo_match_wire(m) for m in proposal.repo_matches],
        "disambiguation": (
            {
                "question": proposal.disambiguation.question,
                "options": proposal.disambiguation.options,
                "favoured": proposal.disambiguation.favoured,
            }
            if proposal.disambiguation is not None
            else None
        ),
        "confidence": proposal.confidence,
        "evidence": [m.model_dump(mode="json") for m in proposal.evidence],
        "calibration_source": proposal.calibration_source,
        "headline": proposal.headline,
        "tone": proposal.tone,
        "stream": dataclasses.asdict(proposal.stream) if proposal.stream is not None else None,
        "identity_basis": proposal.identity_basis,
    }


def _lister(given: Callable[[], list[LocalDevice]] | None) -> Callable[[], list[LocalDevice]]:
    """`given`, else this module's `list_devices` looked up now (a parameter of the same name
    shadows it in the callers, and a test may replace it)."""
    return given or cast("Callable[[], list[LocalDevice]]", globals()["list_devices"])


def hosts() -> Any:
    """The robot-computer (SSH) facade; imported on use, as the factories import theirs."""
    from livebench import remote

    return remote


def robot_streams() -> Any:
    """Live Bench's robot-computer helpers (SOLUSDEV-330 P10): build, install, launch, buses."""
    from livebench import stream

    return stream


def detect_devices(
    *, list_devices: Callable[[], list[LocalDevice]] | None = None
) -> list[dict[str, Any]]:
    """Every USB-serial device on this machine (or on `list_devices`' machine) at its honest
    level (opens no port)."""
    from livebench.hardware.detection import enumerate_devices

    found = enumerate_devices(list_devices=_lister(list_devices))
    return [_detected_wire(d) for d in found]


def listen_restarts(device_ref: str) -> bool:
    """Whether listening to `device_ref` now would open its port and so restart its running
    board (SOLUSDEV-326 P2-T4): read from the device's node, with no port opened. A device not
    plugged in opens nothing."""
    from livebench.hardware.detection import enumerate_devices
    from livebench.hardware.serial_owner import SERIAL_OWNER

    device = next(
        (d for d in enumerate_devices(list_devices=list_devices) if d.device_ref == device_ref),
        None,
    )
    if device is None or device.last_seen_path is None:
        return False
    return SERIAL_OWNER.opening_restarts(device_ref, device.last_seen_path)


def pause_serial(
    device_ref: str, project_id: UUID | None, user_id: UUID | None, purpose: SerialPurpose
) -> Callable[[], None]:
    """Give `device_ref` to the code fork's own tool for `purpose` (an upload or a chip read) and
    return the resume (SOLUSDEV-326 P5-T9). It opens nothing: a free device is reserved, and
    `user_id`'s own session in `project_id` is paused in place and resumed with no reconnect;
    anything else holding it is a `DeviceBusyError`. The API's flash and chip-read wrappers call
    it around the fork dispatch and call the resume in a `finally`: it is idempotent and never
    raises. May block for one read timeout of the paused session: callers run it off-loop."""
    from livebench.hardware.serial_owner import SERIAL_OWNER, Claimant

    return SERIAL_OWNER.pause(device_ref, Claimant.of(purpose, project_id, user_id))


def propose_device(
    device_ref: str,
    *,
    repo_root: str | None = None,
    budget_s: float = 0.5,
    repo_sources: list[dict[str, Any]] | None = None,
    scope: str | None = None,
    member: str | None = None,
    list_devices: Callable[[], list[LocalDevice]] | None = None,
    registries: "Registries | None" = None,
) -> dict[str, Any] | None:
    """Interrogate one detected device safely and build its proposal; None when the device is
    not here, `DeviceBusyError` when something holds it — except a session of `member` (the
    caller) in `scope` (its project), which is listened to (SOLUSDEV-326). The repo evidence is
    read before any port opens (`_repo_configs`). BLOCKING (ports are opened): callers run it
    off-loop."""
    from livebench.hardware import registries as hardware_registries
    from livebench.hardware.detection import enumerate_devices, interrogate_device, propose
    from livebench.hardware.repo_config import match_configs

    found = enumerate_devices(list_devices=_lister(list_devices))
    device = next((d for d in found if d.device_ref == device_ref), None)
    if device is None or device.identity is None:
        return None
    registries = registries or hardware_registries.default_registries()
    configs = _repo_configs(repo_root, repo_sources, registries.repo_parsers, member=member)
    interrogations = interrogate_device(
        device.identity, registries=registries, budget_s=budget_s, scope=scope, member=member
    )
    matches: list[Any] = []
    if configs and interrogations:
        best = max(interrogations, key=lambda i: i.confidence)
        matches = match_configs(best.bus_map, configs)
    return _proposal_wire(propose(device, interrogations, repo_matches=matches))


def _repo_configs(
    repo_root: str | None,
    repo_sources: list[dict[str, Any]] | None,
    parsers: "RepoParserRegistry",
    *,
    member: str | None,
) -> list["RepoConfigMatch"]:
    """The repo configs a proposal is matched against, read before any port opens. A person's
    selection (no `member`) is parsed whole: a source the parsers reject is a ValueError. A
    member's inspection (SOLUSDEV-326: SOL brings every source the member authorized) parses
    each alone and leaves out one they reject, as a moved or changed source is left out — one
    unreadable file never stops a listen."""
    from livebench.hardware.repo_config import parse_repo_sources, scan_repo

    if not repo_sources:
        return scan_repo(Path(repo_root), parsers) if repo_root else []
    if member is None:
        return parse_repo_sources(repo_sources, parsers)
    configs: list[RepoConfigMatch] = []
    for source in repo_sources:
        try:
            configs += parse_repo_sources([source], parsers)
        except ValueError as exc:
            logger.info("inspection left out source %.80s: %s", source.get("source_ref"), exc)
    return sorted(configs, key=lambda config: (config.source, config.config_id))


def open_bus(
    device_ref: str, driver_id: str, params: Mapping[str, Any], **kwargs: Any
) -> "BusHandle":
    """One servo bus held for a guided step (SOLUSDEV-326 P7); see `hardware.bus_hold.open_bus`."""
    from livebench.hardware.bus_hold import open_bus as open_held

    return open_held(device_ref, driver_id, params, **kwargs)


def bus_rules(driver_id: str, **kwargs: Any) -> dict[str, dict[str, object]]:
    """A driver's static write rules, with no port opened."""
    from livebench.hardware.bus_hold import bus_rules as rules_of

    return rules_of(driver_id, **kwargs)


def plan_routine(
    request: Mapping[str, Any],
    joints: list[dict[str, Any]],
    from_sim: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Plan a motion routine (pure, no port): `{plan, summary, rows}` or `{refusal}`."""
    from livebench.hardware.motion_plan import RoutineRefusal, plan_motion_routine
    from livebench.recognition.active import propose_motion

    planned = plan_motion_routine(request, joints, from_sim)
    if isinstance(planned, RoutineRefusal):
        return {"refusal": planned.words}
    card = propose_motion(planned.plan)
    return {
        "plan": planned.to_wire(),
        "summary": card.summary,
        "rows": [row.model_dump() for row in card.preview],
    }


def live_ticks(device_ref: str, *, project_id: UUID, user_id: UUID) -> dict[int, int] | None:
    """Blocking: servo id -> ticks from the caller's own live session's latest sweep, or None when
    that sweep is older than the routine gap. Raises BusRefused when the caller has no unpaused
    session on the device. Opens no port."""
    import time

    from livebench.hardware import motion as motion_seam
    from livebench.recognition.active import GAP_S

    stamp, ticks = motion_seam.MOTION_PORTS.port_for(device_ref, project_id, user_id).present()
    return None if time.monotonic() - stamp > GAP_S else dict(ticks)


def tick_pairs(driver_id: str, config: Any) -> dict[str, tuple[int, float, float]]:
    """part entity id -> (servo id, zero tick, ticks per unit) of each calibrated joint, from the
    driver (the only place the unit-to-tick conversion lives); `{}` for a driver without one."""
    from livebench.hardware.registries import default_registries

    found = getattr(default_registries().drivers.get(driver_id), "tick_pairs", None)
    return {} if found is None else dict(found(config))


def start_routine(
    device_ref: str, plan_wire: Mapping[str, Any], *, project_id: UUID, user_id: UUID
) -> Any:
    """Start a planned routine on the caller's own live session port; returns the running handle.

    The handle has `status()`, `stop(reason)`, `join(timeout)` and `outcome` (set when it ends).
    Raises ValueError for a malformed plan or one the driver cannot convert to ticks, and
    BusRefused when the caller has no unpaused session on the device. Opens no port.
    """
    from livebench.hardware import motion as motion_seam
    from livebench.hardware.motion_plan import PlannedRoutine
    from livebench.hardware.motion_runner import RoutineRunner

    planned = PlannedRoutine.from_wire(plan_wire)
    for joint in planned.plan.joints:
        planned.to_ticks(joint.part_id, 0.0)  # ValueError when the conversion is missing
    ops = motion_seam.MOTION_PORTS.port_for(device_ref, project_id, user_id)
    runner = RoutineRunner(ops, planned)
    runner.start()
    return runner


def parse_repo_configs(repo_sources: list[dict[str, Any]], *, member: str) -> list[dict[str, Any]]:
    """Every config the repo parsers read from the sources, with no port opened."""
    from livebench.hardware.bus_hold import parse_repo_configs as parse

    return parse(repo_sources, member=member)


def _calibration_codec(parser_id: str) -> Any:
    from livebench.hardware import registries as hardware_registries

    parsers = hardware_registries.default_registries().repo_parsers
    try:
        return getattr(parsers.get(parser_id), "calibration_file", None)
    except KeyError:
        return None


def list_cameras(sys_root: Path = Path("/sys")) -> list[CameraDevice]:
    """USB cameras on this computer, from sysfs only (no camera node is opened)."""
    return enumerate_cameras(sys_root)


def compose_calibration_file(
    parser_id: str,
    params: Mapping[str, Any],
    motors: list[Mapping[str, Any]],
    values: Mapping[int, Mapping[str, Any]],
    robot_name: str,
) -> dict[str, str] | None:
    """The calibration file a repo parser's tool reads, as {path, content, sha256}; None when the
    parser has no codec. `motors`: {name, id} in declaration order; `values`: keyed by servo id."""
    codec = _calibration_codec(parser_id)
    if codec is None:
        return None
    path: str = codec.path_for(params, robot_name)  # the plugin reads its own params
    content: str = codec.compose(values, [(str(m["name"]), int(m["id"])) for m in motors])
    return {
        "path": path,
        "content": content,
        "sha256": hashlib.sha256(content.encode()).hexdigest(),
    }


def parse_calibration_file(parser_id: str, text: str) -> dict[str, Any] | None:
    """A calibration file's motors, {motors: {name: entry}}; None when the parser has no codec."""
    codec = _calibration_codec(parser_id)
    return None if codec is None else {"motors": codec.parse(text)}


async def open_robot(
    config: Mapping[str, Any], *, project_id: UUID, user_id: UUID | None = None
) -> "RobotConnection":
    """A configured robot's connection (SOLUSDEV-248): transport identity, driver id and
    parameters all come from the HardwareConfig document; the plugin registries do the rest.
    The device is claimed as `user_id`'s session in `project_id` (SOLUSDEV-326). An invalid
    document is a ValueError; an absent device surfaces as the identity error the routes already
    map (404/409), anything else as unavailable."""
    from livebench.hardware import registries as hardware_registries
    from livebench.hardware.channel import TransportUnavailableError
    from livebench.hardware.connection import open_robot_connection

    document = HardwareConfig.model_validate(config)
    registries = hardware_registries.default_registries()
    try:
        return await asyncio.to_thread(
            open_robot_connection,
            document,
            project_id=project_id,
            user_id=user_id,
            transports=registries.transports,
            drivers=registries.drivers,
        )
    except TransportUnavailableError as exc:
        cause = exc.__cause__
        if isinstance(cause, DeviceNotFoundError | AmbiguousDeviceError):
            raise cause from None
        raise


def presence_provider() -> Any:
    """Discover an installed presence implementation through the plugin boundary."""
    from livebench.plugins import presence_provider as discover

    return discover()


def session_observers() -> Any:
    """Fresh bounded statistics for one local session; no hardware side effects."""
    from livebench.anomaly.session import SessionObservers

    return SessionObservers()
