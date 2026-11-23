"""A board the user designed, read from the graph a KiCad source built (SOLUSDEV-326 P9-T4).

The DB side of `board_design` (pure): the MCU component and its schematic neighbourhood are read
under the caller's own predicate (docs/api/hardware.md §1a), so a board a teammate keeps out of the
graph is never named. Used by `GET /hardware/boards/{part_id}` and by the two board read tools.

`firmware_check` reads an authorized firmware source, compares it to the pin map and raises
`board.firmware_mismatch` (Solus's own observation, no card: decision 4). A later check with no
mismatch on the same thing resolves it, and every check is stored on the board part as
`attrs.firmware_check`. Events carry counts only and are consent-gated by `emit_event`.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Final, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from solus_api.agent.interfaces import EdgeRead, EntityRead, GraphContext
from solus_api.checkers.attributes import CONNECTED_TO
from solus_api.checkers.interface import Severity
from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.edges import is_candidate
from solus_api.graph.findings import FindingSpec, raise_finding, resolve_system_finding
from solus_api.graph.read_scope import IN_GRAPH
from solus_api.hardware import board_design as bd
from solus_api.hardware.library import is_programmable_chip, programmable_chip_clause
from solus_api.hardware.local_sources import LocalSourceError, VerifiedHardwareSource
from solus_api.hardware.topology_proposals import _source_error
from solus_api.models import Domain, GraphEdge, GraphEntity, Project, Source, User, utcnow
from solus_api.services.events import emit_event
from solus_api.services.solus_graph import lock_project

logger = logging.getLogger("solus.hardware.boards")

RULE_ID: Final = "board.firmware_mismatch"
UNAUTHORIZED: Final = "That firmware is not an authorized source for this project."
#: Entities one board's schematic may hold (a design is read whole, never sampled).
MAX_DESIGN_ENTITIES: Final = 5000
_OPEN: Final = ("open", "acknowledged")
#: Longest the pure reading of one schematic may take before the request is answered 503.
ANALYSIS_TIMEOUT_S: Final = 5.0
TOO_SLOW: Final = "Reading this schematic took too long."
BUSY: Final = "Solus is already reading a schematic: try again in a moment."
#: Readings that may run at once, and the grace past the deadline before the request gives up on
#: a thread that has not yet noticed it.
MAX_READINGS: Final = 2
_GRACE_S: Final = 0.25
#: Analysis never touches the loop's default executor: one small pool of its own, one reading
#: per team, a team's slot held until its thread has really ended.
_READERS = ThreadPoolExecutor(max_workers=MAX_READINGS, thread_name_prefix="board-analysis")
_READING: set[uuid.UUID | None] = set()


class FirmwareSources(Protocol):
    """`LocalHardwareSources`' read, as the check uses it."""

    def read_source(
        self, project_id: uuid.UUID, account_id: uuid.UUID, source_ref: str
    ) -> VerifiedHardwareSource: ...


@dataclass(frozen=True)
class Loaded:
    """One MCU component with the schematic it sits in (its source's components and nets)."""

    mcu: EntityRead
    graph: GraphContext
    source_id: uuid.UUID | None
    source_name: str | None
    team_id: uuid.UUID | None = None

    @property
    def project_name(self) -> str:
        return kicad_project_name(self.source_name)

    @property
    def source_label(self) -> str:
        return f"kicad:{bd.schematic_line(self.source_name or 'schematic')}"


def kicad_project_name(source_name: str | None) -> str:
    """The KiCad project's name: the source's name without a file extension."""
    stem = PurePosixPath(source_name or "").stem
    return bd.schematic_line(stem or "board")


def _no_such(what: str) -> APIError:
    return APIError(404, "not_found", f"No such {what}.")


def refuse_if_busy(team_id: uuid.UUID | None) -> None:
    """429 at once when this team, or Solus as a whole, is already reading a schematic."""
    if team_id in _READING or len(_READING) >= MAX_READINGS:
        raise APIError(429, "rate_limited", BUSY)


async def _within_limits[T](work: Callable[[float], T], team_id: uuid.UUID | None) -> T:
    """Run the pure reading on the bounded analysis pool, given its deadline; refused in words
    when too big, too slow, or when this team (or Solus as a whole) is already reading one.
    ponytail: the 429 is immediate, never a queue; the thread stops itself at the deadline."""
    refuse_if_busy(team_id)
    _READING.add(team_id)
    deadline = time.monotonic() + ANALYSIS_TIMEOUT_S
    try:
        running = _READERS.submit(work, deadline)
    except BaseException:
        _READING.discard(team_id)
        raise
    running.add_done_callback(lambda _: _READING.discard(team_id))
    try:
        return await asyncio.wait_for(asyncio.wrap_future(running), ANALYSIS_TIMEOUT_S + _GRACE_S)
    except bd.DesignTooLarge:
        raise APIError(422, "validation_error", bd.TOO_LARGE) from None
    except (TimeoutError, bd.AnalysisTimeout):
        raise APIError(503, "unavailable", TOO_SLOW) from None


def _board_plan(
    found: Loaded, deadline: float
) -> tuple[list[bd.ExpectedRole], list[bd.DesignLimit]]:
    d = bd.analyse(found.graph, deadline)
    return bd.expected_roles(d, found.mcu), bd.design_limits(d, found.mcu)


async def plan_of(found: Loaded) -> tuple[list[bd.ExpectedRole], list[bd.DesignLimit]]:
    """The parts and limits the chip's own board implies, the design read once."""
    return await _within_limits(lambda deadline: _board_plan(found, deadline), found.team_id)


def _kept_out(*attrs: Mapping[str, Any]) -> bool:
    return any(a.get(IN_GRAPH) is False for a in attrs)


_FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")


def _label(source: VerifiedHardwareSource) -> str:
    """What a finding names: the file's base name when it is a plain token, else the opaque ref."""
    return source.name if _FILE_NAME.fullmatch(source.name) else source.source_ref


def _parse_firmware(source: VerifiedHardwareSource) -> list[Any]:
    try:
        from livebench.recognition.firmware import extract_firmware_bytes

        return list(
            extract_firmware_bytes(source.content, suffix=source.suffix, source_ref=_label(source))
        )
    except ImportError:
        raise APIError(
            503, "source_unavailable", "The local extraction parser is unavailable."
        ) from None
    except ValueError:
        raise APIError(
            422,
            "validation_error",
            "The selected file is invalid or unsupported for this extraction.",
        ) from None


class BoardService:
    """Reads and the firmware check for the boards one member may see. `visible` is the reader's
    own predicate (`scope.entity_predicate()` plus `deleted_at IS NULL`)."""

    def __init__(
        self,
        session: AsyncSession,
        project_id: uuid.UUID,
        user_id: uuid.UUID,
        visible: Sequence[ColumnElement[bool]],
    ) -> None:
        self.session, self.project_id, self.user_id, self.visible = (
            session,
            project_id,
            user_id,
            tuple(visible),
        )

    # ------------------------------------------------------------------ loading

    async def _component(self, component_id: uuid.UUID) -> GraphEntity:
        row = await self.session.scalar(
            select(GraphEntity).where(
                *self.visible, GraphEntity.id == component_id, GraphEntity.kind == kinds.COMPONENT
            )
        )
        if row is None:
            raise _no_such("component")
        return row

    async def load(self, component_id: uuid.UUID) -> Loaded:
        """The MCU component and its schematic. 404 `No such component.` when the caller may not
        see it; a component that is not a programmable chip is refused in words."""
        row = await self._component(component_id)
        if not is_programmable_chip(row.attrs):
            raise APIError(
                422,
                "validation_error",
                f"{bd.schematic_line(row.name)} is not a programmable chip, so it has no pin map.",
            )
        team = await self.session.scalar(
            select(Project.team_id).where(Project.id == self.project_id)
        )
        refuse_if_busy(team)  # before the design is loaded, not after
        parts = list(
            await self.session.scalars(
                select(GraphEntity)
                .where(
                    *self.visible,
                    GraphEntity.source_id.is_not_distinct_from(row.source_id),
                    GraphEntity.kind.in_((kinds.COMPONENT, kinds.NET)),
                )
                .order_by(GraphEntity.name, GraphEntity.id)
                .limit(MAX_DESIGN_ENTITIES + 1)
            )
        )
        if len(parts) > MAX_DESIGN_ENTITIES:  # refused, never read cut short
            raise APIError(422, "validation_error", bd.TOO_LARGE)
        ids = {p.id for p in parts}
        found = await self.session.scalars(
            select(GraphEdge)
            .where(
                GraphEdge.project_id == self.project_id,
                GraphEdge.src_id.in_(ids),
                GraphEdge.dst_id.in_(ids),
                GraphEdge.relation_type == CONNECTED_TO,
                GraphEdge.deleted_at.is_(None),
            )
            .limit(bd.MAX_DESIGN_EDGES + 1)
        )
        edges = list(found)
        if len(edges) > bd.MAX_DESIGN_EDGES:
            raise APIError(422, "validation_error", bd.TOO_LARGE)
        graph = GraphContext(
            entities=[EntityRead.model_validate(p) for p in parts],
            edges=[EdgeRead.model_validate(e) for e in edges if not is_candidate(e)],
        )
        name = (
            await self.session.scalar(select(Source.name).where(Source.id == row.source_id))
            if row.source_id
            else None
        )
        return Loaded(EntityRead.model_validate(row), graph, row.source_id, name, team)

    # ------------------------------------------------------------------ the pin map

    @staticmethod
    def _summarise(found: Loaded, deadline: float) -> dict[str, Any]:
        d = bd.analyse(found.graph, deadline)
        counts = bd.design_counts(found.graph)
        return {
            "component_id": str(found.mcu.id),
            "refdes": bd.schematic_line(found.mcu.name),
            "board": {
                "name": found.project_name,
                "source": found.source_label,
                "components": counts["components"],
                "nets": counts["nets"],
            },
            "why": bd.why(found.mcu),
            "pins": bd.pin_map(found.mcu, d),
            "expected": _planned_roles(bd.expected_roles(d, found.mcu)),
            "limits": [dict(x) for x in bd.design_limits(d, found.mcu)],
        }

    async def summary(self, found: Loaded) -> dict[str, Any]:
        """One board as `hardware.board_pin_map` answers it."""
        return await _within_limits(
            lambda deadline: self._summarise(found, deadline), found.team_id
        )

    async def pin_map(self, component_id: uuid.UUID | None) -> dict[str, Any]:
        """The named MCU's board, or every MCU the caller may read (at most `MAX_MCUS`)."""
        if component_id is not None:
            return {"boards": [await self.summary(await self.load(component_id))], "more": 0}
        chips = list(
            await self.session.scalars(
                select(GraphEntity.id)
                .where(
                    *self.visible,
                    GraphEntity.kind == kinds.COMPONENT,
                    programmable_chip_clause(GraphEntity.attrs),
                )
                .order_by(GraphEntity.name, GraphEntity.id)
                .limit(bd.MAX_MCUS + 1)
            )
        )
        boards = [await self.summary(await self.load(chip)) for chip in chips[: bd.MAX_MCUS]]
        return {"boards": boards, "more": max(0, len(chips) - bd.MAX_MCUS)}

    # ------------------------------------------------------------------ the board panel

    async def board(self, part_id: uuid.UUID, present: Collection[str] = ()) -> dict[str, Any]:
        """B4's data for one board part; a part the caller cannot see or without a design is
        `No such board.` (the same words, so nothing leaks)."""
        part = await self.session.scalar(
            select(GraphEntity).where(
                *self.visible, GraphEntity.id == part_id, GraphEntity.kind == kinds.PART
            )
        )
        design = part.attrs.get("design") if part is not None else None
        if part is None or not isinstance(design, Mapping):
            raise _no_such("board")
        found = await self._design_of(design)
        sections = (
            await _within_limits(lambda deadline: _drawn(found, deadline), found.team_id)
            if found
            else {}
        )
        return {
            "board": self._board_head(part, found),
            "why": bd.why(found.mcu) if found else None,
            "pins": sections.get("pins"),
            "expected": sections.get("expected"),
            "limits": sections.get("limits"),
            "firmware_check": _stored_check(part.attrs.get("firmware_check")),
            "hardware": await self._hardware(part, present),
        }

    async def _design_of(self, design: Mapping[str, Any]) -> Loaded | None:
        try:
            return await self.load(uuid.UUID(str(design.get("component_id"))))
        except (APIError, ValueError):
            return None  # the schematic changed or is not theirs: the sections are not drawn

    @staticmethod
    def _board_head(part: GraphEntity, found: Loaded | None) -> dict[str, Any]:
        counts = bd.design_counts(found.graph) if found else {"components": 0, "nets": 0}
        return {
            "part_id": str(part.id),
            "name": bd.schematic_line(part.name),
            "source": found.source_label if found else "kicad:schematic",
            **counts,
        }

    async def _hardware(self, part: GraphEntity, present: Collection[str]) -> dict[str, Any]:
        from solus_api.hardware.store import read_entity_config

        try:
            _, config = await read_entity_config(self.session, self.project_id, part.id)
        except APIError:
            config = None
        refs = [b.device_ref for b in config.identity if b.device_ref] if config else []
        if not refs:
            return {"state": "not_seen"}
        return {"state": "connected" if refs[0] in present else "last_seen", "device_ref": refs[0]}

    # ------------------------------------------------------------------ the firmware check

    async def firmware_check(
        self, component_id: uuid.UUID, source_ref: str, sources: FirmwareSources
    ) -> dict[str, Any]:
        """Firmware from an authorized source against the pin map: `{checked, mismatches,
        unknown}`. Each mismatch raises one finding (a repeat counts, never duplicates); a check
        with none resolves the open finding on the same thing."""
        found = await self.load(component_id)
        try:
            source = await asyncio.to_thread(
                sources.read_source, self.project_id, self.user_id, source_ref
            )
        except LocalSourceError as error:
            if error.code in ("not_found", "invalid"):
                raise APIError(404, "not_found", UNAUTHORIZED) from None
            raise _source_error(error) from None
        facts = await asyncio.to_thread(_parse_firmware, source)
        check, covered = await _within_limits(
            lambda deadline: _firmware_compare(found, facts, deadline), found.team_id
        )
        await self._record(found, check, covered)
        return check

    async def _record(
        self, found: Loaded, check: Mapping[str, Any], covered: set[tuple[Any, ...]]
    ) -> None:
        await lock_project(self.session, self.project_id)
        seen = self._seen_by_all(found, check)
        if seen:  # a hidden design raises no project-wide finding
            raised = [await self._raise(found, m) for m in check["mismatches"]]
            await self._resolve_clean(found.mcu.id, covered, {r.canonical_key for r in raised})
        await self._store(found.mcu.id, check, seen)
        await self._emit(check)
        await self.session.commit()

    @staticmethod
    def _seen_by_all(found: Loaded, check: Mapping[str, Any]) -> bool:
        """A project-wide finding needs the whole loaded design in the graph: one entity kept
        out (the chip, an amplifier, a net) and the finding would speak of what a teammate
        cannot see."""
        return not _kept_out(found.mcu.attrs, *(e.attrs for e in found.graph.entities))

    async def _raise(self, found: Loaded, mismatch: Mapping[str, Any]) -> GraphEntity:
        net = next(
            (
                e.id
                for e in found.graph.entities
                if e.kind == kinds.NET and bd.schematic_line(e.name) == mismatch["net"]
            ),
            None,
        )
        spec = FindingSpec(
            rule_id=RULE_ID,
            severity=Severity.WARNING,
            source="sol",
            headline=_mismatch_words(mismatch),
            subjects=[found.mcu.id, *([net] if net else [])],
            evidence=dict(mismatch),
            domain=Domain.ELECTRICAL,
            bucket=str(mismatch["code"])[:128],
        )
        return await raise_finding(self.session, self.project_id, spec)

    async def _resolve_clean(
        self, mcu_id: uuid.UUID, covered: set[tuple[Any, ...]], current: set[str | None]
    ) -> None:
        """Resolve an open finding whose (kind, net, file) this check covered and did not raise
        again: the same net in the same file now agrees, or states another value (that one is
        its own finding)."""
        open_findings = await self.session.scalars(
            select(GraphEntity).where(
                GraphEntity.project_id == self.project_id,
                GraphEntity.kind == kinds.FINDING,
                GraphEntity.deleted_at.is_(None),
                GraphEntity.attrs["rule_id"].astext == RULE_ID,
                GraphEntity.attrs["status"].astext.in_(_OPEN),
                GraphEntity.attrs["subjects"].contains([str(mcu_id)]),
            )
        )
        for finding in list(open_findings):
            said = finding.attrs.get("evidence") or {}
            if finding.canonical_key in current:
                continue
            if (said.get("kind"), said.get("net"), said.get("file")) in covered:
                await resolve_system_finding(
                    self.session,
                    self.project_id,
                    finding.id,
                    reason="A later firmware check found no mismatch.",
                )

    async def _store(self, mcu_id: uuid.UUID, check: Mapping[str, Any], seen: bool) -> None:
        from solus_api.hardware.board_writes import existing_board

        part = await existing_board(self.session, self.visible, mcu_id)
        if part is None:
            return
        if not seen and not _kept_out(part.attrs):
            # a hidden design's details never land where a teammate's board panel reads them
            check = {**check, "mismatches": []}
        part.attrs = {
            **part.attrs,
            "firmware_check": {
                "checked_at": utcnow().isoformat(),
                "checked": len(check["checked"]),
                "mismatches": list(check["mismatches"]),
                "unknown": len(check["unknown"]),
            },
        }
        part.version += 1

    async def _emit(self, check: Mapping[str, Any]) -> None:
        user = await self.session.get(User, self.user_id)
        project = await self.session.get(Project, self.project_id)
        if user is None or project is None:
            return
        emit_event(
            self.session,
            user=user,
            event_type="hardware.firmware_checked",
            team_id=project.team_id,
            project_id=self.project_id,
            payload={
                "checked_count": len(check["checked"]),
                "mismatch_count": len(check["mismatches"]),
                "unknown_count": len(check["unknown"]),
            },
        )


def _planned_roles(roles: Iterable[bd.ExpectedRole]) -> list[dict[str, Any]]:
    return [{"role": r["role"], "components": r["components"]} for r in roles]


def _drawn(found: Loaded, deadline: float) -> dict[str, Any]:
    """B4's drawn sections of one design (an empty one is `None`), the design read once."""
    d = bd.analyse(found.graph, deadline)
    sections = {
        "pins": bd.pin_map(found.mcu, d),
        "expected": _planned_roles(bd.expected_roles(d, found.mcu)),
        "limits": bd.design_limits(d, found.mcu),
    }
    return {key: value or None for key, value in sections.items()}


def _firmware_compare(
    found: Loaded, facts: list[Any], deadline: float
) -> tuple[dict[str, Any], set[tuple[Any, ...]]]:
    """The check, and the (kind, net, file) of every fact it compared, agreeing or not."""
    d = bd.analyse(found.graph, deadline)
    compared = bd.compare_firmware(bd.pin_map(found.mcu, d), facts, d)
    covered = {(row["kind"], row["net"], row["file"]) for row in compared["checked"]}
    return dict(compared), covered


def _mismatch_words(mismatch: Mapping[str, Any]) -> str:
    where = f" on {mismatch['net']}" if mismatch["net"] else ""
    return (
        f"Firmware {mismatch['kind']} {mismatch['code']} does not match the schematic's "
        f"{mismatch['schematic']}{where} (line {mismatch['line']})."
    )


def _stored_check(stored: object) -> dict[str, Any] | None:
    if not isinstance(stored, Mapping):
        return None
    return {key: stored.get(key) for key in ("checked_at", "checked", "mismatches", "unknown")}


async def present_device_refs(local: Any) -> frozenset[str]:
    """Device refs plugged into this computer now; empty with no local runner. Opens no port."""
    if local is None:
        return frozenset()
    from solus_api.hardware.detect import detected_devices_wire

    try:
        raw = await asyncio.to_thread(local.detect_devices)
        wire = detected_devices_wire(raw)
    except Exception:  # noqa: BLE001 - an unreadable list never stops the panel answering
        logger.warning("could not list the devices on this computer", exc_info=True)
        return frozenset()
    return frozenset(str(d["device_ref"]) for d in wire if d.get("device_ref"))


__all__ = [
    "RULE_ID",
    "UNAUTHORIZED",
    "BoardService",
    "FirmwareSources",
    "Loaded",
    "kicad_project_name",
    "plan_of",
    "present_device_refs",
]
