"""Gathers a design report from the caller's own companion, one export after another, and lays it
out (ADR-049). No model is called. Each step is a fixed tool of the bound session's inventory with
arguments built here; every answer is validated before a page sees it."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.agent.diagram.waveforms import Run
from solus_api.agent.tools.circuit_simulation import SIMULATE_CIRCUIT
from solus_api.agent.tools.shapes import ToolResult
from solus_api.agent.tools.tool import ToolException
from solus_api.agent.tools.untrusted import REDACTED
from solus_api.bridge.allowlist import BridgeToolSpec
from solus_api.bridge.registry import BridgeSession
from solus_api.bridge.service import consume_tool_document, consume_tool_image, dispatch
from solus_api.reports.drawings import DrawingError
from solus_api.reports.facts import Board, Report, RuleCheck, Schematic, Section, Text
from solus_api.reports.layout import lay_out_isolated
from solus_api.storage import ArtifactStore

logger = logging.getLogger("solus.design_reports")

LIST_PROJECTS: Final = "kicad.list_projects"
DRAWINGS: Final = "kicad.export_design_drawings"
RENDER: Final = "kicad.render_board"
CHECK_ERC: Final = "kicad.check_erc"
CHECK_DRC: Final = "kicad.check_board_drc"
_CALL_SECONDS: Final = 180.0
_VIEWS: Final = ("isometric", "top", "bottom")

NO_BENCH: Final = (
    "No simulation has been run on this design since Solus was last started. Ask SOL to simulate "
    "it, then make the report again."
)
NOT_SIMULATED: Final = (
    "The simulation did not finish. Ask SOL to simulate this design to see why, then make the "
    "report again."
)
#: How the companion says that no test bench is kept for the design.
_BENCH_NEEDED: Final = "bench is needed"
NOT_ANSWERED: Final = "The companion did not finish this step."


class ReportError(Exception):
    """The report cannot be made. `code` and `message` are Solus-authored and safe to show."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


class Design(BaseModel):
    """One KiCad project of the linked folder."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    name: Text = ""
    relative_path: Text
    modified: Text | None = None
    open_in_kicad: bool = False


class _Drawings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    absent: bool = False
    degraded: bool = False
    reason: Text | None = None
    fingerprint: Text | None = None
    facts: dict[str, Any] = {}
    missing: tuple[Text, ...] = ()


@dataclass(frozen=True, slots=True)
class Progress:
    step: int
    steps: int
    label: str


@dataclass(frozen=True, slots=True)
class Finished:
    pdf: bytes
    sheets: int
    report: Report


@dataclass(slots=True)
class Collector:
    live: BridgeSession
    sessions: async_sessionmaker[AsyncSession]
    store: ArtifactStore
    project_id: uuid.UUID
    team_id: uuid.UUID
    user_id: uuid.UUID
    ttl_seconds: int
    call_cap_bytes: int
    _specs: dict[str, BridgeToolSpec] = field(init=False)

    def __post_init__(self) -> None:
        self._specs = {spec.descriptor.name: spec for spec in self.live.inventory}

    def offers(self, tool: str) -> bool:
        return tool in self._specs

    async def _call(self, tool: str, arguments: dict[str, Any]) -> ToolResult | None:
        """The tool's result, or None when the companion does not offer it or did not finish."""
        spec = self._specs.get(tool)
        if spec is None:
            return None
        seconds = min(spec.descriptor.timeout_seconds or _CALL_SECONDS, _CALL_SECONDS)
        try:
            async with asyncio.timeout(seconds):
                return await dispatch(
                    self.live, tool, arguments, call_cap_bytes=self.call_cap_bytes
                )
        except (ToolException, TimeoutError):
            logger.info("report step %s did not finish project=%s", tool, self.project_id)
            return None

    async def designs(self, last_schematic: str | None) -> list[Design]:
        """The folder's designs: the last simulated first, then what KiCad has open, then the
        most recently changed."""
        result = await self._call(LIST_PROJECTS, {})
        value = result.value if result is not None and result.ok else None
        if value is None:
            raise ReportError("companion_failed", "Solus could not list your KiCad projects.")
        rows = value.get("result") if isinstance(value, dict) else None
        found: list[Design] = []
        hidden = False
        for row in rows if isinstance(rows, list) else ():
            try:
                design = Design.model_validate(row)
            except ValidationError:
                continue
            if REDACTED in design.relative_path:
                hidden = True
                continue
            name = PurePosixPath(design.relative_path).stem
            found.append(design.model_copy(update={"name": name}))
        if hidden and not found:
            raise ReportError(
                "unusable_path",
                "The KiCad project's folder or file name looks like a secret key, so Solus hid it. "
                "Give it a shorter name and try again.",
            )
        last = _stem(last_schematic) if last_schematic else None
        recent = sorted(found, key=lambda design: design.modified or "", reverse=True)
        return sorted(recent, key=lambda d: (_stem(d.relative_path) != last, not d.open_in_kicad))

    async def _drawings(self, project: str, drawing: str) -> tuple[_Drawings, bytes | None]:
        result = await self._call(DRAWINGS, {"project_path": project, "drawing": drawing})
        if result is None or not result.ok:
            return _Drawings(degraded=True, reason=NOT_ANSWERED), None
        try:
            answer = _Drawings.model_validate(result.value)
        except ValidationError:
            return _Drawings(degraded=True, reason="KiCad's facts could not be read."), None
        if answer.degraded:
            return answer, None
        async with self.sessions() as db:
            pdf = await consume_tool_document(
                db,
                self.store,
                spec=self._specs[DRAWINGS],
                result=result,
                project_id=self.project_id,
                team_id=self.team_id,
                user_id=self.user_id,
                ttl_seconds=self.ttl_seconds,
            )
        return answer, pdf

    async def _picture(self, project: str, view: str) -> bytes | None:
        result = await self._call(RENDER, {"project_path": project, "view": view})
        if result is None or not result.ok or not isinstance(result.value, dict):
            return None
        if result.value.get("degraded"):
            return None
        async with self.sessions() as db:
            image = await consume_tool_image(
                db,
                self.store,
                spec=self._specs[RENDER],
                result=result,
                project_id=self.project_id,
                team_id=self.team_id,
                user_id=self.user_id,
                ttl_seconds=self.ttl_seconds,
            )
        return image.data if image is not None and image.media_type == "image/png" else None

    async def _rules(self, tool: str, arguments: dict[str, Any]) -> RuleCheck | None:
        result = await self._call(tool, arguments)
        try:
            return RuleCheck.model_validate(result.value) if result and result.ok else None
        except ValidationError:
            return None

    async def _files(self, project: str, drawing: str) -> str | None:
        """The fingerprint of the saved files as they are now."""
        arguments = {"project_path": project, "drawing": drawing, "fingerprint_only": True}
        result = await self._call(DRAWINGS, arguments)
        try:
            answer = _Drawings.model_validate(result.value) if result and result.ok else None
        except ValidationError:
            return None
        return answer.fingerprint if answer else None

    async def _unchanged(self, project: str, drawing: str, drawn: _Drawings) -> None:
        """Every sheet and the board must still be what was drawn first."""
        if drawn.fingerprint is None or await self._files(project, drawing) != drawn.fingerprint:
            raise ReportError(
                "design_changed",
                "The design changed while the report was being made. Save it in KiCad and try "
                "again.",
            )

    async def _simulation(self, schematic: str, include_board: bool) -> tuple[Run | None, str]:
        """The design's last test bench, run again on the files as saved, or why there is none."""
        result = await self._call(
            SIMULATE_CIRCUIT,
            {"schematic_path": schematic, "include_board": include_board, "include_trace": True},
        )
        if result is not None and result.error and _BENCH_NEEDED in result.error.message:
            return None, NO_BENCH
        try:
            run = Run.model_validate(result.value) if result and result.ok else None
        except ValidationError:
            run = None
        return run, NOT_SIMULATED

    async def events(self, design: Design) -> AsyncIterator[Progress | Finished]:
        """Each step as it starts, then the finished PDF. Closing the iterator stops the work."""
        step = _Steps()
        yield step("Reading the schematic")
        project = design.relative_path
        schematic = str(PurePosixPath(project).with_suffix(".kicad_sch"))
        drawn, schematic_pdf = await self._drawings(project, "schematic")
        if schematic_pdf is None:
            reason = drawn.reason or NOT_ANSWERED
            raise ReportError(
                "schematic_unavailable", f"The schematic could not be drawn. {reason}"
            )
        report = Report(
            name=design.name or "Design",
            made_on=datetime.now(UTC).date(),
            schematic=_valid(Schematic, drawn.facts) or Schematic(),
            schematic_pdf=schematic_pdf,
            missing=drawn.missing,
        )
        yield step("Drawing the board")
        board, board_pdf = await self._drawings(project, "board")
        report = _with_board(report, board, board_pdf)
        yield step("Simulating the circuit")
        run, unsimulated = await self._simulation(schematic, report.has_board)
        if run is None and report.has_board and unsimulated != NO_BENCH:
            run, unsimulated = await self._simulation(schematic, include_board=False)
        why = _why(report, "simulation", run is None, unsimulated)
        report = replace(report, run=run, why=why)
        if report.has_board:
            pictures = {}
            for view in _VIEWS:
                yield step(f"Taking the {view} picture")
                png = await self._picture(project, view)
                if png is not None:
                    pictures[view] = png
            why = _why(report, "pictures", not pictures, "KiCad could not take the 3D pictures.")
            report = replace(report, pictures=pictures, why=why)
        yield step("Checking the rules")
        erc = await self._rules(CHECK_ERC, {"schematic_path": schematic})
        report = replace(report, erc=erc, why=_why(report, "erc", not _ran(erc), _unrun(erc)))
        if report.has_board:
            path = str(PurePosixPath(project).with_suffix(".kicad_pcb"))
            drc = await self._rules(CHECK_DRC, {"board_path": path})
            report = replace(report, drc=drc, why=_why(report, "drc", not _ran(drc), _unrun(drc)))
        await self._unchanged(project, "schematic", drawn)
        if board_pdf is not None:
            await self._unchanged(project, "board", board)
        yield step("Laying out the pages")
        yield await _laid_out(report)


class _Steps:
    TOTAL: Final = 8

    def __init__(self) -> None:
        self._done = 0

    def __call__(self, label: str) -> Progress:
        self._done += 1
        return Progress(self._done, self.TOTAL, label)


def _stem(path: str) -> str:
    return str(PurePosixPath(path).with_suffix(""))


def _valid[M: BaseModel](model: type[M], facts: dict[str, Any]) -> M | None:
    """The facts, or None when the companion's answer does not have their shape."""
    try:
        return model.model_validate(facts)
    except ValidationError as exc:
        logger.warning("report facts refused: %s, %d errors", model.__name__, exc.error_count())
        return None


def _why(report: Report, section: Section, failed: bool, reason: str) -> dict[Section, str]:
    return {**report.why, section: reason} if failed else report.why


def _with_board(report: Report, drawn: _Drawings, pdf: bytes | None) -> Report:
    if drawn.absent:
        return report
    board = _valid(Board, drawn.facts) if pdf is not None else None
    if board is None:
        reason = drawn.reason or "KiCad's drawing of the board could not be used."
        return replace(report, has_board=True, why={**report.why, "board": reason})
    missing = (*report.missing, *drawn.missing)
    return replace(report, has_board=True, board=board, board_pdf=pdf, missing=missing)


def _ran(check: RuleCheck | None) -> bool:
    return check is not None and check.checked


_REASONS: Final = {
    "unsupported_symbol": "This check does not support schematics with several sheets yet.",
    "cli_unavailable": "KiCad's command line tool was not found.",
}


def _unrun(check: RuleCheck | None) -> str:
    if check is None:
        return NOT_ANSWERED
    return _REASONS.get(check.reason or "", "KiCad could not run this check.")


async def _laid_out(report: Report) -> Finished:
    try:
        return Finished(*await lay_out_isolated(report), report)
    except DrawingError as exc:
        raise ReportError("drawing_refused", f"The report could not be made: {exc}.") from None


type Outcome = Literal["pass", "warning", "fail", "not_run"]


def outcomes(report: Report) -> dict[str, Outcome]:
    """Each check's result in one word, for the event: never design content."""
    found: dict[str, Outcome] = {"simulation": "not_run"}
    if report.run is not None and report.run.checks:
        states = {check.status for check in report.run.checks}
        found["simulation"] = (
            "fail" if "fail" in states else "pass" if states == {"pass"} else "warning"
        )
    for name, check in (("erc", report.erc), ("drc", report.drc)):
        if check is None or not check.checked:
            found[name] = "not_run"
        elif check.errors or check.unconnected or check.parity_violations:
            found[name] = "fail"
        else:
            found[name] = "warning" if check.warnings else "pass"
    return found
