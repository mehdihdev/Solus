"""SOLUSDEV-330 P4-08: the snapshot at Record (P4 spec 1.9, docs/api/bench-tools.md §7, "The
revision rows").

`record_revisions` states what was on the robot when Record was pressed, one `RunRevision` a
(what, subject), read in the caller's scope (`current_scope`), so a teammate's run never names
a brain, a CAD node, a code root or a configured part another member keeps out of the graph:

- `firmware_build` of each brain of the run (the `hardware_brain` entities among the robot's
  focus ids, and the endpoint brain of each session's `device_ref`): the newest live `flashed`
  presence plan's binary sha, "flashed by Solus; may have been reflashed since";
- `code_commit` and `working_copy` of each code root a reviewed host edge above those brains
  names: a hosted repository's last-synced sha and branch (its working copy does not apply), or
  a local clone's root `head` (its working copy is unknown);
- `cad_revision` of each part's linked CAD node: its document version;
- `config_version` of each configuration entry of the run's parts and brains: a sha256 of its
  payload, so a new version of the same payload compares unchanged.

Anything with no producer reads `unknown`, "no producer". At most `MAX_REVISIONS` rows: past it
the first are kept and the cut is logged. Values are shas and versions only; labels pass through
`snapshot._portable`, so no local path is kept.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

from sqlalchemy import select

from solus_api.agent.cards import single_line
from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.read_scope import GraphReadScope, current_scope
from solus_api.hardware.store import configuration_entries
from solus_api.hardware.topology import HOST_MARKER, endpoint_id, host_endpoints
from solus_api.livebench.bench_subassembly import subassemblies_of
from solus_api.livebench.focus_scope import focus_entity_ids
from solus_api.livebench.runs.recording_types import MAX_REVISIONS, RevisionWhat, RunRevision
from solus_api.livebench.runs.snapshot import _portable
from solus_api.models import GraphEdge, GraphEntity, SolusEntry, Source

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from solus_api.livebench.runs.models import RunManifest
    from solus_api.livebench.sessions import BenchSessionOut

logger = logging.getLogger("solus.livebench.runs.run_revisions")

_NO_PRODUCER: Final = "no producer"
_FLASHED: Final = "flashed by Solus; may have been reflashed since"
_SYNCED: Final = "as last synced"
_DOCUMENT_VERSION: Final = "document version"
_SHA: Final = re.compile(r"^[0-9a-f]{7,64}$")
_NAME_CHARS: Final = 160
_VALUE_CHARS: Final = 128
#: A local folder source's root entity (`connectors/local_folder.py`).
_CLONE_REF: Final = "clone:"
_CLONE_KINDS: Final = ("local_clone", "local_folder")


async def record_revisions(
    db: AsyncSession,
    project_id: UUID,
    manifest: RunManifest,
    benches: Sequence[BenchSessionOut],
) -> list[RunRevision]:
    """What `manifest`'s run was of at Record (the module docstring), in the caller's scope."""
    scope = current_scope(project_id)
    candidates = await _rv_brain_candidates(db, project_id, manifest, benches)
    seen = await _rv_visible(db, scope, [*(part.entity_id for part in manifest.parts), *candidates])
    brains = [seen[i] for i in candidates if i in seen and seen[i].kind == kinds.HARDWARE_BRAIN]
    parts = [part.entity_id for part in manifest.parts if part.entity_id in seen]
    rows = [
        *await _rv_firmware(db, scope, brains),
        *await _rv_code(db, scope, brains),
        *await _rv_cad(db, scope, parts),
        *await _rv_configs(db, project_id, [*parts, *(brain.id for brain in brains)], seen),
    ]
    if len(rows) > MAX_REVISIONS:
        logger.warning(
            "revisions at Record cut to the first project=%s rows=%s kept=%s",
            project_id,
            len(rows),
            MAX_REVISIONS,
        )
    return rows[:MAX_REVISIONS]


# ---------------------------------------------------------------------------- what is read


async def _rv_brain_candidates(
    db: AsyncSession,
    project_id: UUID,
    manifest: RunManifest,
    benches: Sequence[BenchSessionOut],
) -> list[UUID]:
    """The robot's focus ids (a robot or some of its parts), then each session's endpoint
    brain, first seen first. Which of them are live brains the caller sees is read after."""
    refs = (str((bench.device or {}).get("device_ref") or "") for bench in benches)
    endpoints = [endpoint_id(project_id, ref) for ref in refs if ref]
    return list(dict.fromkeys([*await _rv_focus(db, project_id, manifest), *endpoints]))


async def _rv_focus(db: AsyncSession, project_id: UUID, manifest: RunManifest) -> list[UUID]:
    subject = manifest.subject
    if subject is None or subject.root_id is None or subject.kind == "part":
        return []
    try:
        found = await focus_entity_ids(db, project_id, subject.root_id)
    except APIError:  # the root is not the caller's to read: no brain of it either
        return []
    return sorted(found, key=str)


async def _rv_visible(
    db: AsyncSession, scope: GraphReadScope, ids: Iterable[UUID]
) -> dict[UUID, GraphEntity]:
    """The live entities among `ids` the caller may see, by id."""
    wanted = set(ids)
    if not wanted:
        return {}
    rows = await db.scalars(
        select(GraphEntity).where(
            scope.entity_predicate(),
            GraphEntity.id.in_(wanted),
            GraphEntity.deleted_at.is_(None),
        )
    )
    return {row.id: row for row in rows}


def _rv_name(entity: GraphEntity) -> str:
    return single_line(entity.name or "", _NAME_CHARS) or "Unnamed"


def _rv_label(text: str) -> str | None:
    """`text` on one line, a local path in it omitted (`snapshot._portable`)."""
    line = single_line(text, _NAME_CHARS)
    return str(_portable(line)) if line else None


def _rv_sha(value: Any) -> str | None:
    """`value` as a commit or binary sha (hex, 7 to 64), else None."""
    text = value.lower() if isinstance(value, str) else ""
    return text if _SHA.fullmatch(text) else None


def _rv_unknown(what: RevisionWhat, entity: GraphEntity) -> RunRevision:
    return RunRevision(
        what=what,
        subject_id=entity.id,
        subject_name=_rv_name(entity),
        state="unknown",
        reason=_NO_PRODUCER,
    )


def _rv_recorded(what: RevisionWhat, entity: GraphEntity, value: str, **fields: Any) -> RunRevision:
    return RunRevision(
        what=what,
        subject_id=entity.id,
        subject_name=_rv_name(entity),
        state="recorded",
        value=value,
        **fields,
    )


# -------------------------------------------------------------------------- firmware build


async def _rv_firmware(
    db: AsyncSession, scope: GraphReadScope, brains: Sequence[GraphEntity]
) -> list[RunRevision]:
    """Each brain's newest live `flashed` presence plan; a plan prepared or unknown is never
    read."""
    if not brains:
        return []
    plans = await db.scalars(
        select(GraphEntity)
        .where(
            scope.entity_predicate(),
            GraphEntity.kind == kinds.HARDWARE_PRESENCE_PLAN,
            GraphEntity.deleted_at.is_(None),
            GraphEntity.attrs["status"].astext == "flashed",
            GraphEntity.attrs["brain_id"].astext.in_([str(brain.id) for brain in brains]),
        )
        .order_by(GraphEntity.updated_at.desc(), GraphEntity.id)
    )
    newest: dict[str, GraphEntity] = {}
    for plan in plans:
        newest.setdefault(str(plan.attrs.get("brain_id")), plan)
    return [_rv_flashed(brain, newest.get(str(brain.id))) for brain in brains]


def _rv_flashed(brain: GraphEntity, plan: GraphEntity | None) -> RunRevision:
    sha = _rv_sha(plan.attrs.get("binary_sha256")) if plan is not None else None
    if plan is None or sha is None:
        return _rv_unknown("firmware_build", brain)
    return _rv_recorded(
        "firmware_build",
        brain,
        sha,
        label=_FLASHED,
        producer="presence_plan",
        as_of=plan.updated_at,
    )


# ---------------------------------------------------------------- code commit, working copy


async def _rv_code(
    db: AsyncSession, scope: GraphReadScope, brains: Sequence[GraphEntity]
) -> list[RunRevision]:
    """Each code root named above the brains: its commit and its working copy."""
    roots = await _rv_code_roots(db, scope, {str(brain.id) for brain in brains})
    found = await _rv_visible(db, scope, roots)
    entities = [found[root] for root in roots if root in found]
    sources = await _rv_sources(db, scope.project_id, {e.source_id for e in entities})
    local = [source.id for source in sources.values() if _rv_cursor_sha(source) is None]
    clones = await _rv_clones(db, scope, local)
    rows: list[RunRevision] = []
    for entity in entities:
        source = sources.get(entity.source_id) if entity.source_id is not None else None
        rows.extend(_rv_code_rows(entity, source, clones))
    return rows


async def _rv_code_roots(
    db: AsyncSession, scope: GraphReadScope, brain_ids: set[str]
) -> list[UUID]:
    """The code roots (`software_entity_id`) of the live reviewed host edges the caller sees
    that serve one of `brain_ids`, first seen first."""
    if not brain_ids:
        return []
    found = await db.scalars(
        select(GraphEdge.attrs)
        .where(
            scope.edge_predicate(),
            GraphEdge.attrs["managed_by"].astext == HOST_MARKER,
            GraphEdge.attrs["software_entity_id"].astext.is_not(None),
            GraphEdge.origin == "manual",
            GraphEdge.source_id.is_(None),
            GraphEdge.deleted_at.is_(None),
        )
        .order_by(GraphEdge.id)
    )
    roots = (
        _rv_uuid(attrs.get("software_entity_id"))
        for attrs in found
        if host_endpoints(attrs) & brain_ids
    )
    return list(dict.fromkeys(root for root in roots if root is not None))


def _rv_uuid(value: Any) -> UUID | None:
    try:
        return UUID(value) if isinstance(value, str) else None
    except ValueError:
        return None


async def _rv_sources(
    db: AsyncSession, project_id: UUID, ids: set[UUID | None]
) -> dict[UUID, Source]:
    wanted = {source_id for source_id in ids if source_id is not None}
    if not wanted:
        return {}
    rows = await db.scalars(
        select(Source).where(Source.project_id == project_id, Source.id.in_(wanted))
    )
    return {row.id: row for row in rows}


def _rv_cursor_sha(source: Source) -> str | None:
    """A hosted repository's last-synced sha, held in its cursor."""
    return _rv_sha((source.cursor or {}).get("sha"))


async def _rv_clones(
    db: AsyncSession, scope: GraphReadScope, source_ids: Sequence[UUID]
) -> dict[UUID, GraphEntity]:
    """Each local source's root entity the caller sees, by source."""
    if not source_ids:
        return {}
    rows = await db.scalars(
        select(GraphEntity).where(
            scope.entity_predicate(),
            GraphEntity.source_id.in_(list(source_ids)),
            GraphEntity.external_ref == _CLONE_REF,
            GraphEntity.kind.in_(_CLONE_KINDS),
            GraphEntity.deleted_at.is_(None),
        )
    )
    return {row.source_id: row for row in rows if row.source_id is not None}


def _rv_code_rows(
    root: GraphEntity, source: Source | None, clones: Mapping[UUID, GraphEntity]
) -> list[RunRevision]:
    """A root's commit, as last synced, and its working copy: not applicable to a hosted
    repository, unknown for a local clone (no dirty flag is read)."""
    hosted = _rv_cursor_sha(source) if source is not None else None
    if source is not None and hosted is not None:
        commit = _rv_commit(root, hosted, source.cursor.get("branch"), source.last_synced_at)
        copy = RunRevision(
            what="working_copy",
            subject_id=root.id,
            subject_name=_rv_name(root),
            state="not_applicable",
        )
        return [commit, copy]
    clone = clones.get(source.id) if source is not None else None
    head = _rv_sha(clone.attrs.get("head")) if clone is not None else None
    if source is None or clone is None or head is None:
        return [_rv_unknown("code_commit", root), _rv_unknown("working_copy", root)]
    commit = _rv_commit(root, head, clone.attrs.get("branch"), source.last_synced_at)
    return [commit, _rv_unknown("working_copy", root)]


def _rv_commit(root: GraphEntity, sha: str, branch: Any, synced_at: datetime | None) -> RunRevision:
    label = f"{_SYNCED} · {branch}" if isinstance(branch, str) and branch.strip() else _SYNCED
    return _rv_recorded(
        "code_commit",
        root,
        sha,
        label=_rv_label(label),
        producer="source_sync",
        as_of=synced_at,
    )


# ---------------------------------------------------------------------------- CAD revision


async def _rv_cad(
    db: AsyncSession, scope: GraphReadScope, part_ids: Sequence[UUID]
) -> list[RunRevision]:
    """Each part's linked CAD node the caller sees (`subassemblies_of`, the first of the pair);
    a part with no node has no row."""
    links = await subassemblies_of(db, scope.project_id, part_ids)
    nodes = list(dict.fromkeys(node for node, _ in links.values() if node is not None))
    found = await _rv_visible(db, scope, nodes)
    return [_rv_document(found[node]) for node in nodes if node in found]


def _rv_document(node: GraphEntity) -> RunRevision:
    version = (node.attrs or {}).get("observed_microversion")
    text = single_line(version, _VALUE_CHARS) if isinstance(version, str | int) else ""
    if not text or _portable(text) != text:
        return _rv_unknown("cad_revision", node)
    return _rv_recorded("cad_revision", node, text, label=_DOCUMENT_VERSION, producer="cad_sync")


# -------------------------------------------------------------------------- config version


async def _rv_configs(
    db: AsyncSession,
    project_id: UUID,
    ids: Sequence[UUID],
    seen: Mapping[UUID, GraphEntity],
) -> list[RunRevision]:
    """Each configuration entry of the visible parts and brains, in their order."""
    if not ids:
        return []
    entries = {
        entry.configured_entity_id: entry
        for entry in await configuration_entries(db, project_id, list(ids))
    }
    return [_rv_config(entries[i], seen[i]) for i in ids if i in entries and i in seen]


def _rv_config(entry: SolusEntry, entity: GraphEntity) -> RunRevision:
    """The payload digest before any masking: a new version of the same payload compares equal."""
    stated = json.dumps(entry.payload, sort_keys=True, separators=(",", ":"), default=str)
    return _rv_recorded(
        "config_version",
        entity,
        hashlib.sha256(stated.encode()).hexdigest(),
        label=f"version {entry.config_version}",
        producer="hardware_config",
        as_of=entry.updated_at,
    )
