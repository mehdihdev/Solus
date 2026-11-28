"""The detection routes' orchestration as services (docs/api/hardware.md §4-5): a device's proposal,
its confirmation, and a decided link suggestion with the session an accepted device starts. The
routes and SOL's hardware tools both call these (SOLUSDEV-326 P2).

Each takes the project and the acting member explicitly and reads through the caller's bound read
scope, which is that member's (`ProjectCtx` for a route, the turn's scope for a tool). It flushes
and never commits; the caller emits the events, commits and publishes. New hardware is created in
the graph with no onboarder unless a Solus caller passes `in_graph`/`onboarded_by` — never a body.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass
from time import perf_counter
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.core.errors import APIError
from solus_api.graph.read_scope import GraphReadScope
from solus_api.hardware.cad_suggestions import (
    accept_cad_suggestion,
    filter_visible_suggestions,
    is_cad_suggestion,
)
from solus_api.hardware.config import (
    BrainIdentity,
    ConfigDraft,
    EntityHardwareConfig,
    FieldProvenance,
    LifecycleState,
    PartConfig,
    PortableTransportBinding,
    ProtocolBinding,
    ProvenanceRecord,
    TelemetryChannel,
    _leaf_items,
    lookup,
)
from solus_api.hardware.connections import connection_state
from solus_api.hardware.detect import (
    ConfirmIn,
    ConfirmResult,
    ProposalOut,
    ProposeIn,
    bind_device,
    bound_repo_config_ids,
    confirm_proposal,
    detected_devices_wire,
    exclude_bound,
    propose_via_local,
    reconcile_device,
    validated_repo_root,
)
from solus_api.hardware.device_memory import device_context
from solus_api.hardware.links import decide_suggestion, serialize_suggestion
from solus_api.hardware.local_runtime import plan_session, prepare_session
from solus_api.hardware.operations import HardwareEntityCreate, ReviewedHardwareOperations
from solus_api.hardware.ownership import current_parent
from solus_api.hardware.proposal_cache import PROPOSALS
from solus_api.hardware.repo_evidence import read_repo_evidence
from solus_api.hardware.ssh_host_devices import set_via
from solus_api.hardware.store import (
    PART_KINDS,
    hardware_entity,
    put_entity_config,
    read_entity_config,
    robot_root,
)
from solus_api.models import GraphEntity, HardwareSuggestion, SolusEntry

if TYPE_CHECKING:
    from solus_api.hardware.connections import HardwareConnections
    from solus_api.livebench.sessions import SessionManager

logger = logging.getLogger(__name__)
NO_RUNNER = "the local runner (livebench) is not installed on this server"


async def propose_detected(
    session: AsyncSession,
    local: Any,
    *,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    device_ref: str,
    options: ProposeIn,
) -> ProposalOut:
    """Interrogate the device within its budget, keep the proposal briefly for this member's
    confirm, and return it with the link suggestions this member may see (§1a)."""
    repo_root = validated_repo_root(options.repo_root)
    evidence = await read_repo_evidence(local, project_id, user_id, options.source_refs)
    fresh = await propose_via_local(
        local,
        device_ref,
        repo_root=repo_root,
        budget_s=options.budget_s,
        repo_sources=evidence.sources,
    )
    current = await read_repo_evidence(local, project_id, user_id, options.source_refs)
    if current.digest != evidence.digest:
        raise APIError(409, "source_changed", "The source changed during review. Propose again.")
    PROPOSALS.put(evidence.key(project_id, user_id, device_ref), fresh)
    proposal = exclude_bound(fresh, await bound_repo_config_ids(session, project_id))
    suggestions = await filter_visible_suggestions(
        session, project_id, user_id, await reconcile_device(session, project_id, proposal)
    )
    return proposal.model_copy(
        update={"suggestions": [serialize_suggestion(row) for row in suggestions]}
    )


@dataclass(frozen=True)
class Confirmation:
    """What a confirm wrote, and the connection attempt its caller schedules once committed."""

    result: ConfirmResult
    attempt_id: uuid.UUID | None
    proposal_reused: bool
    #: `perf_counter()` once the reviewed proposal was in hand (the caller's timing split).
    proposed_at: float


async def _enumerated(local: Any, device_ref: str) -> list[dict[str, Any]]:
    """The device as this machine lists it right now (opens no port)."""
    devices = detected_devices_wire(await asyncio.to_thread(local.detect_devices))
    return [device for device in devices if device["device_ref"] == device_ref]


async def _still_here(local: Any, device_ref: str) -> list[dict[str, Any]]:
    """The device as listed now, or 404 when it left since it was reviewed (opens no port)."""
    matching = await _enumerated(local, device_ref)
    if not matching:
        raise APIError(404, "device_not_found", "The device is no longer connected")
    return matching


def _same_connection(matching: list[dict[str, Any]], proposal: ProposalOut) -> None:
    """A connection-only confirm binds the device it reviewed, never a changed one."""
    expected = proposal.identity.model_dump(mode="json") if proposal.identity else None
    if (
        len(matching) != 1
        or matching[0].get("ambiguous")
        or expected is None
        or not isinstance(matching[0].get("identity"), dict)
        or any(
            matching[0]["identity"].get(key) != expected.get(key)
            for key in ("kind", "binding", "vid", "pid")
        )
    ):
        raise APIError(
            409, "device_changed", "Device identity changed; review the connection again"
        )


async def _reviewed_proposal(
    session: AsyncSession,
    local: Any,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    device_ref: str,
    body: ConfirmIn,
) -> tuple[ProposalOut, bool]:
    """The proposal a confirm accepts rows from, and whether it is this member's cached review:
    a cached one needs the device still here; otherwise the wire is asked again."""
    repo_root = validated_repo_root(body.repo_root)
    evidence = await read_repo_evidence(local, project_id, user_id, body.source_refs)
    # Source-backed confirmation must refer to this actor's still-current reviewed snapshot.
    cached = PROPOSALS.take(
        evidence.key(project_id, user_id, device_ref), [a.row_id for a in body.accepted]
    )
    if body.source_refs and cached is None:
        raise APIError(409, "proposal_changed", "Source review expired or changed. Propose again.")
    if cached is not None:
        await _still_here(local, device_ref)
    proposal = exclude_bound(
        cached
        if cached is not None
        else await propose_via_local(local, device_ref, repo_root=repo_root, budget_s=0.5),
        await bound_repo_config_ids(session, project_id),
    )
    return proposal, cached is not None


async def confirm_detected(
    session: AsyncSession,
    local: Any,
    connections: HardwareConnections,
    *,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    device_ref: str,
    body: ConfirmIn,
    in_graph: bool = True,
    onboarded_by: uuid.UUID | None = None,
) -> Confirmation:
    """Write the robot (new or existing), the accepted parts and the config the member reviewed.
    A session to start claims the local runtime first; the caller schedules the returned attempt
    after it commits."""
    proposal, reused = await _reviewed_proposal(
        session, local, project_id, user_id, device_ref, body
    )
    if body.connection_only:
        _same_connection(await _enumerated(local, device_ref), proposal)
    start_session = body.start_session and not body.connection_only
    runtime_id = await connections.ensure_owner() if start_session else None
    proposed_at = perf_counter()
    result = await confirm_proposal(
        session,
        project_id=project_id,
        proposal=proposal,
        body=body,
        created_by=user_id,
        in_graph=in_graph,
        onboarded_by=onboarded_by,
    )
    attempt_id = uuid.uuid4() if start_session else None
    if attempt_id is not None:
        result.robot.attrs = {
            **result.robot.attrs,
            "connection": connection_state(attempt_id, runtime_id=runtime_id),
        }
    return Confirmation(result, attempt_id, reused, proposed_at)


async def confirm_inspected(
    session: AsyncSession,
    local: Any,
    *,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    proposal: ProposalOut,
    body: ConfirmIn,
    in_graph: bool,
    onboarded_by: uuid.UUID | None,
    host: uuid.UUID | None = None,
) -> ConfirmResult:
    """SOL's add_parts and add_connection (SOLUSDEV-326 P2): the member's inspection, stamped on
    the card they approved, written as they saw it. The device must still be here — a bare
    connection the very one inspected — and nothing listens to it again; no session starts.
    For a device heard on a robot computer (P6), `local` is that computer's RemoteHost and
    `host` its brain: the device's identity item is then reached `via` it, on the robot that owns
    it alone."""
    matching = await _still_here(local, proposal.device_ref)
    if body.connection_only:
        _same_connection(matching, proposal)
    result = await confirm_proposal(
        session,
        project_id=project_id,
        proposal=proposal,
        body=body,
        created_by=user_id,
        in_graph=in_graph,
        onboarded_by=onboarded_by,
    )
    if host is not None:
        await set_via(session, project_id, user_id, result.robot.id, proposal.device_ref, host)
    return result


async def add_inspected_board(
    session: AsyncSession,
    local: Any,
    *,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    proposal: ProposalOut,
    name: str,
    channels: list[str],
    key: uuid.UUID,
) -> tuple[dict[str, Any], bool]:
    """SOL's add_parts with no robot: a board streaming lines is ONE part, out of the graph for
    the member who inspected it, keyed by its device ref (`external_ref`), with one telemetry
    channel per column and how to reach it in its own config. The device must still be here;
    nothing listens to it again. Through the reviewed creator: the response, and whether it was
    a replay of `key`."""
    await _still_here(local, proposal.device_ref)
    return await ReviewedHardwareOperations(session, project_id, user_id).create(
        key,
        HardwareEntityCreate(kind="part", name=name, config=board_config_draft(proposal, channels)),
        in_graph=False,
        onboarded_by=user_id,
        external_ref=proposal.device_ref,
    )


_DETECTED = ProvenanceRecord(by=FieldProvenance.DETECTED)


def board_config_draft(proposal: ProposalOut, channels: list[str]) -> ConfigDraft:
    """A lone board's config as inspected: one live telemetry channel per column, and the one
    brain that reaches it with the driver that was heard."""
    identity = proposal.identity
    if identity is None or proposal.driver_id is None or proposal.stream is None:
        raise APIError(422, "validation_error", "Only a board that streams lines is added alone")
    try:
        return ConfigDraft(
            component=PartConfig(
                telemetry=[TelemetryChannel(name=channel) for channel in channels],
                lifecycle=LifecycleState.LIVE,
            ),
            identity=[
                BrainIdentity(
                    binding=PortableTransportBinding(
                        kind=identity.kind,
                        binding=identity.binding,
                        vid=identity.vid,
                        pid=identity.pid,
                    ),
                    protocol=ProtocolBinding(driver_id=proposal.driver_id, params=proposal.params),
                )
            ],
            provenance={"component": _DETECTED, "identity": _DETECTED},
        )
    except ValidationError:
        raise APIError(422, "validation_error", "The board's channels cannot be stored") from None


@dataclass(frozen=True)
class ReplaceableBoard:
    """The lone part whose own device an inspection heard, as its Update card names it."""

    part: GraphEntity
    version: int
    channels: list[str]
    driver: dict[str, Any] | None  # the brain's `{driver_id, params}` an update replaces


async def replaceable_board(
    session: AsyncSession, project_id: uuid.UUID, device_ref: str
) -> ReplaceableBoard | None:
    """The part add_parts updates in place instead of adding a second one: the device's ONLY
    holder, a part on no robot the bound read scope's member can see, whose config is this one
    device and nothing wired behind it. Anything else is None: the add keeps its 409."""
    context = await device_context(session, project_id, [{"device_ref": device_ref}], None)
    holders = {held for held, _ in context.holders.get(device_ref, ())}
    if len(holders) != 1:
        return None
    try:
        part = await hardware_entity(session, project_id, holders.pop())
        if part.kind not in PART_KINDS or await current_parent(session, project_id, part.id):
            return None
        entry, config = await read_entity_config(session, project_id, part.id)
    except APIError:  # hidden from this member, several owners, or a config to migrate first
        return None
    if entry is None or config is None or config.bus_map:
        return None
    if [brain.device_ref for brain in config.identity] != [device_ref]:
        return None
    telemetry = config.component.telemetry if config.component is not None else []
    protocol = config.identity[0].protocol
    return ReplaceableBoard(
        part,
        entry.config_version,
        [channel.name for channel in telemetry],
        protocol.model_dump(mode="json") if protocol is not None else None,
    )


def _under(path: str, *roots: str) -> bool:
    return any(path == root or path.startswith(f"{root}.") for root in roots)


def _following(current: EntityHardwareConfig, draft: dict[str, Any]) -> dict[str, Any]:
    """`current` (one brain) following the draft's channels and driver, and nothing its Update
    card does not show: a channel whose name survives keeps its unit, range and display, the
    brain its kind and the part its lifecycle, each with the record of who set it."""
    kept = current.model_dump(mode="json")
    component = kept["component"] or {}
    before = component.get("telemetry", [])
    position = {channel["name"]: index for index, channel in enumerate(before)}
    detected = _DETECTED.model_dump(mode="json")
    records = {"identity": detected, "component.telemetry": detected}
    telemetry = []
    for index, channel in enumerate(draft["component"]["telemetry"]):
        was = position.get(channel["name"])
        telemetry.append(channel if was is None else before[was])
        if was is None:
            continue
        old = f"component.telemetry.{was}."
        for path, _ in _leaf_items(before[was], old):
            if path != f"{old}name":
                record = current.provenance_of(path).model_dump(mode="json")
                records[f"component.telemetry.{index}.{path.removeprefix(old)}"] = record
    records["identity.0.kind"] = current.provenance_of("identity.0.kind").model_dump(mode="json")
    if lookup(current.provenance, "component.lifecycle") is None:
        records["component.lifecycle"] = detected  # no component before: the default, unchanged
    replaced = ("identity", "component.telemetry")
    return {
        **kept,
        "component": {**component, "telemetry": telemetry},
        "identity": [{**draft["identity"][0], "kind": current.identity[0].kind}],
        "provenance": {
            **{k: v for k, v in kept["provenance"].items() if not _under(k, *replaced)},
            **records,
        },
    }


async def update_inspected_board(
    session: AsyncSession,
    local: Any,
    *,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    part: GraphEntity,
    proposal: ProposalOut,
    channels: list[str],
    expected_version: int,
) -> SolusEntry:
    """SOL's add_parts on a lone part's own device (SOLUSDEV-326 P5): the part follows what its
    board streams now. Only its telemetry channel list and its one brain's driver and params are
    replaced (`_following`), at `expected_version` (else 409 `config_conflict`, as is a config
    that is no longer that one brain alone); its id, name, `external_ref` and every other config
    field stay. The device must still be here; nothing listens to it again."""
    await _still_here(local, proposal.device_ref)
    draft = board_config_draft(proposal, channels).model_dump(mode="json")
    _, current = await read_entity_config(session, project_id, part.id)
    if current is None or len(current.identity) != 1 or current.bus_map:
        raise APIError(409, "config_conflict", "Configuration changed; review the current version")
    try:
        config = EntityHardwareConfig.model_validate(_following(current, draft))
    except ValidationError:
        raise APIError(422, "validation_error", "The board's channels cannot be stored") from None
    return await put_entity_config(
        session,
        project_id,
        part,
        config,
        expected_version=expected_version,
        created_by=user_id,
    )


@dataclass(frozen=True)
class Decision:
    """A decided suggestion and what accepting it linked, for the caller's events and reply."""

    row: HardwareSuggestion
    #: `bound`, `robot_id`, `session_id`, `session_error`, `bind_error`, as the routes answer.
    binding: dict[str, Any]
    #: Parts an accepted CAD suggestion attached to its robot.
    attached_count: int = 0

    @property
    def device_bound(self) -> bool:
        return self.row.subject_kind == "device" and bool(self.binding["bound"])


async def decide_and_link(
    session: AsyncSession,
    local: Any,
    manager: SessionManager,
    *,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    suggestion_id: uuid.UUID,
    accept: bool,
    reason: str | None,
) -> Decision:
    """Accept or reject one link suggestion as `user_id`. Accepting a device binds it to the
    robot and starts the robot's session; accepting a CAD part attaches the part."""
    # SOLUSDEV-326: a suggestion naming a robot out of the graph is its onboarder's alone —
    # decided by no one else, refused before anything (a 409 would say it exists).
    pending = await session.get(HardwareSuggestion, suggestion_id)
    if pending is not None and pending.project_id == project_id:
        robot = await session.get(GraphEntity, pending.candidate_robot_id)
        if robot is not None and GraphReadScope(project_id, viewer_id=user_id).hides(robot.attrs):
            raise APIError(404, "not_found", "Suggestion not found")
    row = await decide_suggestion(
        session, project_id, suggestion_id, accept, user_id, reason=reason
    )
    binding: dict[str, Any] = {
        "bound": False,
        "robot_id": row.candidate_robot_id,
        "session_id": None,
        "session_error": None,
        "bind_error": None,
    }
    if accept and row.subject_kind == "device":
        binding.update(await _bind_device(session, local, manager, project_id, user_id, row))
    elif accept and is_cad_suggestion(row):
        outcome = await accept_cad_suggestion(session, project_id, row, user_id)
        attached = outcome.pop("attached_count", 0)
        return Decision(row, {**binding, **outcome}, attached)
    return Decision(row, binding)


async def _bind_device(
    session: AsyncSession,
    local: Any,
    manager: SessionManager,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    row: HardwareSuggestion,
) -> dict[str, Any]:
    """An accepted device suggestion binds the wire to that robot: re-propose (the wire is the
    truth), write identity/protocol/bus map, key the parts, open the session. A refused bind
    writes nothing: its savepoint is undone and the caller commits only the decision."""
    if local is None:
        return {"bind_error": NO_RUNNER}
    try:
        async with session.begin_nested():
            proposal = exclude_bound(
                await propose_via_local(local, row.subject_ref, repo_root=None, budget_s=0.5),
                await bound_repo_config_ids(session, project_id),
            )
            robot = await robot_root(session, project_id, row.candidate_robot_id)
            await bind_device(session, project_id, robot, proposal, created_by=user_id)
    except APIError as exc:
        return {"bind_error": exc.message}
    session_id, session_error = await start_robot_session(
        manager, local, project_id, robot, 1.0, session=session, account_id=user_id
    )
    return {"bound": True, "session_id": session_id, "session_error": session_error}


async def start_robot_session(
    manager: SessionManager,
    local: Any,
    project_id: uuid.UUID,
    robot: GraphEntity,
    window_seconds: float,
    *,
    session: AsyncSession,
    account_id: uuid.UUID,
) -> tuple[uuid.UUID | None, str | None]:
    """Open the robot's session through the one shared opener (SOLUSDEV-326); the robot exists
    either way, so a session that does not start is reported, never raised."""
    try:
        plan = await plan_session(local, session, project_id, robot)
        opener = await prepare_session(local, plan, account_id)
        record = await manager.start(
            project_id,
            mode="real",
            provider="robot",
            label=opener.label,
            open_conn=opener.open,
            window_seconds=window_seconds,
            device=opener.device,
            # SOLUSDEV-321 P2-T3: the robot's session runs its window evaluator as this member
            robot_entity_id=robot.id,
            owner_user_id=account_id,
            started_via="hardware",
            device_refs=frozenset(ref for _, ref, _ in opener.documents),
        )
    except APIError as exc:
        return None, exc.message
    except Exception as exc:
        logger.warning("session after binding failed: %s", type(exc).__name__)
        return None, f"{type(exc).__name__}: the session did not start"
    return record.id, None
