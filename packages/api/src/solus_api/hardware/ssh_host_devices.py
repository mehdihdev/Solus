"""SOLUSDEV-326 P6-T11 — the devices behind a robot computer, as SOL's hardware tools reach them.

A bus scan works on the robot computer exactly as on the laptop: `hardware.list_devices`,
`hardware.inspect_device` and `hardware.add_parts` take a `host_id` (a brain id) and hand the
facade's `RemoteHost` to the services where they hand `local` today (the services call only
`detect_devices`, `listen_restarts` and `propose_device` on it). This module is the host-aware
glue, so `detect.py` gains nothing.

The gate is the host reads' (`agent/tools/hardware_hosts.py`): the owner gate, visibility and
`ssh.by` (`ssh_hosts.target`) -> the pin on file against the brain record's -> the robot -> the
owner gate again before anything is recorded. A brain id, a fingerprint, a user or a port never
comes from the model; a refusal is one fixed Solus sentence, never ssh's words. Machine memory
(gone rows, dismissals) stays the laptop's: nothing here reads or writes it.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, NamedTuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.agent.cards import single_line
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.core.errors import APIError
from solus_api.hardware.config import EntityHardwareConfig, FieldProvenance, ProvenanceRecord
from solus_api.hardware.ssh_hosts import PREFIX, _brain, _fp_binding, _stored_facts, target
from solus_api.hardware.store import put_entity_config, read_entity_config, robot_root
from solus_api.hardware.topology import MEMBERSHIP
from solus_api.models import GraphEdge

if TYPE_CHECKING:
    from solus_api.hardware.detect import ProposalOut
    from solus_api.hardware.inspections import Inspection

_TARGET_KEYS = ("brain_id", "host", "user", "port")
_NOT_OWNER = (
    "That robot does not own this robot computer; name the robot it was connected to "
    "(its robot_id) to add its devices."
)
NEEDS_OWNER = (
    "A device on a robot computer is added to the robot that owns that computer, by its "
    "robot_id: a new robot or a board on its own would not be reached through that computer."
)
NO_CONNECTION = (
    "A device on a robot computer is added with hardware.add_parts to the robot that owns that "
    "computer; it is not kept as a plain connection."
)


class RemoteTarget(NamedTuple):
    """A robot computer that passed the gate: its brain, the key its record names, the facade's
    host and `user@host` as a card says it."""

    brain_id: uuid.UUID
    fingerprint: str
    host: Any
    label: str


def _as_tool_refusal(exc: APIError) -> ToolException:
    from solus_api.agent.tools.hardware_onboarding import _tool_refusal  # noqa: PLC2701

    return _tool_refusal(exc)


def _sentence(outcome: str) -> ToolException:
    from solus_api.agent.tools.hardware_hosts import _host_outcome_error  # noqa: PLC2701

    return _host_outcome_error(outcome)


@contextmanager
def host_errors() -> Iterator[None]:
    """A robot computer's failure as the one fixed Solus sentence of its outcome."""
    from livebench.remote.host import RemoteHostError  # imported on use, as the API does

    try:
        yield
    except RemoteHostError as exc:
        raise _sentence(exc.outcome) from None


async def _gated(
    session: AsyncSession, project_id: uuid.UUID, user_id: uuid.UUID, local: Any, host_id: object
) -> tuple[uuid.UUID, dict[str, Any], str, str]:
    """`(brain id, runner target, pinned fingerprint, user@host)` of the caller's own brain."""
    try:
        brain_id = uuid.UUID(str(host_id))
    except ValueError:
        raise ToolException(
            "host_id is not a robot computer id", code=ToolErrorCode.INVALID_ARGS
        ) from None
    try:
        spec, fingerprint = await target(session, project_id, user_id, local, brain_id)
        ssh, _ = _stored_facts(project_id, await _brain(session, project_id, user_id, brain_id))
    except APIError as exc:
        raise _as_tool_refusal(exc) from None
    label = single_line(f"{ssh.user}@{ssh.host}", 120)
    return brain_id, {key: spec[key] for key in _TARGET_KEYS}, fingerprint, label


async def on_label(
    session: AsyncSession, project_id: uuid.UUID, user_id: uuid.UUID, local: Any, host_id: object
) -> str:
    """`user@host` of a robot computer the caller may use, from Solus's own record alone (a card
    reads this; it never reaches the robot)."""
    return (await _gated(session, project_id, user_id, local, host_id))[3]


async def shown_on(
    session: AsyncSession,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    local: Any,
    host_id: object,
    target_: Mapping[str, Any],
) -> str:
    """`user@host` for a card that adds a remote device to `target_`, once the caller may use the
    computer and the target is the robot that owns it (409 otherwise). Reads Solus's record only."""
    label = await on_label(session, project_id, user_id, local, host_id)
    await owned_by(
        session, project_id, uuid.UUID(str(host_id)), uuid.UUID(str(target_["robot_id"]))
    )
    return label


async def gated_host(
    session: AsyncSession, project_id: uuid.UUID, user_id: uuid.UUID, local: Any, host_id: object
) -> RemoteTarget:
    """The facade's host for `host_id`, refused unless the caller owns this machine and
    connected that computer, and the pin on file is the brain record's: nothing is reached
    before. Raises a `ToolException` in the host reads' words."""
    from solus_api.agent.tools.hardware_hosts import _NOT_PINNED  # noqa: PLC2701

    brain_id, spec, fingerprint, label = await _gated(session, project_id, user_id, local, host_id)
    hosts = local.hosts()
    with host_errors():
        held = await asyncio.to_thread(hosts.pinned, str(brain_id))
        if held is None:
            raise ToolException(_NOT_PINNED, code=ToolErrorCode.UNAUTHORIZED)
        if held.get("fingerprint") != fingerprint:
            raise _sentence("host_key_changed")
        host = await asyncio.to_thread(hosts.host, spec, fingerprint)
    return RemoteTarget(brain_id, fingerprint, host, label)


async def regate(
    session: AsyncSession,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    local: Any,
    remote: RemoteTarget,
) -> None:
    """The owner gate again in the request that records, and the key still the one just used."""
    brain_id, _, fingerprint, _ = await _gated(session, project_id, user_id, local, remote.brain_id)
    if brain_id != remote.brain_id or fingerprint != remote.fingerprint:
        raise _sentence("host_key_changed")


async def inspect_on_host(
    sessions: async_sessionmaker[AsyncSession],
    local: Any,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    args: Mapping[str, Any],
    sketches: Any,
) -> Inspection:
    """`hardware.inspect_device` on a robot computer: gate and read, then let go of the session
    for the whole wait on the robot, then a new session re-gates (`record_inspection`) and records.
    No database connection is held across relay I/O."""
    from solus_api.hardware.inspections import listen_device, record_inspection

    ref = str(args["device_ref"])
    async with sessions() as session:
        remote = await gated_host(session, project_id, user_id, local, args["host_id"])
        if "on" in args and args["on"] != remote.label:
            raise ToolException(
                "The robot computer's login changed since the card: ask again.",
                code=ToolErrorCode.UNAUTHORIZED,
            )
        extra = await sketches(session) if sketches is not None else []
    try:
        with host_errors():
            # The last step before the listen: a restart is never the fallback for a card
            # nobody saw.
            if args.get("restart_approved") is not True and await asyncio.to_thread(
                remote.host.listen_restarts, ref
            ):
                raise ToolException(
                    "Listening now restarts the board; call hardware.inspect_device again so "
                    "the person can approve it.",
                    code=ToolErrorCode.UNAUTHORIZED,
                    retryable=True,
                )
            proposal = await listen_device(
                local,
                project_id=project_id,
                user_id=user_id,
                device_ref=ref,
                extra_sources=extra,
                remote=remote,
            )
            async with sessions() as session:
                inspection = await record_inspection(
                    session, local, proposal, project_id=project_id, user_id=user_id, remote=remote
                )
                await session.commit()
    except APIError as exc:
        raise _as_tool_refusal(exc) from None
    return inspection


def local_proposal(found: Inspection) -> ProposalOut:
    """What a card that keeps a plain connection may read: this computer's own inspection."""
    if found.host is not None:
        raise ToolException(NO_CONNECTION, code=ToolErrorCode.INVALID_ARGS)
    return found.proposal


def needs_existing_robot(target_: Mapping[str, Any]) -> None:
    """A remote inspection's parts go only to an existing robot (checked as that computer's)."""
    if target_["kind"] != "existing":
        raise ToolException(NEEDS_OWNER, code=ToolErrorCode.INVALID_ARGS)


async def owned_by(
    session: AsyncSession, project_id: uuid.UUID, brain_id: uuid.UUID, robot_id: uuid.UUID
) -> None:
    """409 unless `robot_id` is a robot the computer `brain_id` belongs to."""
    owners = await session.scalars(
        select(GraphEdge.src_id).where(
            GraphEdge.project_id == project_id,
            GraphEdge.relation_type == MEMBERSHIP,
            GraphEdge.dst_id == brain_id,
            GraphEdge.deleted_at.is_(None),
            GraphEdge.origin == "manual",
            GraphEdge.source_id.is_(None),
        )
    )
    if robot_id not in set(owners):
        raise APIError(409, "conflict", _NOT_OWNER)


async def set_via(
    session: AsyncSession,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    robot_id: uuid.UUID,
    device_ref: str,
    brain_id: uuid.UUID,
) -> None:
    """The robot's identity item for `device_ref` reached through its robot computer: `via` =
    that computer's `ssh:<fp>` (a brain the robot must hold: `via` names a brain of this
    config). Refused (409) when the robot is not the computer's. The caller commits."""
    await owned_by(session, project_id, brain_id, robot_id)
    _, key = _stored_facts(project_id, await _brain(session, project_id, user_id, brain_id))
    ssh_ref = f"{PREFIX}:{_fp_binding(key.fingerprint)}"
    robot = await robot_root(session, project_id, robot_id)
    entry, config = await read_entity_config(session, project_id, robot_id)
    refs = [item.device_ref for item in config.identity] if config is not None else []
    if config is None or entry is None or device_ref not in refs or ssh_ref not in refs:
        raise APIError(409, "conflict", _NOT_OWNER)
    index = refs.index(device_ref)
    document = config.model_dump(mode="json")
    document["identity"][index]["via"] = ssh_ref
    document["provenance"][f"identity.{index}.via"] = ProvenanceRecord(
        by=FieldProvenance.DETECTED
    ).model_dump(mode="json")
    await put_entity_config(
        session,
        project_id,
        robot,
        EntityHardwareConfig.model_validate(document),
        expected_version=entry.config_version,
        created_by=user_id,
    )
