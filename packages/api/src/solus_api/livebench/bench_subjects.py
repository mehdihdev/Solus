"""SOLUSDEV-330 P1: what a bench session is of, and what follows from it — the picked parts'
root, the brains that carry them, whether a start attaches to a session its caller already has,
whether an open would restart a board, and who may see a session (docs/api/bench-sessions.md
sections 3 to 7).

Plain functions for the session service, the recording service, the bench stream and SOL's
tools. Every graph read is the caller's: `current_scope` is whatever the route or the tool
bound, and nothing bound hides nothing, so a tool binds its member's scope first. The two
checks a socket makes (`session_hidden`) take their viewer as an argument instead.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.cards import single_line
from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.read_scope import GraphReadScope
from solus_api.hardware.config import TRANSPORT_PREFIX, EntityHardwareConfig, TransportKind
from solus_api.hardware.store import PART_KINDS, ROBOT_KIND, hardware_entity, robot_root
from solus_api.livebench.bench_subject_types import (
    MAX_SUBJECT_PARTS,
    BenchDeps,
    BenchSubject,
    SessionRecording,
    SubjectKind,
    SubjectRecording,
)
from solus_api.livebench.runs.store import readable_by
from solus_api.livebench.session_link_brains import NO_LINK_BRAINS, LinkBrain
from solus_api.livebench.sessions import BenchSessionOut, SessionManager
from solus_api.livebench.sim_runs import robot_of_part
from solus_api.models import GraphEntity

if TYPE_CHECKING:
    from solus_api.livebench.looks.look_types import SessionLooksOut
    from solus_api.livebench.runs.capture import RunCaptureManager
    from solus_api.livebench.session_stream_types import SessionStreamOut

logger = logging.getLogger(__name__)

SUBJECT_NAME_MAX: Final = 160
PART_NOT_FOUND: Final = "Part not found"
SUBJECT_SPLIT: Final = "The picked parts are on more than one robot; start one session for each."
PART_ON_NO_BRAIN: Final = "A picked part is on no brain of this hardware, so nothing streams it."
TOO_MANY_PARTS: Final = f"A session holds at most {MAX_SUBJECT_PARTS} picked parts."


@dataclass(frozen=True)
class PartsPlan:
    """The subject the picked parts make: their one root (the robot they share, or the lone
    part itself), whether that root is a robot, and the parts as picked."""

    root: GraphEntity
    robot: bool
    parts: tuple[GraphEntity, ...]


@dataclass(frozen=True)
class AttachPlan:
    """What a start does about the brains it needs. `attach_to`: a session of the caller that
    is widened instead of anything opening. `open_refs`: the brains still to open. `widen`: the
    caller's other sessions that hold some of the needed brains and take the picked parts."""

    attach_to: UUID | None
    open_refs: frozenset[str]
    widen: tuple[UUID, ...]


def bench_deps_of(state: Any) -> BenchDeps:
    """What the session and recording services need, from an app state. A state with no
    capture manager, artifact store or hub (a bare test app) gives None for it."""
    return BenchDeps(
        local=getattr(state, "bench_local", None),
        settings=state.settings,
        manager=state.bench_sessions,
        captures=getattr(state, "bench_runs", None),
        artifacts=getattr(state, "artifact_store", None),
        hub=getattr(state, "graph_hub", None),
        media=getattr(state, "bench_media", None),
        looks=getattr(state, "bench_looks", None),
        recordings=getattr(state, "bench_recordings", None),
    )


async def _visible_part(db: AsyncSession, project_id: UUID, part_id: UUID) -> GraphEntity:
    """A live part of this project the caller may see. A hidden part, another project's, a
    robot and an unknown id are one answer: none says which it was."""
    try:
        part = await hardware_entity(db, project_id, part_id)
    except APIError:
        raise APIError(404, "not_found", PART_NOT_FOUND) from None
    if part.kind not in PART_KINDS:
        raise APIError(404, "not_found", PART_NOT_FOUND)
    return part


async def resolve_parts(db: AsyncSession, project_id: UUID, part_ids: Sequence[UUID]) -> PartsPlan:
    """The picked parts and the one root they share: their robot, else the lone part itself.
    Raises `404 not_found` for a part the caller cannot pick and `422 subject_split`, naming
    each root with its parts, when the picks have more than one root."""
    picked = list(dict.fromkeys(part_ids))
    if not 0 < len(picked) <= MAX_SUBJECT_PARTS:
        raise APIError(422, "validation_error", f"Pick 1 to {MAX_SUBJECT_PARTS} parts.")
    parts = [await _visible_part(db, project_id, part_id) for part_id in picked]
    by_root: dict[UUID, list[UUID]] = {}
    for part in parts:
        robot = await robot_of_part(db, project_id, part.id)
        by_root.setdefault(robot or part.id, []).append(part.id)
    if len(by_root) > 1:
        details = [
            {"root_id": str(root), "part_ids": [str(part) for part in under]}
            for root, under in by_root.items()
        ]
        raise APIError(422, "subject_split", SUBJECT_SPLIT, details=details)
    (root_id,) = by_root
    if root_id == parts[0].id:  # one root that is a part: that part alone was picked
        return PartsPlan(root=parts[0], robot=False, parts=(parts[0],))
    return PartsPlan(root=await robot_root(db, project_id, root_id), robot=True, parts=tuple(parts))


def carrying_refs(owner: EntityHardwareConfig, part_ids: Iterable[UUID]) -> frozenset[str]:
    """The device refs of the brains the picked parts ride on: the brain of every bus row that
    names a part (`EntityHardwareConfig.brain_of`), and for the configured entity itself (a
    part bound on its own) each of its own brains. Raises `422 validation_error` for a picked
    part on no brain."""
    on_rows: dict[UUID, set[str]] = {}
    for row in owner.bus_map:
        ref = owner.brain_of(row)
        if row.part_entity_id is not None and ref is not None:
            on_rows.setdefault(row.part_entity_id, set()).add(ref)
    own = {brain.device_ref for brain in owner.identity if brain.device_ref is not None}
    carried: set[str] = set()
    for part_id in part_ids:
        refs = own if part_id == owner.entity_id else on_rows.get(part_id, set())
        if not refs:
            raise APIError(
                422, "validation_error", PART_ON_NO_BRAIN, details=[{"part_id": str(part_id)}]
            )
        carried |= refs
    return frozenset(carried)


def _one_line_name(value: object, fallback: str) -> str:
    """A name fit for a record, a card and a model: one printable line of at most 160
    characters; `fallback` where nothing printable is left."""
    return single_line(value, SUBJECT_NAME_MAX) or fallback


def subject_of(
    kind: SubjectKind,
    *,
    root: UUID | None,
    name: str,
    part_ids: Iterable[UUID] = (),
    recording: SubjectRecording | None = None,
) -> BenchSubject:
    """What a session is of. `root` is the robot, the lone part itself, or None for a scene, a
    device and a recording; `part_ids` the picked subset (empty: everything that resolves)."""
    return BenchSubject(
        kind=kind,
        root_id=root,
        name=_one_line_name(name, kind),
        part_ids=list(part_ids),
        recording=(
            None
            if recording is None
            else SubjectRecording(
                name=_one_line_name(recording.name, "recording"), run_id=recording.run_id
            )
        ),
    )


def _refuse_overflow(
    manager: SessionManager, project_id: UUID, session_ids: Iterable[UUID], part_ids: Sequence[UUID]
) -> None:
    """Raise `422 validation_error` where widening one of `session_ids` with `part_ids` would
    take its picked parts past the cap. A session that picked nothing takes everything."""
    for session_id in session_ids:
        subject = manager.get(project_id, session_id).subject
        if subject is None or not subject.part_ids:
            continue
        if len({*subject.part_ids, *part_ids}) > MAX_SUBJECT_PARTS:
            raise APIError(422, "validation_error", TOO_MANY_PARTS)


def plan_attach(
    manager: SessionManager,
    project_id: UUID,
    user_id: UUID,
    needed: frozenset[str],
    *,
    part_ids: Sequence[UUID] = (),
) -> AttachPlan:
    """The attach rule over the caller's own active sessions (`manager.holders`): one that
    holds every needed brain is attached to; with none held everything opens; with some held
    the missing brains open and the holders are widened. Where the caller's sessions hold
    every brain between them, nothing opens: the oldest is attached to and the others widened.
    The 64-part refusal comes first, so nothing is opened or widened before it."""
    holders = manager.holders(project_id, user_id, needed)
    held_by = [session_id for session_id, _ in holders]
    _refuse_overflow(manager, project_id, held_by, part_ids)
    whole = next((session_id for session_id, held in holders if held == needed), None)
    if whole is not None:
        return AttachPlan(attach_to=whole, open_refs=frozenset(), widen=())
    missing = needed.difference(*(held for _, held in holders))
    if holders and not missing:
        return AttachPlan(attach_to=held_by[0], open_refs=frozenset(), widen=tuple(held_by[1:]))
    return AttachPlan(attach_to=None, open_refs=missing, widen=tuple(held_by))


async def _restarts(check: Callable[[str], object], ref: str) -> bool:
    """Whether listening to `ref` restarts its board, asked off the loop. Only a plain False
    clears a board: a check that raises, or answers anything else, counts as restarting."""
    try:
        return await asyncio.to_thread(check, ref) is not False
    except Exception as exc:
        logger.warning(
            "restart check failed; counted as restarting: device_ref=%s error=%s",
            ref,
            type(exc).__name__,
        )
        return True


async def restarting(local: Any, refs: Iterable[str]) -> tuple[str, ...]:
    """The refs among `refs` whose boards an open would restart, in the order given. Fails
    closed: a local runner with no callable `listen_restarts` gives every ref. No refs ask
    nothing."""
    asked = tuple(dict.fromkeys(refs))
    check = getattr(local, "listen_restarts", None)
    if not asked or not callable(check):
        return asked
    return tuple([ref for ref in asked if await _restarts(check, ref)])


def _node_of(path: str) -> str | None:
    """The device node `path` names, every link followed. None where it names none: it does
    not exist, its links loop, or it is no path at all."""
    try:
        return os.path.realpath(path, strict=True)
    except (OSError, ValueError):
        return None


def _seen_at(seen: object, path: str, node: str | None) -> bool:
    """Whether a detected row's `last_seen_path` is the device at `path`: the same string, or
    another name of the same device node (a row carries the by-id link where the device has
    one; a start by path names the tty node). A row whose path resolves to no node is not it."""
    if seen == path:
        return True
    return node is not None and isinstance(seen, str) and _node_of(seen) == node


def _ref_at(rows: object, path: str) -> str | None:
    """The device ref of the detected row seen at `path`; rows of any other shape are skipped.
    Reads the filesystem (`_node_of`), so it is called off the event loop."""
    if not isinstance(rows, list):
        return None
    node = _node_of(path)
    for row in rows:
        if not isinstance(row, dict) or not _seen_at(row.get("last_seen_path"), path, node):
            continue
        ref = row.get("device_ref")
        if isinstance(ref, str) and ref:
            return ref
    return None


async def serial_device_ref(local: Any, serial_number: str | None, path: str | None) -> str | None:
    """The device ref a raw serial start opens: `usb:<serial_number>` by serial number, else
    the ref of the detected device at `path` (`local.detect_devices()` and the comparison of
    device nodes, both off the loop, no port opened). None when no detected device is at that
    path, a path resolves to no node, or detection fails: the caller then cannot ask whether
    the open restarts a board, so it counts as restarting."""
    if serial_number:
        return f"{TRANSPORT_PREFIX[TransportKind.USB_SERIAL]}:{serial_number}"
    detect = getattr(local, "detect_devices", None)
    if not path or not callable(detect):
        return None
    try:
        return await asyncio.to_thread(lambda: _ref_at(detect(), path))
    except Exception as exc:
        logger.warning("device detection failed; no ref for the path: %s", type(exc).__name__)
        return None


def _hardware_of(record: BenchSessionOut) -> set[UUID]:
    """Every entity a session names: its root, the parts it resolved and the parts picked."""
    subject = record.subject
    named = [record.robot_entity_id, *record.part_ids]
    if subject is not None:
        named += [subject.root_id, *subject.part_ids]
    return {entity_id for entity_id in named if entity_id is not None}


async def session_hidden(
    db: AsyncSession,
    project_id: UUID,
    viewer_id: UUID,
    record: BenchSessionOut,
    owner_id: UUID | None,
) -> bool:
    """Whether `viewer_id` may NOT see the session. Its owner always sees it. Anyone else sees
    it when its root and every part it names are theirs to see (docs/api/hardware.md §1a): one
    hidden entity hides the whole session. A real session that names nothing yet (a raw device)
    is its owner's alone; a sim session that names nothing is every member's."""
    if owner_id is not None and owner_id == viewer_id:
        return False
    named = _hardware_of(record)
    if not named:
        return record.mode == "real" and owner_id is not None
    scope = GraphReadScope(project_id, viewer_id=viewer_id)
    rows = await db.scalars(
        select(GraphEntity.attrs).where(
            GraphEntity.project_id == project_id, GraphEntity.id.in_(named)
        )
    )
    return any(scope.hides(attrs or {}) for attrs in rows)


def raw_devices_of_others(
    manager: SessionManager, project_id: UUID, viewer_id: UUID
) -> frozenset[str]:
    """The devices hidden from `viewer_id` for being unresolved (§6), the one rule every read
    asks: those a real session streams that resolve to nothing yet, where that session is
    another member's (`manager.raw_device_owners`). A sim or a recording session keeps no such
    device and a session nobody owns hides none, so theirs reach everyone who may see the
    session. Once a device resolves, its entity's own visibility applies instead."""
    owners = manager.raw_device_owners(project_id)
    return frozenset(device for device, owner in owners.items() if owner not in (None, viewer_id))


def _sessions_named(info: Any) -> set[UUID | None]:
    """The sessions a run's summary names: `session_id`, and `session_ids` once a run can
    record several."""
    return {info.session_id, *getattr(info, "session_ids", ())}


def recording_of(captures: RunCaptureManager | None, session_id: UUID) -> SessionRecording | None:
    """The running recording that names the session, among the manager's active captures; None
    without one, and on an API with no capture manager."""
    if captures is None:
        return None
    for capture in tuple(captures.active.values()):
        info = capture.info
        if info.status != "running" or session_id not in _sessions_named(info):
            continue
        try:
            return SessionRecording(run_id=info.id, started_at=info.started_at)
        except ValidationError:
            logger.warning("running run has no usable start time: run=%s", info.id)
    return None


async def recording_shown_to(
    db: AsyncSession,
    captures: RunCaptureManager | None,
    project_id: UUID,
    viewer_id: UUID,
    session_id: UUID,
) -> SessionRecording | None:
    """The running recording that names the session (`recording_of`), when `viewer_id` may read
    that run, by the run store's own rule (`store.readable_by`, what every run route answers):
    a run that is hidden from them, or has a root hidden from them, is never named to them
    (docs/api/hardware.md §1a), and a capture whose record is not on file is named to nobody.
    The database is read only when a running capture names the session."""
    recording = recording_of(captures, session_id)
    if recording is None or not await readable_by(db, project_id, recording.run_id, viewer_id):
        return None
    return recording


async def subject_shown_to(
    db: AsyncSession, project_id: UUID, viewer_id: UUID, record: BenchSessionOut
) -> BenchSubject | None:
    """The subject one viewer reads on a session (§3). A stated subject stands. A real session
    started with none (the onboarding paths) is of the root it was started on: a `robot`
    subject for a robot, `part` for a part bound on its own, named as `subject_of` names it.
    None where there is no such root, or it is not a live robot or part of this project that
    `viewer_id` may see: a name is never read past the viewer's own scope. One read by id,
    and only for a record that states no subject."""
    root_id = record.robot_entity_id
    if record.subject is not None or root_id is None or record.mode != "real":
        return record.subject
    found = await db.execute(
        select(GraphEntity.kind, GraphEntity.name, GraphEntity.attrs).where(
            GraphEntity.project_id == project_id,
            GraphEntity.id == root_id,
            GraphEntity.deleted_at.is_(None),
        )
    )
    row = found.first()
    if row is None or GraphReadScope(project_id, viewer_id=viewer_id).hides(row.attrs or {}):
        return None
    kind: SubjectKind | None = (
        "robot" if row.kind == ROBOT_KIND else "part" if row.kind in PART_KINDS else None
    )
    return None if kind is None else subject_of(kind, root=root_id, name=row.name)


def _bs_seen_encoders(row: dict[str, Any], streams: Sequence[SessionStreamOut]) -> dict[str, Any]:
    """A robot computer's row (P10) as a viewer who reads only `streams`: one encoder word per
    video stream row of its computer they read (a row no brain names: none)."""
    if "encoders" not in row:
        return row
    brain = row.get("brain_id")
    seen = [s.encoder for s in streams if s.kind == "video" and s.encoder is not None
            and brain is not None and str(s.brain_id) == brain]  # fmt: skip
    return row | {"encoders": seen}


async def stream_brains_hidden(
    db: AsyncSession,
    project_id: UUID,
    record: BenchSessionOut,
    viewer_id: UUID,
    owner_id: UUID | None,
) -> frozenset[UUID]:
    """The brains the record's stream rows name (a robot computer's, P10) that `viewer_id` may
    not see (decision 17, K34 a): a brain the viewer's graph does not show as a live brain. One
    statement; none for its owner or for rows that name no brain. Unlike `hidden_refs` it needs
    no link row of that computer."""
    named = {row.brain_id for row in record.streams if row.brain_id is not None}
    if not named or (owner_id is not None and owner_id == viewer_id):
        return frozenset()
    seen = await db.scalars(
        select(GraphEntity.id).where(
            GraphReadScope(project_id, viewer_id=viewer_id).entity_predicate(),
            GraphEntity.id.in_(named),
            GraphEntity.kind == kinds.HARDWARE_BRAIN,
            GraphEntity.deleted_at.is_(None),
        )
    )
    return frozenset(named.difference(seen))


def present_session(
    record: BenchSessionOut,
    *,
    viewer_id: UUID,
    owner_id: UUID | None,
    recording: SessionRecording | None,
    others_raw: frozenset[str] = frozenset(),
    subject: BenchSubject | None = None,
    brains: Mapping[str, LinkBrain] = NO_LINK_BRAINS,
    hidden_refs: frozenset[str] = frozenset(),
    model_calls: Mapping[str, int] | None = None,
    looks: SessionLooksOut | None = None,
    hidden_brains: frozenset[UUID] = frozenset(),
) -> BenchSessionOut:
    """The record as one viewer reads it: `mine` when they started it, the running `recording`
    that names it and is theirs to read (`recording_shown_to`), and `subject` where the record
    states none (`subject_shown_to`). Each link row it keeps whose device ref is in `brains`
    (`link_brains`) takes that `brain_id` and `label`; no row is added. Anyone but its owner
    reads no link row whose device ref is in `hidden_refs` and no stream row whose `brain_id` is
    in `hidden_brains` (`stream_brains_hidden`; a brain they may not see: hardware not in the
    graph is its onboarder's, decision 17, K34 a), live or ended. Only its owner reads
    `last_summary`: the window is built from everything the connection pumps (packets the
    session did not take included) and its signals cannot be split per viewer, so every other
    member reads None; a session nobody owns keeps answering it. Anyone but its owner reads it
    without the unresolved devices of another member, decided by rule and not by what the record
    happens to list (its `device_ids` are capped): the copy is trimmed when it is another
    member's real session that counted any unresolved packet, or when the record lists a device
    of `others_raw` (`raw_devices_of_others`). Trimmed, those ids leave `device_ids`,
    `counts.unresolved` is 0 and `last_summary` is None. A sim or a recording session, and one
    nobody owns, keep no such device of their own. Nothing else changes; the record given is
    not touched. `model_calls` and `looks` (P7) are its owner's alone: anyone else reads `{}` and
    None, since a count of looks would name a camera that may be hidden from them."""
    mine = owner_id is not None and owner_id == viewer_id
    update: dict[str, Any] = {
        "mine": mine,
        "recording": recording,
        "subject": record.subject or subject,
        "model_calls": dict(model_calls or {}) if mine else {},
        "looks": looks if mine else None,
    }
    if owner_id is not None and not mine:
        update["last_summary"] = None
    theirs = record.mode == "real" and owner_id is not None and not mine
    # stream rows (P5): anyone but the owner reads only the rows of the record's picked parts,
    # and (K34 a) none that names a brain hidden from them
    picked = set(record.subject.part_ids) if record.subject is not None else set()
    update["streams"] = [
        row
        for row in record.streams
        if mine or (row.part_id in picked and row.brain_id not in hidden_brains)
    ]
    # link rows (P2): a source that never resolved is the owner's alone; (P3) with its brain
    kept = [
        row
        for row in record.links
        if (not theirs or row.get("resolved") is True)
        and (mine or row.get("device_ref") not in hidden_refs)  # decision 17: no hidden brain
    ]
    named = [
        row | brains[row["device_ref"]].fields() if row.get("device_ref") in brains else row
        for row in kept
    ]
    update["links"] = named if mine else [_bs_seen_encoders(r, update["streams"]) for r in named]
    counted = theirs and record.counts.get("unresolved", 0) > 0
    if counted or (not mine and others_raw.intersection(record.device_ids)):
        update |= {
            "device_ids": [device for device in record.device_ids if device not in others_raw],
            "counts": {**record.counts, "unresolved": 0},
            "last_summary": None,
        }
    return record.model_copy(update=update)
