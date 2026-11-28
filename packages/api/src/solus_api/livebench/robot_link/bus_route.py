"""SOLUSDEV-330 P12-07 — the routed lookup and the who-rule: a servo bus behind a robot computer.

`hardware_bus_gate.bus_target` asks here for an adapter not plugged in here (and R17 for one that
is), in the order of the hardware API doc's "Behind a robot computer": 0 the switch, 1
`routed_identity`, 2 the gate's `owner()`, 3 `routed_rule`, 4 `computer_route` (the stamp).
Database and pin files only: only `relay_measured` reaches a relay, with no database session
open. No sentence names the computer's login or address (D2 (a)); only `route_rows` do.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from types import ModuleType
from typing import Any, Final, Protocol

from sqlalchemy import Select, false, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.cards import single_line
from solus_api.agent.tools.hardware_bus_names import SAVE_CALIBRATION
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.core.config import Settings
from solus_api.graph.read_scope import resolve_scope
from solus_api.hardware import ssh_host_devices
from solus_api.hardware.bindings import _current_bindings  # noqa: PLC2701
from solus_api.hardware.config import BrainIdentity, HardwareConfig, TransportKind
from solus_api.hardware.device_memory import this_machine
from solus_api.hardware.ssh_host_devices import _TARGET_KEYS  # noqa: PLC2701
from solus_api.hardware.ssh_hosts import PREFIX
from solus_api.hardware.store import ROBOT_KIND, configuration_entries, read_entity_config
from solus_api.hardware.topology import MARKER, MEMBERSHIP, endpoint_id
from solus_api.models import GraphEdge, GraphEntity, Project, SolusEntry

logger = logging.getLogger(__name__)
_BR_R4: Final = (
    "The robot computer answers too slowly for a write right now (slowest {b} ms of 8 tries; at "
    "most {cap} ms). Nothing was written."
)
_BR_R12: Final = (
    "Writes through a robot computer are turned off on this computer. Nothing was written."
)
_BR_R15: Final = (
    "Add this adapter to your robot first: Solus writes through a robot computer only to an "
    "adapter on a robot you added. Nothing was written."
)
_BR_R16: Final = "Only the person who added it can change its motors."
_BR_R17: Final = (
    "This adapter is plugged into this computer, and your robot's config also names it behind a "
    "robot computer: unplug one, or if you moved it here, change the robot's config first. "
    "Nothing was written."
)
_BR_BE_THERE: Final = "Approve only beside the arm, with its power switch in reach."
_BR_DROP_WRITE: Final = (
    "If it lands, it reaches {label} within 0.5 s of being sent; otherwise it is dropped there."
)
_BR_DROP_ROUTINE: Final = (
    "The arm holds its last goal with torque on. If {label} stops answering, Solus cannot turn "
    "torque off: cut the servo power."
)
_BR_R22: Final = (
    "{joint}'s calibration was saved through a robot computer: save it again with its adapter on "
    "this computer first. Nothing moved."
)
#: The history row a calibration save's run writes for the parts it wrote (`note_saved`, R22).
SAVED: Final = "calibration.saved"
#: R10, as a routine's end `detail` (its thread then reads "The routine ended: <this>.").
BR_SLOW_LINK: Final = "the link to the robot computer fell behind the 10 Hz moves"


class RouteRefusal(Exception):  # noqa: N818 - name fixed by the P12 spec
    """Why a routed adapter may not be used, in fixed Solus words, with the tool's error code."""

    def __init__(self, words: str, code: ToolErrorCode = ToolErrorCode.UNAVAILABLE) -> None:
        super().__init__(words)
        self.code = code


@dataclass(frozen=True)
class RoutedDevice:
    """The visible subject that binds an adapter behind a computer, that computer's brain, and
    the adapter as the gate's `_adapter_identity` reads a detected device (from Solus's record)."""

    subject_id: uuid.UUID
    brain_id: uuid.UUID
    detected: dict[str, Any]


class _BrCaller(Protocol):
    session: AsyncSession
    project_id: uuid.UUID
    user_id: uuid.UUID


def remote_writes_on() -> bool:
    """The second switch (Q3), read per call."""
    return bool(Settings().hardware_remote_bus_writes)  # type: ignore[call-arg]


def _routed() -> ModuleType:
    """The livebench facade module (`livebench.stream.routed_bus`), imported on use."""
    from livebench.stream import routed_bus

    return routed_bus


async def _br_subjects(
    session: AsyncSession, query: Select[tuple[GraphEdge, GraphEntity]]
) -> list[GraphEntity]:
    rows = await session.execute(query)
    found = {subject.id: subject for _, subject in rows.tuples()}
    return [found[key] for key in sorted(found)]


async def _br_bound(
    session: AsyncSession, project_id: uuid.UUID, device_ref: str
) -> list[GraphEntity]:
    """Every live subject of this project binding `device_ref`, visible or not (unscoped)."""
    return await _br_subjects(session, _current_bindings(project_id, [device_ref]))


async def _br_mine(
    session: AsyncSession, project_id: uuid.UUID, user_id: uuid.UUID, device_ref: str
) -> list[GraphEntity]:
    """The caller's own robots binding `device_ref`: nothing of anyone else is read."""
    mine = select(GraphEntity.id).where(
        GraphEntity.project_id == project_id,
        GraphEntity.kind == ROBOT_KIND,
        GraphEntity.attrs["onboarded_by"].astext == str(user_id),
    )
    query = _current_bindings(project_id, [device_ref])
    return await _br_subjects(session, query.where(SolusEntry.configured_entity_id.in_(mine)))


async def _br_via(
    session: AsyncSession, project_id: uuid.UUID, subject_id: uuid.UUID, device_ref: str
) -> BrainIdentity | None:
    """The subject's identity item for `device_ref` when it is reached through a robot computer."""
    _, config = await read_entity_config(session, project_id, subject_id)
    via = f"{PREFIX}:"
    for item in config.identity if config is not None else ():
        if item.device_ref == device_ref and item.binding and (item.via or "").startswith(via):
            return item
    return None


async def _br_connected(
    session: AsyncSession, project_id: uuid.UUID, user_id: uuid.UUID, via: str
) -> bool:
    """Whether the live computer `via` names was connected by the caller (`ssh.by`)."""
    brain = await session.get(GraphEntity, endpoint_id(project_id, via))
    if brain is None or brain.project_id != project_id or brain.deleted_at is not None:
        return False
    ssh = brain.attrs.get("ssh")
    return isinstance(ssh, dict) and ssh.get("by") == str(user_id)


async def _br_mine_routed(
    session: AsyncSession, project_id: uuid.UUID, user_id: uuid.UUID, device_ref: str
) -> bool:
    """A robot of the caller's names `device_ref` behind a computer the caller connected."""
    for subject in await _br_mine(session, project_id, user_id, device_ref):
        item = await _br_via(session, project_id, subject.id, device_ref)
        if item is not None and await _br_connected(session, project_id, user_id, str(item.via)):
            return True
    return False


async def _br_holders(
    session: AsyncSession, project_id: uuid.UUID, brain_id: uuid.UUID
) -> list[GraphEntity]:
    """Every live robot holding the computer `brain_id`, visible or not (existence only)."""
    robots = await session.scalars(
        select(GraphEntity)
        .join(GraphEdge, GraphEdge.src_id == GraphEntity.id)
        .where(
            GraphEdge.project_id == project_id,
            GraphEdge.dst_id == brain_id,
            GraphEdge.relation_type == MEMBERSHIP,
            GraphEdge.attrs["managed_by"].astext == MARKER,
            GraphEdge.origin == "manual",
            GraphEdge.source_id.is_(None),
            GraphEdge.deleted_at.is_(None),
            GraphEntity.project_id == project_id,
            GraphEntity.deleted_at.is_(None),
        )
    )
    return list(robots)


def _br_detected(item: BrainIdentity) -> dict[str, Any]:
    binding = item.binding
    assert binding is not None  # _br_via keeps only a bound item
    return {
        "device_ref": binding.device_ref,
        "identity": {"vid": binding.vid, "pid": binding.pid, "binding": binding.binding},
        "last_seen_path": None,
    }


async def routed_identity(
    session: AsyncSession, project_id: uuid.UUID, user_id: uuid.UUID, device_ref: str
) -> RoutedDevice | None:
    """Step 1: the visible subject binding `device_ref` behind a robot computer, else None (the
    gate's R1, the same for a ref nobody binds and one only a hidden subject binds)."""
    scope = await resolve_scope(session, project_id, user_id)
    for subject in await _br_bound(session, project_id, device_ref):
        if scope.hides(subject.attrs):
            continue  # hidden counts as absent: never named, never read further
        item = await _br_via(session, project_id, subject.id, device_ref)
        if item is not None:
            brain = endpoint_id(project_id, str(item.via))
            return RoutedDevice(subject.id, brain, _br_detected(item))
    return None


async def routed_device(caller: _BrCaller, device_ref: str, *, here: bool) -> RoutedDevice | None:
    """Steps 0 and 1 for an adapter not plugged in here; R17 for one that is. None: not routed
    (the gate goes on as today for one here, and says R1 for one that is not)."""
    session, project_id, user_id = caller.session, caller.project_id, caller.user_id
    if here or not remote_writes_on():
        if await _br_mine_routed(session, project_id, user_id, device_ref):
            raise RouteRefusal(_BR_R17 if here else _BR_R12)
        return None
    return await routed_identity(session, project_id, user_id, device_ref)


async def routed_rule(caller: _BrCaller, routed: RoutedDevice) -> None:
    """Step 3: a robot the caller onboarded (R15 otherwise), and every subject binding the
    adapter is the caller's (R16, nothing named)."""
    subject = await caller.session.get(GraphEntity, routed.subject_id)
    by = subject.attrs.get("onboarded_by") if subject is not None else None
    if subject is None or subject.kind != ROBOT_KIND or by is None:
        raise RouteRefusal(_BR_R15, ToolErrorCode.UNAUTHORIZED)
    bound = await _br_bound(caller.session, caller.project_id, routed.detected["device_ref"])
    if any(s.attrs.get("onboarded_by") != str(caller.user_id) for s in [subject, *bound]):
        raise RouteRefusal(_BR_R16, ToolErrorCode.UNAUTHORIZED)


async def computer_route(
    session: AsyncSession,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    local: Any,
    routed: RoutedDevice,
) -> dict[str, Any]:
    """Step 4 and the stamp: the computer's id, key, address, user and port, its card label, this
    API's machine node and the adapter. Pin files and the database only (no relay I/O)."""
    from solus_api.hardware.host_topology import LocalHostProvider  # imports the route stack

    try:
        remote = await ssh_host_devices.gated_host(
            session, project_id, user_id, local, routed.brain_id
        )
    except ToolException as exc:
        raise RouteRefusal(str(exc), exc.code) from None
    holders = await _br_holders(session, project_id, routed.brain_id)
    if any(robot.attrs.get("onboarded_by") != str(user_id) for robot in holders):
        raise RouteRefusal(_BR_R16, ToolErrorCode.UNAUTHORIZED)
    machine = await this_machine(session, project_id, await LocalHostProvider(local).identity())
    if machine is None:
        raise RouteRefusal("Machine not found", ToolErrorCode.NOT_FOUND)
    target = remote.host.target
    return {
        "brain_id": str(remote.brain_id),
        "fingerprint": remote.fingerprint,
        "host": target.host,
        "user": target.user,
        "port": target.port,
        "label": remote.label,
        "machine": str(machine.id),
        "adapter": routed.detected["device_ref"],
    }


def local_for(local: Any, route: Mapping[str, Any] | None) -> Any:
    """`local` for an adapter here; else the routed facade over the computer's cached host (the
    same four keys `ssh_host_devices` hands `hosts.host`, so the live host is not retired)."""
    if route is None:
        return local
    host = local.hosts().host({key: route[key] for key in _TARGET_KEYS}, route["fingerprint"])
    return _routed().RoutedLocal(local, host)


async def open_bus_owned(local: Any, route: Mapping[str, Any] | None, *a: Any, **kw: Any) -> Any:
    """`open_bus` off the loop; a cancel mid-open closes the handle it still returns, off it."""
    opening = asyncio.ensure_future(asyncio.to_thread(local_for(local, route).open_bus, *a, **kw))
    try:
        return await asyncio.shield(opening)
    except asyncio.CancelledError:
        opening.add_done_callback(_br_close_orphan)
        raise


def _br_close_orphan(opening: asyncio.Future[Any]) -> None:
    if not opening.cancelled() and opening.exception() is None:  # an open that raised: nothing
        asyncio.get_running_loop().run_in_executor(None, _br_close, opening.result())


def _br_close(handle: Any) -> None:
    try:
        handle.close()
    except Exception as exc:  # noqa: BLE001 - logged: an orphan's close never raises into the loop
        logger.warning("an orphaned bus handle did not close: error=%s", type(exc).__name__)


async def relay_measured(local: Any, target: Any) -> dict[str, int] | None:
    """The slowest of 8 pings to the relay, or None for an adapter here. Call it with no
    database session open. Over the bound: R4; a host failure: its fixed sentence (R3)."""
    if target.route is None:
        return None
    return await _br_bounded(lambda: local_for(local, target.route).relay_delay(target.device_ref))


async def step_measured(handle: Any) -> None:
    """A guided step's write approval (ADR-043): `relay_measured` over the open handle's host."""
    if getattr(handle, "routed", False) is True:
        try:
            await _br_bounded(handle.relay_delay)
        except RouteRefusal:  # a fresh 8 once: this handle's own status reads share the link
            await _br_bounded(handle.relay_delay)


async def _br_bounded(measure: Callable[[], Mapping[str, Any]]) -> dict[str, int]:
    from livebench.hardware.bus_ops import BusRefused

    try:
        with ssh_host_devices.host_errors():
            delay = await asyncio.to_thread(measure)
    except BusRefused as exc:
        raise RouteRefusal(f"{exc.words} Nothing was written.") from None
    except ToolException as exc:
        raise RouteRefusal(str(exc), exc.code) from None
    slowest, cap = int(delay["slowest_ms"]), int(_routed().RELAY_DELAY_MAX_MS)
    if slowest > cap:
        raise RouteRefusal(_BR_R4.format(b=slowest, cap=cap))
    return {"slowest_ms": slowest}


def _br_delay(delay: Mapping[str, Any]) -> str:
    if "typical_ms" in delay:
        return (
            f"typical {delay['typical_ms']} ms, slowest {delay['slowest_ms']} ms a bus exchange "
            f"({delay['measured']} measured)"
        )
    cap = int(_routed().RELAY_DELAY_MAX_MS)
    return f"slowest {delay['slowest_ms']} ms of 8 tries (at most {cap} ms)"


def route_rows(shown: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The card rows of a routed `shown` (the route at `shown["route"]` or
    `shown["target"]["route"]`, the delay at `shown["delay"]`); none for a local one."""
    target = shown.get("target")
    route = shown.get("route") or (target.get("route") if isinstance(target, Mapping) else None)
    if not isinstance(route, Mapping):
        return []
    label, delay = single_line(route["label"], 120), shown.get("delay")
    routine = isinstance(delay, Mapping) and "typical_ms" in delay
    rows = [
        ("Computer", label),
        ("Path", f"This computer → SSH → {label} → {single_line(route['adapter'], 160)}"),
    ]
    if isinstance(delay, Mapping):
        rows.append(("Delay", _br_delay(delay)))
    drop = _BR_DROP_ROUTINE if routine else _BR_DROP_WRITE
    rows += [("Be there", _BR_BE_THERE), ("If the link drops", drop.format(label=label))]
    return [{"label": name, "before": None, "after": value} for name, value in rows]


def bus_brains(brains: Sequence[HardwareConfig]) -> list[HardwareConfig]:
    """The bound brains a servo bus can be on: a robot computer (reached over SSH) is none, so
    the adapter behind it is chosen first; all of them when nothing else is bound."""
    bound = [b for b in brains if b.identity is not None]
    buses = [b for b in bound if b.identity and b.identity.kind is not TransportKind.SSH]
    return buses or bound


def routed_refs(brains: Sequence[HardwareConfig]) -> list[str]:
    """The refs of a robot's bus brains when it has a robot computer (an adapter behind it is
    held by the computer's session, never its first device); none for a robot without one."""
    buses = bus_brains(brains)
    computer = len(buses) < sum(b.identity is not None for b in brains)
    return [b.identity.device_ref for b in buses if b.identity] if computer else []


async def routine_fit(
    local: Any, target: Any, plan: Mapping[str, Any], live: Mapping[int, int]
) -> dict[str, Any] | None:
    """A routine's fit on the measured link (R19, R5 in the facade's words), or None for an
    adapter here: the delay the card shows (the reads' typical and slowest ms, how many). The
    motors swept are the joints or every motor read live, whichever is more (as the start)."""
    from livebench.hardware.bus_ops import BusRefused

    if target.route is None:
        return None
    joints, facade = len(plan["joints"]), local_for(local, target.route)
    try:
        fit = await asyncio.to_thread(facade.fit, target.device_ref, joints, max(joints, len(live)))
    except BusRefused as exc:
        raise RouteRefusal(str(exc.words)) from None
    return {key: fit[key] for key in ("typical_ms", "slowest_ms", "measured")}


async def calibrated_through(
    session: AsyncSession,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    brain: HardwareConfig,
    joints: Sequence[Mapping[str, Any]],
) -> None:
    """R22 for a routine on an adapter here (K10, review 3): the caller's save that WROTE the
    part's current version of its current config entry decides by its run's note (`note_saved`;
    versions restart at 1 when an entry is deleted and made again, review 4); an approved card
    proves no write, and two such notes refuse if either was routed. With no such note (an edit
    moved the version, or the note predates entry ids), any routed approved save of the caller's
    for that source and part refuses. Bound parameters, no cap."""
    from solus_api.models import ConfirmationStatus
    from solus_api.models import ToolConfirmation as Row

    wanted: dict[tuple[str, str], str] = {}
    for joint in joints:
        config = brain.parts.get(str(joint["part_id"]))
        if config is not None and config.calibration and config.calibration.source:
            wanted[(config.calibration.source, str(joint["part_id"]))] = str(joint["label"])
    if not wanted:
        return
    written = await _br_written(session, project_id, user_id, [p for _, p in wanted])
    mine = (Row.project_id == project_id, Row.user_id == user_id, Row.tool == SAVE_CALIBRATION)
    named = Row.args[("shown", "source")].as_string().in_(sorted({s for s, _ in wanted}))
    rows = await session.scalars(
        select(Row.args).where(*mine, Row.status == ConfirmationStatus.APPROVED, named)
    )
    routed = {  # (source, part) of every approved routed save of the caller's: the fallback
        (str(s.get("source")), str(joint.get("part_id")))
        for s in (args.get("shown") or {} for args in rows)
        if s.get("route") is not None
        for joint in s.get("joints") or ()
    }
    for (source, part), label in wanted.items():
        if written.get(part, (source, part) in routed):
            raise RouteRefusal(_BR_R22.format(joint=label))


async def _br_written(
    session: AsyncSession, project_id: uuid.UUID, user_id: uuid.UUID, parts: Sequence[str]
) -> dict[str, bool]:
    """Per part: whether the caller's note for its CURRENT config entry at its current version
    was routed (review 4). A note naming no entry, or another entry, decides nothing; when two
    match, a routed one wins. Team-, project- and actor-scoped, in a fixed order."""
    from solus_api.models import Activity as Note

    entries = await configuration_entries(session, project_id, [uuid.UUID(p) for p in parts])
    now = {str(e.configured_entity_id): (str(e.id), e.config_version) for e in entries}
    team = select(Project.team_id).where(Project.id == project_id).scalar_subquery()
    by_me = (Note.team_id == team, Note.project_id == project_id, Note.actor_id == user_id)
    named = [
        Note.payload.contains({"versions": {p: v}, "entries": {p: e}}) for p, (e, v) in now.items()
    ]
    notes = await session.scalars(
        select(Note.payload)
        .where(*by_me, Note.type == SAVED, or_(false(), *named))
        .order_by(Note.created_at, Note.id)
    )
    written: dict[str, bool] = {}
    for note in notes:
        versions, ids = note.get("versions") or {}, note.get("entries") or {}
        for part, (entry, version) in now.items():
            if versions.get(part) == version and ids.get(part) == entry:
                written[part] = written.get(part, False) or bool(note.get("routed"))
    return written


async def note_saved(
    session: AsyncSession, tool: Any, versions: dict[str, int], routed: bool
) -> None:
    """A calibration save's run WROTE these parts at these versions (its own transaction): the
    history row R22 reads, naming each part's config entry at that version (review 4). A save
    that wrote nothing notes nothing."""
    from solus_api.services.activity import record_project_activity

    if versions:
        ids = [uuid.UUID(p) for p in versions]
        entries = await configuration_entries(session, tool.project_id, ids)  # the save's own read
        named = {
            str(e.configured_entity_id): str(e.id)
            for e in entries
            if versions.get(str(e.configured_entity_id)) == e.config_version
        }
        payload = {"routed": routed, "versions": versions, "entries": named}
        await record_project_activity(
            session, tool.project_id, SAVED, actor_id=tool.user_id, payload=payload, entity_ids=ids
        )
