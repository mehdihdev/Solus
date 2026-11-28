"""SOLUSDEV-330 P1-16 — SOL's `bench.set_baseline` card (docs/api/bench-tools.md §8).

One gated tool over the baseline service (`livebench/runs/baseline_setting.py`): it makes one
recorded session the reference for its robot or part and keeps its measured bands on the parts.
A measured band never outranks a datasheet or config limit (docs/api/findings.md §5).

It is a static card (`requires_confirmation`, a complete preview), resumes SOL after any decision
on it, and is never an owned routine: Build never runs it on its own, and a Guide turn refuses it
in the mode layer. A call parks and writes nothing. `stored_args` plans the baseline as the member
and stamps beside the model's arguments what the card shows (`shown`: the plan's fingerprint, the
names of the run, of its subject and of the baseline it replaces, and every row). The preview and
the approved run plan again and refuse once that no longer holds, so what is written is what the
card listed: one row per part and channel, at most 32 channels a part (the plan's own cap), and
never more rows than one card shows.

Every entry point reads through `_as_member`: the tool's own database session with the member's
read scope bound. An unbound scope hides nothing, so a path that skipped it would plan a run of
hardware a teammate keeps out of the graph (docs/api/hardware.md §1a) and put its names on a card.
A replaced baseline the member cannot read is still unmarked (one baseline a subject) and is
never named: the card says `an earlier session`, and the answer counts it without its id. The
answer is the member's summary of the run.

Part names, channel names, units and run names are data. A preview that must be complete keeps
its line breaks at the gate, and a unit is device input, so each text is made one printable line
here, before it is stored; on the card every name sits in its own chip.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, ClassVar, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.agent.cards import chip, fitted, single_line
from solus_api.agent.confirmations import _MAX_PREVIEW_ROWS, _complete_preview
from solus_api.agent.preview_refusal import PreviewRefusal
from solus_api.agent.tools.bench_run_tools import _UUID, _UUIDS, _run_row
from solus_api.agent.tools.bench_tool_types import SET_BASELINE
from solus_api.agent.tools.hardware_card_words import _counted
from solus_api.agent.tools.hardware_cards import CHANGED
from solus_api.agent.tools.hardware_onboarding import _HardwareRead, _tool_refusal
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.contracts.action_gate import Card
from solus_api.core.errors import APIError
from solus_api.graph.live import graph_changed_frame
from solus_api.graph.read_scope import bind_scope
from solus_api.livebench.bench_subject_types import BenchDeps
from solus_api.livebench.findings.measured_bands import MeasuredBand
from solus_api.livebench.runs import run_visibility, store
from solus_api.livebench.runs.baseline_setting import (
    BaselinePlan,
    apply_baseline,
    baseline_fingerprint,
    plan_baseline,
)
from solus_api.livebench.runs.run_signal_reader import RecordedRunReader, segment_fetcher
from solus_api.models import GraphEntity, Project, User, utcnow
from solus_api.services.physical_robots import GraphChangeCounts
from solus_api.storage import ArtifactStore

if TYPE_CHECKING:
    from solus_api.graph.live import LiveHub

logger = logging.getLogger("solus.agent.tools.bench_baseline_card")

CONSENT: Final = "Make the shown session the baseline and keep its measured bands"
NO_BAND: Final = "no band"
NEEDS_CARD: Final = "This runs only once the person approves its card."
PROJECT_GONE: Final = "This project is no longer available."
#: Rows one card shows: every band is a row, and a card lists all it writes or is not parked.
MAX_ROWS: Final = _MAX_PREVIEW_ROWS
_RUN: Final = 120
_SUBJECT: Final = 80
_PART: Final = 64
_CHANNEL: Final = 128
_UNIT: Final = 32
_LABEL: Final = 200
_VALUE: Final = 500
_MESSAGE: Final = 300
#: The replaced baselines one card names, each a preview row; more is refused. One baseline a
#: subject is the service's own rule, so more than one is a record written by hand.
_MAX_REPLACED: Final = 8
_EARLIER: Final = "an earlier session"
_REPLACED: Final = "replaced baseline"
_LINE: Final = {"type": "string", "minLength": 1, "maxLength": _VALUE}
#: What `stored_args` stamps: never the model's to send (the model schema admits no `shown`).
_SHOWN: Final = {
    "type": "object",
    "properties": {
        "fingerprint": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "run": {"type": "string", "minLength": 1, "maxLength": _RUN},
        "subject": {"type": "string", "minLength": 1, "maxLength": _SUBJECT},
        "replaces": {
            "type": "array",
            "items": {"type": "string", "minLength": 1, "maxLength": _RUN},
            "maxItems": _MAX_REPLACED,
        },
        "rows": {
            "type": "array",
            "minItems": 1,
            "maxItems": MAX_ROWS,
            "items": {
                "type": "object",
                "properties": {
                    "label": {"type": "string", "minLength": 1, "maxLength": _LABEL},
                    "before": _LINE,
                    "after": _LINE,
                },
                "required": ["label", "before", "after"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["fingerprint", "run", "subject", "replaces", "rows"],
    "additionalProperties": False,
}


#: How a run named as its subject is named instead: by when it started, in UTC (L2).
_DATED: Final = re.compile(r"The session of \d{1,2} [A-Z][a-z]{2} \d{4}, \d{2}:\d{2} UTC")


def shown_run_name(name: str, subject: str, started_at: datetime) -> str:
    """The run as the card names it: its own name, unless that is its subject's (a run's
    default name is its robot's) or reads like the dated phrase itself; then "The session of
    25 Nov 2026, 11:02 UTC", its start in UTC. The card shows only that phrase unquoted, so it
    is always the run's true start, never a name a model chose."""
    if name.casefold() != subject.casefold() and not _DATED.fullmatch(name):
        return name
    at = started_at.astimezone(UTC)
    return f"The session of {at.day} {at:%b %Y, %H:%M} UTC"


def _measured_text(band: MeasuredBand) -> str:
    """One band as a row states it: `lo to hi unit, rate Hz, n samples`, on one line. The unit
    is device input; the rate is left out when the samples spanned no time."""
    unit = single_line(band.unit or "", _UNIT)
    span = f"{band.lo:.6g} to {band.hi:.6g}" + (f" {unit}" if unit else "")
    rate = [] if band.hz is None else [f"{band.hz:.6g} Hz"]
    return single_line(", ".join([span, *rate, f"{band.n} samples"]), _VALUE)


def _measured_rows(plan: BaselinePlan) -> list[dict[str, Any]]:
    """One complete preview row per part and channel the plan writes, in the plan's order: the
    band the part holds now, or `no band`, then the band it gets. Each text one printable line."""
    return [
        {
            "label": single_line(
                f"{single_line(part.name, _PART) or '-'} · {single_line(channel, _CHANNEL) or '-'}",
                _LABEL,
            ),
            "before": _measured_text(part.before[channel]) if channel in part.before else NO_BAND,
            "after": _measured_text(band),
        }
        for part in plan.parts
        for channel, band in part.bands.items()
    ]


def _replaced_rows(names: Sequence[str]) -> list[dict[str, Any]]:
    """One complete preview row per baseline the plan unmarks, after the bands: the card names
    every one (decision 19), never `and N more`."""
    return [
        {
            "label": single_line(f"{_REPLACED} · {name}", _LABEL),
            "before": "baseline",
            "after": "not baseline",
        }
        for name in names
    ]


class SetBaseline(_HardwareRead):
    """`bench.set_baseline`, as the member, behind an offer card (the module docstring)."""

    name = SET_BASELINE
    description = (
        "Make one recorded session (run_id, from bench.list_runs) the reference for its robot "
        "or part and keep its measured bands: per channel, the range its values stayed in and "
        "the rate it streamed at. Later sessions are then judged against those bands. part_ids "
        "keeps the bands of only some of the session's parts. A measured band never outranks a "
        "datasheet or config limit, so it only says what was normal where no limit is stated. "
        "Parks a card that lists every band; nothing is written until the person approves it."
    )
    params: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {"run_id": _UUID, "part_ids": _UUIDS},
        "required": ["run_id"],
        "additionalProperties": False,
    }
    #: A PARKED call's arguments: the model's, plus what the card showed.
    stored_params: ClassVar[dict[str, Any]] = {
        **params,
        "properties": {**params["properties"], "shown": _SHOWN},
        "required": ["run_id", "shown"],
    }
    requires_complete_preview: ClassVar[bool] = True
    card_resumes: ClassVar[bool] = True

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        project_id: uuid.UUID,
        user_id: uuid.UUID,
        deps: BenchDeps,
        artifacts: ArtifactStore,
        hub: LiveHub,
    ) -> None:
        super().__init__(sessions, project_id, user_id, None)  # it needs no local runner
        self.deps, self.artifacts, self.hub = deps, artifacts, hub
        self._descriptor = self._descriptor.model_copy(
            update={"requires_confirmation": True, "consent_summary": CONSENT}
        )

    def reader_for(self, session: AsyncSession, record: GraphEntity) -> RecordedRunReader:
        """The run reader of one plan of `record`'s run, over the session in hand, as the member."""
        ttl = int(self.deps.settings.artifact_ttl_seconds)
        fetch = segment_fetcher(
            session, self.artifacts, record, user_id=self.user_id, ttl_seconds=ttl
        )
        return RecordedRunReader(fetch)

    def working(self, args: dict[str, Any]) -> str:
        return "Preparing the baseline to approve"

    @asynccontextmanager
    async def _as_member(self) -> AsyncIterator[AsyncSession]:
        """The tool's own database session, with the member's read scope bound for the block."""
        async with self.sessions() as session:
            with bind_scope(self.scope()):
                yield session

    async def stored_args(self, args: dict[str, Any]) -> dict[str, Any]:
        """What the card and the approval read: the model's arguments with `shown`, planned now
        as the member. A refusal parks nothing; neither does a plan one card cannot list."""
        try:
            shown = await self._read(args)
        except APIError as exc:
            raise _tool_refusal(exc) from None
        rows = len(shown["rows"])
        if rows > MAX_ROWS:
            raise ToolException(
                f"This baseline needs {rows} rows (its measured bands and the baselines it "
                f"replaces) and one card shows {MAX_ROWS}: choose fewer parts (part_ids) and "
                "set it in steps.",
                code=ToolErrorCode.INVALID_ARGS,
            )
        return {**args, "shown": shown}

    async def preview(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        """The card's rows from the stored arguments, once what they show still holds."""
        try:
            shown = await self._read(args)
        except APIError as exc:
            line = single_line(exc.message, _MESSAGE).rstrip(".")
            raise PreviewRefusal(f"{line}. Nothing was applied.") from None
        if shown != args.get("shown"):
            raise PreviewRefusal(CHANGED)
        rows = list(shown["rows"])
        if not _complete_preview(rows):
            raise PreviewRefusal("This baseline does not fit on one card. Nothing was parked.")
        return rows

    def card(self, stored: dict[str, Any]) -> Card:
        shown = stored["shown"]
        subject = chip(shown["subject"], 60)
        # a run named as its subject is stored by its start time (`shown_run_name`), unquoted
        run = shown["run"] if _DATED.fullmatch(shown["run"]) else chip(shown["run"], 60)
        bands = _counted(len(shown["rows"]) - len(shown["replaces"]), "measured band")
        return Card(
            **fitted(
                {
                    "kind": "offer",
                    "title": "Make this session the baseline",
                    "body": (
                        f"{run} becomes the baseline of {subject}, with {bands}."
                        f"{self._replacing(shown['replaces'])}"
                    ),
                    "more": (
                        "A measured band is the range a channel stayed in during this session. "
                        "Later sessions are judged against it only where no datasheet or "
                        "config limit is stated."
                    ),
                    "primary": "Set baseline",
                    "secondary": "Not now",
                    "receipt": f"{run} is the baseline of {subject}",
                }
            )
        )

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        """Only ever the approved card's stored call: the confirmation flow runs it. It plans
        again as the member and writes only what the card showed."""
        if "shown" not in args:
            raise ToolException(NEEDS_CARD, code=ToolErrorCode.UNAUTHORIZED)
        async with self._as_member() as session:
            try:
                plan, shown = await self._showing(session, args)
                if shown != args["shown"]:
                    logger.info(
                        "baseline card is stale project=%s run=%s", self.project_id, plan.run.id
                    )
                    raise ToolException(CHANGED, code=ToolErrorCode.UNAVAILABLE)
                written = await self._apply(session, plan)
                answer = await self._answer(session, plan)
            except APIError as exc:
                raise _tool_refusal(exc) from None
            await session.commit()
        await self._publish(written)
        return answer

    async def _answer(self, session: AsyncSession, plan: BaselinePlan) -> dict[str, Any]:
        """What the approved call answers, read as the member: their summary of the run (a part
        hidden from them is not counted, `summary_without_hidden`), the bands written, and the
        baselines it replaced. A replaced run the member cannot read is unmarked all the same
        (one baseline a subject) and never named: `replaced` holds the ids they may read,
        `replaced_hidden` counts the others."""
        hidden = await self.scope().hidden_ids(session)
        marked = plan.run.model_copy(update={"baseline": True})
        read = await self._replaced_read(session, plan.replaces)
        seen = [str(run_id) for run_id, name in read if name is not None]
        return {
            **_run_row(run_visibility.summary_without_hidden(marked, hidden)),
            "parts": len(plan.parts),
            "bands": sum(len(part.bands) for part in plan.parts),
            "replaced": seen,
            "replaced_hidden": len(read) - len(seen),
        }

    async def _read(self, args: Mapping[str, Any]) -> dict[str, Any]:
        async with self._as_member() as session:
            return (await self._showing(session, args))[1]

    async def _showing(
        self, session: AsyncSession, args: Mapping[str, Any]
    ) -> tuple[BaselinePlan, dict[str, Any]]:
        """The baseline planned now and what its card shows, read as the member (the caller
        binds the scope; an `APIError` refuses)."""
        named = args.get("part_ids")
        run_id = uuid.UUID(str(args["run_id"]))
        plan = await plan_baseline(
            session,
            self.reader_for(session, await store.record(session, self.project_id, run_id)),
            self.artifacts,
            self.project_id,
            self.user_id,
            run_id,
            None if named is None else [uuid.UUID(str(part)) for part in named],
            ttl_seconds=int(self.deps.settings.artifact_ttl_seconds),
        )
        if len(plan.replaces) > _MAX_REPLACED:
            raise APIError(
                422,
                "validation_error",
                f"This session would replace {len(plan.replaces)} baselines and one card names "
                f"at most {_MAX_REPLACED}.",
            )
        read = await self._replaced_read(session, plan.replaces)
        replaced = [name or _EARLIER for _, name in read]
        subject = await self._subject_name(session, plan)
        run = single_line(plan.run.name, _RUN) or "this session"
        shown = {
            "fingerprint": baseline_fingerprint(plan),
            "run": shown_run_name(run, subject, plan.run.started_at),
            "subject": subject,
            "replaces": replaced,
            "rows": [*_measured_rows(plan), *_replaced_rows(replaced)],
        }
        return plan, shown

    async def _subject_name(self, session: AsyncSession, plan: BaselinePlan) -> str:
        """What the run is of, as the member may read it: its robot's or its lone part's name;
        a run of picked parts across roots by their count."""
        root = store.run_subject(plan.run).root_id
        if root is None:
            return _counted(len(plan.parts), "part")
        name = await session.scalar(
            select(GraphEntity.name).where(*self.visible(), GraphEntity.id == root)
        )
        return single_line(name or "", _SUBJECT) or "its hardware"

    async def _replaced_read(
        self, session: AsyncSession, run_ids: Sequence[uuid.UUID]
    ) -> list[tuple[uuid.UUID, str | None]]:
        """Each baseline the plan unmarks with its name as the member may read it (at most
        `_MAX_REPLACED`: `_showing` refuses more). None for a run that is not theirs to read:
        the card calls it `an earlier session` and the answer never carries its id.

        ponytail: one read a run; a subject has one baseline, so this is one read."""
        read: list[tuple[uuid.UUID, str | None]] = []
        for run_id in run_ids:
            try:
                held = store.summary(await store.record(session, self.project_id, run_id))
            except APIError:
                read.append((run_id, None))
                continue
            read.append((run_id, single_line(held.name, _RUN) or _EARLIER))
        return read

    def _replacing(self, replaced: Sequence[str]) -> str:
        """The body's last sentence: the baselines this one takes the place of, one or two each
        in a chip, more by their count; every one is also a preview row."""
        if not replaced:
            return " There is no baseline yet to replace."
        if len(replaced) > 2:
            return f" It replaces {len(replaced)} earlier baselines, each listed below."
        return f" It replaces {', '.join(chip(name, 60) for name in replaced)}."

    async def _apply(self, session: AsyncSession, plan: BaselinePlan) -> int:
        """Write the plan as the member (the service takes the project lock and reads the run
        and its parts again); how many parts changed. The caller commits."""
        user = await session.get(User, self.user_id)
        project = await session.get(Project, self.project_id)
        if user is None or project is None:
            raise ToolException(PROJECT_GONE, code=ToolErrorCode.NOT_FOUND)
        return await apply_baseline(session, self.project_id, user, project.team_id, plan)

    async def _publish(self, updated: int) -> None:
        """One `graph.changed` for the parts the baseline wrote, after the commit, in its own
        guard: a failed fan-out never undoes the change."""
        if not updated:
            return
        frame = graph_changed_frame(
            project_id=self.project_id,
            source_id=None,
            sync_id=None,
            counts=GraphChangeCounts(entities_updated=updated),
            at=utcnow().isoformat(),
        )
        try:
            await self.hub.publish(self.project_id, frame)
        except Exception:  # noqa: BLE001 — the baseline is committed; fan-out never undoes it
            logger.exception(
                "graph fan-out failed project=%s (the baseline stands)", self.project_id
            )


def register_bench_baseline_card(
    registry: ToolRegistry,
    sessions: async_sessionmaker[AsyncSession],
    project_id: uuid.UUID,
    *,
    user_id: uuid.UUID,
    deps: BenchDeps,
) -> None:
    """The baseline card, as `user_id` in `project_id`. Nothing without the live hub to publish
    through and the artifact store the recordings are read from."""
    if deps.hub is None or deps.artifacts is None:
        return
    registry.register(SetBaseline(sessions, project_id, user_id, deps, deps.artifacts, deps.hub))


__all__ = ["CONSENT", "MAX_ROWS", "NO_BAND", "SetBaseline", "register_bench_baseline_card"]
