"""The host service core for robot computers reached over SSH (SOLUSDEV-326 P6-T6).

A robot computer is identified by its pinned host key: its brain's device ref is `ssh:<fp>`,
`<fp>` the unpadded base64url SHA-256 of the key blob (ssh-keygen's fingerprint with `+` `/`
written `-` `_`), and ssh is given `HostKeyAlias` = the brain's graph id, which is computable from
the scanned key before any row exists. The host name is a label; address, user and port are
connection facts. A new key is a new brain, never a re-pin.

Every host operation is OWNER-ONLY: it runs only when this API's machine node is in the project
and belongs to the caller, so a local API's ssh-agent never acts for a teammate. Nothing here
opens a connection; `target` is what a runner is handed.
"""

from __future__ import annotations

import posixpath
import uuid
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from time import monotonic
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError, model_validator
from solus_contracts.ssh_known_hosts import KEY_TYPES, fingerprint, valid_key
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.core.errors import APIError
from solus_api.graph.read_scope import (
    GraphReadScope,
    bind_scope,
    current_scope,
    owns_machine,
    visible_to,
)
from solus_api.hardware.bindings import binding_subjects
from solus_api.hardware.config import (
    FieldProvenance,
    PortableTransportBinding,
    ProvenanceRecord,
    TransportKind,
)
from solus_api.hardware.device_memory import this_machine
from solus_api.hardware.operations import HardwareEntityCreate, ReviewedHardwareOperations
from solus_api.hardware.ssh_host_facts import (
    MAX_APPROVED_FOLDERS,
    AbsolutePath,
    ApprovedFolders,
    Host,
    HostKeyFacts,
    SshFacts,
)
from solus_api.hardware.ssh_host_release import release_unheld
from solus_api.hardware.store import robot_root
from solus_api.hardware.topology import (
    MARKER,
    MEMBERSHIP,
    BrainFacts,
    endpoint_id,
    upsert_onboard_brain,
)
from solus_api.models import GraphEdge, GraphEntity, Project, User, utcnow
from solus_api.services.events import emit_event
from solus_api.services.physical_robots import RobotName
from solus_api.services.solus_graph import lock_project

PREFIX: Final = "ssh"
HOST_TTL_S: Final = 30 * 60.0
MAX_HOST_ENTRIES: Final = 256
PINNED_EVENT: Final = "hardware.host_pinned"
_NOT_FOUND: Final = "Robot computer not found"


def device_ref(key: str) -> str:
    """`ssh:<fp>` for the base64 host key blob `key` (43 characters of base64url)."""
    return f"{PREFIX}:{_fp_binding(fingerprint(key))}"


def _fp_binding(printed: str) -> str:
    return printed.removeprefix("SHA256:").replace("+", "-").replace("/", "_")


def host_alias(project_id: uuid.UUID, key: str) -> uuid.UUID:
    """The brain id of `key` in `project_id`, ssh's `HostKeyAlias`: one computer, two projects,
    two brains."""
    return endpoint_id(project_id, device_ref(key))


# --- what the host tools remember per member ---


class HostStore:
    """Found hosts, file reads and the last survey's units, each its member's in its project alone
    (the `InspectionStore` pattern): none is served past its TTL, the oldest go first past
    `max_entries`."""

    def __init__(
        self,
        *,
        max_entries: int = MAX_HOST_ENTRIES,
        ttl_s: float = HOST_TTL_S,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._max_entries, self._ttl_s, self._clock = max_entries, ttl_s, clock
        self._entries: OrderedDict[tuple[Any, ...], tuple[Any, float]] = OrderedDict()

    def _put(self, key: tuple[Any, ...], value: Any) -> None:
        self._entries.pop(key, None)
        self._entries[key] = (value, self._clock())
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)

    def _get(self, key: tuple[Any, ...]) -> Any | None:
        found = self._entries.get(key)
        if found is None or self._clock() - found[1] > self._ttl_s:
            self._entries.pop(key, None)
            return None
        return found[0]

    def put_candidate(
        self, project_id: uuid.UUID, user_id: uuid.UUID, candidate_id: str, row: Mapping[str, Any]
    ) -> None:
        self._put((project_id, user_id, "candidate", candidate_id), dict(row))

    def candidate(
        self, project_id: uuid.UUID, user_id: uuid.UUID, candidate_id: str
    ) -> dict[str, Any] | None:
        row: dict[str, Any] | None = self._get((project_id, user_id, "candidate", candidate_id))
        return row

    def put_read(
        self,
        project_id: uuid.UUID,
        user_id: uuid.UUID,
        *,
        brain: uuid.UUID,
        realpath: str,
        sha256: str,
    ) -> None:
        self._put((project_id, user_id, "read", brain, realpath), sha256)

    def read_hash(
        self, project_id: uuid.UUID, user_id: uuid.UUID, *, brain: uuid.UUID, realpath: str
    ) -> str | None:
        digest: str | None = self._get((project_id, user_id, "read", brain, realpath))
        return digest

    def put_units(
        self,
        project_id: uuid.UUID,
        user_id: uuid.UUID,
        *,
        brain: uuid.UUID,
        units: Sequence[Mapping[str, str]],
    ) -> None:
        self._put((project_id, user_id, "units", brain), [dict(unit) for unit in units])

    def units(
        self, project_id: uuid.UUID, user_id: uuid.UUID, *, brain: uuid.UUID
    ) -> list[dict[str, str]] | None:
        units: list[dict[str, str]] | None = self._get((project_id, user_id, "units", brain))
        return units


# ponytail: one process-wide store; the local API serves one machine (`inspections.INSPECTIONS`).
HOSTS = HostStore()


# --- the owner gate and what a brain may be ---


async def require_owner(
    session: AsyncSession, project_id: uuid.UUID, user_id: uuid.UUID, local: Any
) -> None:
    """Refuse (404, as a machine takeover is) unless this API's machine node (the identity of
    `local`, its own runner, never a caller's) is in the project and `user_id` registered it."""
    from solus_api.hardware.host_topology import LocalHostProvider  # imports the route stack

    machine = await this_machine(session, project_id, await LocalHostProvider(local).identity())
    if machine is None or not owns_machine(machine.attrs, user_id):
        raise APIError(404, "not_found", "Machine not found")


async def holding_robots(
    session: AsyncSession, project_id: uuid.UUID, user_id: uuid.UUID, brain_id: uuid.UUID
) -> list[GraphEntity]:
    """The live robots `user_id` sees that hold `brain_id` (the manual membership edge)."""
    scope = GraphReadScope(project_id, viewer_id=user_id)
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
        .order_by(GraphEntity.id)
        .execution_options(populate_existing=True)
    )
    return [robot for robot in robots if not scope.hides(robot.attrs)]


async def _brain(
    session: AsyncSession,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    brain_id: uuid.UUID,
    *,
    held: bool = True,
) -> GraphEntity:
    """A live SSH onboard brain of this project that `user_id` may see and a live robot they see
    still holds (`held=False`: the node alone), else 404."""
    brain = await session.get(GraphEntity, brain_id, populate_existing=True)
    if (
        brain is None
        or brain.project_id != project_id
        or brain.deleted_at is not None
        or brain.attrs.get("channel") != TransportKind.SSH.value
        or brain.attrs.get("brain_kind") != "onboard"
        or GraphReadScope(project_id, viewer_id=user_id).hides(brain.attrs)
    ):
        raise APIError(404, "not_found", _NOT_FOUND)
    if held and not await holding_robots(session, project_id, user_id, brain_id):
        raise APIError(404, "not_found", _NOT_FOUND)
    return brain


def _stored_facts(project_id: uuid.UUID, brain: GraphEntity) -> tuple[SshFacts, HostKeyFacts]:
    """The brain's connection and key facts, re-validated: they are DB text, and the key must be
    the one this brain's id names."""
    try:
        ssh = SshFacts.model_validate(brain.attrs.get("ssh"))
        key = HostKeyFacts.model_validate(brain.attrs.get("host_key"))
    except ValidationError:
        raise APIError(
            409, "ssh_facts_invalid", "This robot computer's facts are unusable"
        ) from None
    if endpoint_id(project_id, f"{PREFIX}:{_fp_binding(key.fingerprint)}") != brain.id:
        raise APIError(409, "ssh_facts_invalid", "This robot computer's pinned key is not its own")
    return ssh, key


def _mine(ssh: SshFacts, user_id: uuid.UUID) -> None:
    if ssh.by != user_id:
        raise APIError(409, "ssh_not_connected", "Connect this robot computer yourself first")


async def target(
    session: AsyncSession,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    local: Any,
    brain_id: uuid.UUID,
) -> tuple[dict[str, Any], str]:
    """What a runner is handed for `brain_id` and the fingerprint it must see: refused unless the
    caller owns this machine, may see the brain and is the member who connected it."""
    await require_owner(session, project_id, user_id, local)
    brain = await _brain(session, project_id, user_id, brain_id)
    ssh, key = _stored_facts(project_id, brain)
    _mine(ssh, user_id)
    spec = {
        "brain_id": str(brain.id),
        "host": ssh.address,
        "user": ssh.user,
        "port": ssh.port,
        "alias": str(brain.id),
        "key_type": key.key_type,
    }
    return spec, key.fingerprint


# --- writing --------------------------------------------------------------------------------------


class RobotTarget(BaseModel):
    """The robot a computer joins: an existing one, or a new one by name."""

    model_config = ConfigDict(extra="forbid")
    robot_id: uuid.UUID | None = None
    name: RobotName | None = None

    @model_validator(mode="after")
    def _one(self) -> RobotTarget:
        if (self.robot_id is None) == (self.name is None):
            raise ValueError("name a robot_id or a new robot's name, not both or neither")
        return self


async def _prior_brain(
    session: AsyncSession,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    brain_id: uuid.UUID,
    address: str,
) -> uuid.UUID | None:
    """The brain last pinned at `address` under another key, among those `user_id` sees."""
    found: uuid.UUID | None = await session.scalar(
        select(GraphEntity.id)
        .where(
            GraphEntity.project_id == project_id,
            GraphEntity.deleted_at.is_(None),
            GraphEntity.id != brain_id,
            GraphEntity.attrs["channel"].astext == TransportKind.SSH.value,
            GraphEntity.attrs["ssh"]["address"].astext == address,
            visible_to(user_id),
        )
        .order_by(GraphEntity.attrs["host_key"]["pinned_at"].astext.desc())
        .limit(1)
    )
    return found


async def _robot(
    session: AsyncSession, project_id: uuid.UUID, user_id: uuid.UUID, spec: Mapping[str, Any]
) -> uuid.UUID:
    try:
        want = RobotTarget.model_validate(spec)
    except ValidationError:
        raise APIError(422, "validation_error", "Name a robot or a new robot's name") from None
    if want.robot_id is not None:
        return (await robot_root(session, project_id, want.robot_id)).id
    assert want.name is not None
    created, _ = await ReviewedHardwareOperations(session, project_id, user_id).create(
        uuid.uuid4(),
        HardwareEntityCreate(kind="robot", name=want.name),
        in_graph=False,
        onboarded_by=user_id,
    )
    return uuid.UUID(str(created["entity"]["id"]))


#: Per-member facts of a brain node: another member's connect starts them over.
_PER_MEMBER: Final = ("approved_folders", "code", "software", "clock", "ssh", "host_key")


async def _adopted_pin(
    session: AsyncSession,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    brain_id: uuid.UUID,
    device_ref: str,
) -> Any:
    """When `user_id` already pinned this brain, its first pin time. Otherwise a node the caller
    sees, or one no live config holds any more, starts over, and None. A node hidden from the
    caller that a live config still holds is another member's: 404, and nothing is written."""
    known = await session.get(GraphEntity, brain_id, populate_existing=True)
    if known is None or known.project_id != project_id:
        return None
    hidden = GraphReadScope(project_id, viewer_id=user_id).hides(known.attrs)
    if hidden and await binding_subjects(session, project_id, {device_ref}):
        raise APIError(404, "not_found", _NOT_FOUND)
    ssh = known.attrs.get("ssh")
    if (
        known.deleted_at is None
        and isinstance(ssh, dict)
        and ssh.get("by") == str(user_id)
        and not hidden
    ):
        try:
            return HostKeyFacts.model_validate(known.attrs.get("host_key")).pinned_at
        except ValidationError:
            raise APIError(
                409, "ssh_facts_invalid", "This robot computer's facts are unusable"
            ) from None
    known.attrs = {k: v for k, v in known.attrs.items() if k not in _PER_MEMBER}
    await session.flush()
    return None


async def connect_brain(
    session: AsyncSession,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    local: Any,
    target_spec: Mapping[str, Any],
    key_type: str,
    key: str,
    ssh: SshFacts,
) -> uuid.UUID:
    """Make the robot computer whose host key is `key` a brain of the robot `target_spec` names
    (`{"robot_id"}` an existing one the caller sees, or `{"name"}` a new one kept out of the graph
    for them) and record its connection and key facts as the caller's (`ssh.by`; a brain another
    member left starts over). The same key is the same brain, wherever it now answers; another
    key is another brain. This is the CARD path: it alone may set a user or port. Returns the
    brain's id and adds the `hardware.host_pinned` event; the caller commits."""
    await require_owner(session, project_id, user_id, local)
    if key_type not in KEY_TYPES or not valid_key(key_type, key):
        raise APIError(422, "validation_error", "Not a supported host key")
    await lock_project(session, project_id)
    binding = _fp_binding(fingerprint(key))
    brain_id = endpoint_id(project_id, f"{PREFIX}:{binding}")
    prior = await _prior_brain(session, project_id, user_id, brain_id, ssh.address)
    # a computer no live robot holds starts over, even for the member who connected it before
    await release_unheld(
        session, project_id, [brain_id], reason="identity_removed", actor_id=user_id
    )
    pinned = await _adopted_pin(session, project_id, user_id, brain_id, f"{PREFIX}:{binding}")
    host_key = HostKeyFacts(
        key_type=key_type,  # type: ignore[arg-type] # checked against KEY_TYPES above
        fingerprint=fingerprint(key),
        pinned_at=pinned or utcnow(),
    )
    with bind_scope(replace(current_scope(project_id), viewer_id=user_id)):
        robot_id = await _robot(session, project_id, user_id, target_spec)
        await upsert_onboard_brain(
            session,
            project_id,
            robot_id,
            PortableTransportBinding(kind=TransportKind.SSH, binding=binding),
            record=ProvenanceRecord(by=FieldProvenance.USER),
            facts=BrainFacts(ssh=ssh.model_copy(update={"by": user_id}), host_key=host_key),
            created_by=user_id,
            allow_ssh_identity=True,  # the card path alone may add a robot computer
        )
    user, project = await session.get(User, user_id), await session.get(Project, project_id)
    if user is not None and project is not None:
        emit_event(
            session,
            user=user,
            event_type=PINNED_EVENT,
            team_id=project.team_id,
            project_id=project_id,
            payload={
                "brain_id": str(brain_id),
                "key_type": key_type,
                "prior_brain_id": str(prior) if prior is not None else None,
            },
        )
    return brain_id


_HOST: Final = TypeAdapter(Host)


async def relocate_brain(
    session: AsyncSession,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    local: Any,
    brain_id: uuid.UUID,
    address: str,
    host: str,
) -> None:
    """The card-free path: the caller's own brain answers at a new `address` or is labelled
    `host`. The user and port never change here, and only the member who connected the brain
    may move it. The caller commits."""
    await require_owner(session, project_id, user_id, local)
    await lock_project(session, project_id)
    brain = await _brain(session, project_id, user_id, brain_id)
    ssh, _ = _stored_facts(project_id, brain)
    _mine(ssh, user_id)
    try:
        moved = ssh.model_copy(
            update={"address": _HOST.validate_python(address), "host": _HOST.validate_python(host)}
        )
    except ValidationError:
        raise APIError(422, "validation_error", "Not a host name or address") from None
    brain.attrs = {**brain.attrs, "ssh": moved.model_dump(mode="json")}
    await session.flush()


_FOLDER: Final = TypeAdapter(AbsolutePath)


#: Folders no approval may name: the root, and the system and credential directories.
_SYSTEM_ROOTS: Final = ("/etc", "/root", "/proc", "/sys", "/dev", "/boot", "/bin", "/sbin", "/lib")
_SYSTEM_ROOTS_EXACT: Final = ("/", "/home", "/usr", "/var", "/opt", "/tmp")  # noqa: S108
_SECRET_DIRS: Final = (".ssh", ".gnupg")
_FOLDERS: Final = TypeAdapter(ApprovedFolders)


def _approvable(path: str) -> str:
    """`path` normalised (no `//`, `.`, trailing `/`), or a 422 when it is too broad to approve."""
    clean = "/" + posixpath.normpath(path).lstrip("/")
    parts = clean.split("/")
    if (
        clean in _SYSTEM_ROOTS_EXACT
        or (len(parts) == 3 and parts[1] in ("home", "Users"))  # a home folder itself
        or any(clean == root or clean.startswith(root + "/") for root in _SYSTEM_ROOTS)
        or any(part in _SECRET_DIRS for part in parts)
    ):
        raise APIError(422, "validation_error", "That folder is too broad to approve")
    return clean


async def add_folder(
    session: AsyncSession,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    local: Any,
    brain_id: uuid.UUID,
    folder: str,
) -> list[str]:
    """Add `folder` (absolute, normalised, once, not a system root) to the folders the caller
    approved on their brain; the list now. Refuses past `MAX_APPROVED_FOLDERS`. The caller
    commits."""
    await require_owner(session, project_id, user_id, local)
    await lock_project(session, project_id)
    brain = await _brain(session, project_id, user_id, brain_id)
    _mine(_stored_facts(project_id, brain)[0], user_id)
    try:
        path = _FOLDER.validate_python(folder)
    except ValidationError:
        raise APIError(422, "validation_error", "A folder is an absolute path") from None
    try:
        stored = _FOLDERS.validate_python(brain.attrs.get("approved_folders", []))
    except ValidationError:
        raise APIError(409, "ssh_facts_invalid", "The approved folders are unusable") from None
    folders = [*dict.fromkeys([*stored, _approvable(path)])]
    if len(folders) > MAX_APPROVED_FOLDERS:
        raise APIError(422, "validation_error", "Too many approved folders on this computer")
    brain.attrs = {**brain.attrs, "approved_folders": folders}
    await session.flush()
    return folders
