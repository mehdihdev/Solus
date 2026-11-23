"""SOLUSDEV-326 P9-T5 — what `hardware.add_board` writes, in the caller's one transaction.

A board the person designed becomes ONE `part` named after its KiCad project, with one `mcu` brain
(unbound, or bound to an inspected device) and `attrs.design = {source_id, component_id, refdes}`,
plus one planned part per schematic-implied role hung off it by a live manual `contains` edge. A
planned part is never `same_as` a schematic component: it is not that component, it is expected
from it (`attrs.expected_from = "kicad:<refdes>"`). Only `current_a` is a `PartLimits` key; the
other design limits are notes on `attrs.design`. Everything is provenance `sol` (the device binding
`detected`). The design's own text is read through `BoardService`, so a design the caller may not
see is `No such component.` and a teammate's board is never named.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from solus_contracts.relations import EdgeEvidence, EvidenceKind
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement
from uuid6 import uuid7

from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.edges import write_edge
from solus_api.graph.read_scope import visibility_attrs
from solus_api.hardware import board_design as bd
from solus_api.hardware.boards import BoardService, Loaded, plan_of
from solus_api.hardware.config import (
    BrainIdentity,
    ConfigDraft,
    EntityHardwareConfig,
    FieldProvenance,
    PartConfig,
    PartLimits,
    PortableTransportBinding,
    ProvenanceRecord,
)
from solus_api.hardware.detect import ProposalOut
from solus_api.hardware.operations import ReviewedHardwareOperations
from solus_api.hardware.store import put_entity_config, read_entity_config
from solus_api.models import Domain, GraphEntity

ALREADY: Final = "{} is already a board in this workspace."
NOT_A_CHIP: Final = "{} is not a programmable chip, so it cannot be a board's brain."
OPERATION: Final = "board.add"
LIMIT_KEY: Final = "current_a"
_SOL: Final = FieldProvenance.SOL


@dataclass(frozen=True)
class BoardAdded:
    """What the write answers, and what follows its commit (counts for one `graph.changed`, the
    data events). A replay answers the first call's value and nothing more."""

    value: dict[str, Any]
    entities_created: int = 0
    relations_created: int = 0
    events: tuple[tuple[str, dict[str, Any]], ...] = ()
    replayed: bool = False


def _binding(device: ProposalOut) -> PortableTransportBinding:
    identity = device.identity
    if identity is None:
        raise APIError(422, "validation_error", "That device has no identity to bind.")
    return PortableTransportBinding(
        kind=identity.kind, binding=identity.binding, vid=identity.vid, pid=identity.pid
    )


def _refdes(source: str) -> str:
    return source.removeprefix("kicad:")


async def loaded_design(
    session: AsyncSession,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    visible: Sequence[Any],
    component_id: uuid.UUID,
) -> Loaded:
    try:
        return await BoardService(session, project_id, user_id, visible).load(component_id)
    except APIError as exc:
        if exc.code == "validation_error":  # `load` says "has no pin map"; a card says brain
            row = await session.scalar(
                select(GraphEntity.name).where(*visible, GraphEntity.id == component_id)
            )
            name = bd.schematic_line(row or "That component")
            raise APIError(422, "validation_error", NOT_A_CHIP.format(name)) from None
        raise


async def existing_board(
    session: AsyncSession, visible: Sequence[ColumnElement[bool]], component_id: uuid.UUID
) -> GraphEntity | None:
    """The board part of this design the caller may see."""
    found: GraphEntity | None = await session.scalar(
        select(GraphEntity)
        .where(
            *visible,
            GraphEntity.kind == kinds.PART,
            GraphEntity.attrs["design"]["component_id"].astext == str(component_id),
        )
        .order_by(GraphEntity.id)
        .limit(1)
    )
    return found


async def _new_part(
    session: AsyncSession,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    name: str,
    attrs: Mapping[str, Any],
    draft: ConfigDraft,
) -> GraphEntity:
    part = GraphEntity(
        id=uuid7(),
        project_id=project_id,
        kind=kinds.PART,
        name=name,
        domain=Domain.PROJECT,
        origin="manual",
        attrs={**visibility_attrs(in_graph=False, onboarded_by=user_id), **attrs},
    )
    session.add(part)
    await session.flush()
    config = EntityHardwareConfig.model_validate(
        {**draft.model_dump(mode="json"), "entity_id": part.id}
    )
    await put_entity_config(
        session, project_id, part, config, expected_version=0, created_by=user_id
    )
    return part


def _planned_draft(source: str, limit: Mapping[str, Any] | None) -> ConfigDraft:
    provenance = {"component": ProvenanceRecord(by=_SOL, source=source)}
    values: dict[str, float] = {}
    if limit is not None:
        values[LIMIT_KEY] = limit["value"]
        provenance[f"component.limits.values.{LIMIT_KEY}"] = ProvenanceRecord(
            by=_SOL, source=limit["source"]
        )
    return ConfigDraft(
        component=PartConfig(limits=PartLimits(values=values) if values else None),
        provenance=provenance,
    )


def _board_draft(
    source: str, device: ProposalOut | None, limit: Mapping[str, Any] | None
) -> ConfigDraft:
    draft = _planned_draft(source, limit)
    brain = BrainIdentity(kind="mcu", binding=None if device is None else _binding(device))
    provenance = {**draft.provenance, "identity": ProvenanceRecord(by=_SOL, source=source)}
    if device is not None:
        provenance["identity.0.binding"] = ProvenanceRecord(by=FieldProvenance.DETECTED)
    return draft.model_copy(update={"identity": [brain], "provenance": provenance})


def _limit_home(roles: Sequence[bd.ExpectedRole], limit: Mapping[str, Any]) -> int | None:
    """The index of the first role whose components include the limit's source refdes."""
    ref = _refdes(limit["source"])
    return next((i for i, role in enumerate(roles) if ref in role["components"]), None)


async def _bind(
    session: AsyncSession, project_id: uuid.UUID, board: GraphEntity, device: ProposalOut
) -> None:
    entry, config = await read_entity_config(session, project_id, board.id)
    if entry is None or config is None or not config.identity or config.identity[0].binding:
        raise APIError(409, "conflict", ALREADY.format(bd.schematic_line(board.name)))
    document = config.model_dump(mode="json")
    document["identity"][0]["binding"] = _binding(device).model_dump(mode="json")
    document["provenance"]["identity.0.binding"] = ProvenanceRecord(
        by=FieldProvenance.DETECTED
    ).model_dump(mode="json")
    await put_entity_config(
        session,
        project_id,
        board,
        EntityHardwareConfig.model_validate(document),
        expected_version=entry.config_version,
        created_by=None,
    )


async def _hang_off(
    session: AsyncSession,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    board: uuid.UUID,
    part: uuid.UUID,
) -> None:
    await write_edge(
        session,
        project_id=project_id,
        src_id=board,
        dst_id=part,
        relation_type="contains",
        origin="manual",
        confidence=1.0,
        evidence=[EdgeEvidence(kind=EvidenceKind.USER_CONFIRMED, ref=str(user_id))],
        created_by=user_id,
    )


async def add_board(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    visible: Sequence[ColumnElement[bool]],
    component_id: uuid.UUID,
    device: ProposalOut | None,
    key: uuid.UUID,
    candidates: int = 1,
) -> BoardAdded:
    """The board for `component_id` (an MCU the caller may see), once per `key`. A board of this
    design already there is refused, unless it is unbound and a `device` is given: then only the
    binding is added. The caller commits."""
    ops = ReviewedHardwareOperations(session, project_id, user_id)
    payload = {"component_id": str(component_id), "device_ref": device and device.device_ref}
    previous, digest = await ops.replay(key, OPERATION, payload)
    if previous is not None:
        return BoardAdded(value=dict(previous.response), replayed=True)
    found = await loaded_design(session, project_id, user_id, visible, component_id)
    roles, scoped = await plan_of(found)
    limits = [dict(x) for x in scoped]
    homes = {
        i: x
        for x in limits
        if x["quantity"] == LIMIT_KEY and (i := _limit_home(roles, x)) is not None
    }
    board_limit = next(
        (x for x in limits if x["quantity"] == LIMIT_KEY and _limit_home(roles, x) is None), None
    )
    source = f"kicad:{bd.schematic_line(found.mcu.name)}"
    existing = await existing_board(session, visible, component_id)
    created: list[GraphEntity] = []
    if existing is not None:
        if device is None:
            raise APIError(409, "conflict", ALREADY.format(found.project_name))
        await _bind(session, project_id, existing, device)
        board = existing
    else:
        notes = [x for x in limits if x["quantity"] != LIMIT_KEY]
        design = {
            "source_id": str(found.source_id),
            "component_id": str(component_id),
            "refdes": bd.schematic_line(found.mcu.name),
            "notes": notes,
        }
        board = await _new_part(
            session,
            project_id,
            user_id,
            found.project_name,
            {"design": design},
            _board_draft(source, device, board_limit),
        )
        for index, role in enumerate(roles):
            part = await _new_part(
                session,
                project_id,
                user_id,
                f"{role['role'].replace('_', ' ')} {_refdes(role['expected_from'])}"[: bd.MAX_TEXT],
                {"role": role["role"], "expected_from": role["expected_from"]},
                _planned_draft(role["expected_from"], homes.get(index)),
            )
            await _hang_off(session, project_id, user_id, board.id, part.id)
            created.append(part)
    value: dict[str, Any] = {
        "part_id": str(board.id),
        "board": found.project_name,
        "planned": [
            {"part_id": str(p.id), "role": p.attrs["role"], "name": p.name} for p in created
        ],
        "bound": device is not None,
        "in_graph": False,
        **({"device_ref": device.device_ref} if device is not None else {}),
    }
    events: list[tuple[str, dict[str, Any]]] = [
        (
            "hardware.board_added",
            {"expected_count": len(roles), "limit_count": len(limits), "bound": device is not None},
        )
    ]
    if device is not None:
        events.append(("hardware.board_matched", {"candidate_count": candidates, "matched": True}))
    ops.record(key, OPERATION, digest, value)
    return BoardAdded(
        value=value,
        entities_created=len(created) + (existing is None),
        relations_created=len(created),
        events=tuple(events),
    )
