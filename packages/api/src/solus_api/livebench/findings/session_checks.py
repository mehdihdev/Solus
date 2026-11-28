"""SOLUSDEV-330 P1-07 — the session check ledger: what the window evaluator could and could not
check for each part of one session, as `GET /bench/sessions/{id}/checks` answers it
(docs/api/bench-sessions.md §8), and the robot's `attrs.missing_signals` written from it.

`CheckLedger` is one session's (the evaluator builds one). `assess` notes a part at its first
window with samples and again when its channels grow or state a unit, or what it is held against
changes: the channels that stream with their units, what each is held against (a quantity's
bounds and rate by the source that states them; a channel's measured band and rate where no
envelope already speaks for them), and each need a rule lacks (`rule_base.unmet_needs`). A
reference is `judged` only where a rule states that it compares the reading with that bound
(`SignalRule.judges`) and lacks nothing for the part: a bound is listed whether or not a rule
reads it, and only a judged one lets a reader say the reading is in range. A rule that cannot
apply to the part (`rule_applies`: it reads only channel quantities the part has no channel of)
lists no need and is counted in `set_aside` (decision 33); it still runs and judges nothing.
`note_dropped` keeps the channels whose samples were set aside, `note_skipped` counts the rule
runs left out on the CPU budget. `snapshot` is the wire shape; `missing_lines` is a root's
`<part>: <need>` list.

A display structure, never the detector's to fail on: the ledger keeps plain tuples and builds the
wire models only in `snapshot`, which sorts every list, cuts it to its cap and every string to its
length, and says so in `truncated`. Neither `assess` nor `snapshot` raises on any input. Shared
code: no vendor, connector or simulator name.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final, Literal
from uuid import UUID

from pydantic import BaseModel, ValidationError

from solus_api.graph import kinds
from solus_api.livebench.findings.envelopes import canonical_unit
from solus_api.livebench.findings.rules.rule_base import (
    channel_for,
    channels_named,
    entity_label,
    judged_names,
    unmet_needs,
)
from solus_api.livebench.findings.session_check_types import (
    MAX_SET_ASIDE,
    CheckChannel,
    CheckDropped,
    CheckReference,
    PartCheck,
    SessionChecks,
    UnmetNeed,
)
from solus_api.models import GraphEntity
from solus_api.services.solus_graph import lock_project

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from solus_api.agent.interfaces import GraphContext
    from solus_api.livebench.findings.rules.rule_base import Needs, SignalRule, WindowContext

logger = logging.getLogger("solus.livebench.findings.session_checks")

#: A robot's `missing_signals` lists at most this many `<part>: <need>` lines.
MAX_MISSING_SIGNALS: Final = 64

type DropReason = Literal["off_unit", "future"]
type ProjectLock = Callable[[AsyncSession, UUID], Awaitable[None]]
type _Slot = Literal["nominal", "warn", "limit", "rate"]
#: (channel, quantity, slot, source): one thing a part is held against.
type _Reference = tuple[str | None, str | None, _Slot, str]

#: An envelope's `bounds_source` key -> the slot a reference names it by.
_SLOT_OF: Final[Mapping[str, _Slot]] = {
    "nominal": "nominal",
    "warn": "warn",
    "limit": "limit",
    "expected_hz": "rate",
}
_DROP_REASONS: Final[tuple[DropReason, ...]] = ("off_unit", "future")


def _wire_cap(model: type[BaseModel], name: str) -> int:
    """The `max_length` the wire model states for its field `name`: the ledger cuts to it."""
    stated = (m.max_length for m in model.model_fields[name].metadata if hasattr(m, "max_length"))
    return int(next(stated))


_MAX_PARTS: Final = _wire_cap(SessionChecks, "parts")
_MAX_CHANNELS: Final = _wire_cap(PartCheck, "channels")
_MAX_REFERENCES: Final = _wire_cap(PartCheck, "references")
_MAX_UNMET: Final = _wire_cap(PartCheck, "unmet")
_MAX_DROPPED: Final = _wire_cap(CheckDropped, "off_unit")
_NAME_CHARS: Final = _wire_cap(CheckChannel, "name")
_UNIT_CHARS: Final = _wire_cap(CheckChannel, "unit")
_QUANTITY_CHARS: Final = _wire_cap(CheckReference, "quantity")
_SOURCE_CHARS: Final = _wire_cap(CheckReference, "source")


@dataclass(frozen=True)
class _Assessed:
    """One part as last assessed: the root it is judged under, its name as a line shows it, the
    channel keys it was assessed with, each channel that has streamed with its unit, what it is
    held against, what the rules lack for it, and which `<quantity>.<slot>` bounds a rule
    compares its reading with (`_judged_bounds`)."""

    root: UUID
    label: str
    names: frozenset[str]
    units: Mapping[str, str | None]
    references: tuple[_Reference, ...]
    unmet: tuple[UnmetNeed, ...]
    judged: frozenset[str] = frozenset()
    set_aside: int = 0


def _streamed(context: WindowContext) -> dict[str, str | None]:
    """Each channel with a sample in the window, with the unit its newest sample states (in the
    spelling envelopes carry)."""
    return {name: canonical_unit(rows[-1].unit) for name, rows in context.samples.items() if rows}


def _merged(
    known: Mapping[str, str | None], seen: Mapping[str, str | None]
) -> dict[str, str | None]:
    """`known` with the window's channels: a new channel is added, a stated unit replaces what
    was known, and a sample that states none leaves a known unit as it is."""
    stated = {name: unit for name, unit in seen.items() if unit is not None or name not in known}
    return {**known, **stated}


def _held_against(context: WindowContext) -> Iterator[_Reference]:
    """What the window's part is held against. Each bound and the rate of a quantity's envelope,
    by the source that states it, on the one channel named for the quantity. Then each channel's
    measured band and its rate — where no envelope already speaks for the channel's quantity (a
    band that is the envelope's nominal is said once; under a nominal somebody stated the band
    is not what the channel is judged against)."""
    for quantity, envelope in context.envelopes.items():
        channel = channel_for(context.samples, quantity)
        for key, source in envelope.bounds_source.items():
            if key in _SLOT_OF:
                yield channel, quantity, _SLOT_OF[key], source
    for name, band in context.bands.items():
        if name not in context.samples:
            continue
        spoken = context.envelopes.get(name.rsplit(".", 1)[-1])
        if spoken is None or spoken.nominal is None:
            yield name, None, "nominal", "measured"
        if band.hz is not None and (spoken is None or spoken.expected_hz is None):
            yield name, None, "rate", "measured"


def _unmet_rows(rules: Iterable[SignalRule], context: WindowContext) -> Iterator[UnmetNeed]:
    """Each need each rule lacks for the window. A rule whose id or need the wire cannot carry
    (an empty name) is that rule's mistake: it is said and its rows are left out."""
    for rule in rules:
        try:
            yield from unmet_needs(rule.needs, context, rule_id=rule.rule_id, judges=rule.judges)
        except ValidationError:
            logger.warning(
                "check ledger leaves out a rule's unmet needs, one has no name rule=%r part=%s",
                rule.rule_id[:64],
                context.part_id,
            )


def _judged_bounds(rules: Iterable[SignalRule], context: WindowContext) -> frozenset[str]:
    """The `<quantity>.<slot>` bounds a rule compares the part's present reading with (the
    rule's `judges`) while that rule lacks nothing for the window — per quantity for a stream
    measure (`rule_base.judged_names`): one such rule is enough."""
    return frozenset(
        name for rule in rules for name in judged_names(rule.needs, rule.judges, context)
    )


def rule_applies(needs: Needs, names: Mapping[str, object]) -> bool:
    """Whether a rule with `needs` can apply to a part whose channels are the keys of `names`
    (streamed or declared): it reads no channel quantity (`channels` and `each` together), or
    the part has a channel of one of them. A fact or a relation is never a reason (decision 33)."""
    quantities = (*needs.channels, *needs.each)
    return not quantities or any(channels_named(names, quantity) for quantity in quantities)


def _within_cap[T](rows: Sequence[T], cap: int) -> tuple[Sequence[T], bool]:
    """The first `cap` of `rows`, and whether any were left out."""
    return rows[:cap], len(rows) > cap


def _reference_key(reference: _Reference) -> tuple[str, str, str, str]:
    channel, quantity, slot, source = reference
    return channel or "", quantity or "", slot, source


def _need_key(row: UnmetNeed) -> tuple[str, str, str, str]:
    return row.rule_id, row.kind, row.name, row.text


def _zoned(now: datetime) -> datetime:
    """`now` with a zone (UTC when it states none), as the wire model asks."""
    return now if now.tzinfo is not None else now.replace(tzinfo=UTC)


class CheckLedger:
    """One session's checks (the module docstring). Not shared between sessions or tasks: the
    session's ticker is its only caller."""

    def __init__(self) -> None:
        self._parts: dict[UUID, _Assessed] = {}
        self._dropped: dict[UUID, dict[DropReason, set[str]]] = {}
        #: root -> the lines the evaluator last listed on it (`listed`)
        self._listed: dict[UUID, list[str]] = {}
        #: part -> the rule runs the evaluator skipped for it on its CPU budget (`note_skipped`)
        self._skipped: dict[UUID, int] = {}
        self._changed = False

    def assess(
        self,
        graph: GraphContext,
        contexts: Mapping[UUID, WindowContext],
        rules: Iterable[SignalRule],
        root_of: Callable[[UUID], UUID],
    ) -> None:
        """Note each part whose window shows a sample: at its first, and again when its channel
        keys grow (a later packet bringing a channel a rule needed), a channel first streams or
        states a unit, or what it is held against changes (a baseline set or a limit stated
        mid-session). A part that streams nothing yet, and one already noted so, is left alone."""
        every = tuple(rules)
        for part, context in contexts.items():
            seen, streamed = self._parts.get(part), _streamed(context)
            if not streamed:
                continue
            names = frozenset(context.samples)
            units = _merged(seen.units if seen is not None else {}, streamed)
            references = tuple(dict.fromkeys(_held_against(context)))
            if (
                seen is not None
                and names <= seen.names
                and units == seen.units
                and references == seen.references
            ):
                continue
            applying = [rule for rule in every if rule_applies(rule.needs, context.samples)]
            self._parts[part] = _Assessed(
                root=root_of(part),
                label=entity_label(graph, part),
                names=names,
                units=units,
                references=references,
                unmet=tuple(_unmet_rows(applying, context)),
                judged=_judged_bounds(every, context),
                set_aside=len(every) - len(applying),
            )
            self._changed = True

    def note_skipped(self, part_id: UUID) -> None:
        """One rule run the evaluator left out for the part on its CPU budget: `rules_skipped` is
        their count since the session started."""
        self._skipped[part_id] = self._skipped.get(part_id, 0) + 1
        self._changed = True

    def note_dropped(self, part_id: UUID, channel: str, reason: DropReason) -> None:
        """A channel of the part whose samples were set aside: `off_unit` (in a unit nothing
        converts to its envelope's) or `future` (dated past the evaluator's clock)."""
        channels = self._dropped.setdefault(part_id, {}).setdefault(reason, set())
        if channel not in channels:
            channels.add(channel)
            self._changed = True

    def changed(self) -> bool:
        """Whether an assessment, a drop or a skip was noted since the last `snapshot`."""
        return self._changed

    def roots(self) -> tuple[UUID, ...]:
        """The roots the assessed parts are judged under, each once."""
        return tuple(sorted({entry.root for entry in self._parts.values()}, key=str))

    def missing_lines(self, root: UUID) -> list[str] | None:
        """What `root`'s `missing_signals` should now say: `<part>: <need>` for each need a rule
        lacks on each assessed part under it, sorted, each once, `MAX_MISSING_SIGNALS` at most (a
        list that may shrink). None before a part under the root is assessed, and while the list
        is the one last `listed`."""
        entries = [entry for entry in self._parts.values() if entry.root == root]
        if not entries:
            return None
        lines = {f"{entry.label}: {row.text}" for entry in entries for row in entry.unmet}
        listed = sorted(lines)[:MAX_MISSING_SIGNALS]
        return None if listed == self._listed.get(root) else listed

    def missing_changes(self) -> dict[UUID, list[str]]:
        """Each root whose `missing_lines` are not the ones last `listed`, with them."""
        lines = {root: self.missing_lines(root) for root in self.roots()}
        return {root: listed for root, listed in lines.items() if listed is not None}

    def listed(self, lines: Mapping[UUID, Sequence[str]]) -> None:
        """The evaluator's word that each root's `lines` were handled (written, or found to have
        no robot to write to) in a tick that committed: `missing_lines` then says nothing of the
        root until its list changes. Asking alone marks nothing, so a tick that fails asks again."""
        self._listed.update({root: list(listed) for root, listed in lines.items()})

    def snapshot(self, session_id: UUID, now: datetime) -> SessionChecks:
        """The session's checks as the wire carries them: the assessed parts by id, each list
        sorted and cut to its cap, at most as many parts as the wire allows."""
        self._changed = False
        ordered = sorted(self._parts.items(), key=lambda item: str(item[0]))
        kept, more = _within_cap(ordered, _MAX_PARTS)
        return SessionChecks(
            session_id=session_id,
            parts=[self._part_check(part, entry) for part, entry in kept],
            assessed_at=_zoned(now) if kept else None,
            truncated=more,
        )

    def _part_check(self, part_id: UUID, entry: _Assessed) -> PartCheck:
        streamed = sorted((item for item in entry.units.items() if item[0]), key=lambda i: i[0])
        channels, more_channels = _within_cap(streamed, _MAX_CHANNELS)
        stated = sorted((ref for ref in entry.references if ref[3]), key=_reference_key)
        references, more_references = _within_cap(stated, _MAX_REFERENCES)
        unmet, more_unmet = _within_cap(sorted(entry.unmet, key=_need_key), _MAX_UNMET)
        dropped, more_dropped = self._dropped_of(part_id)
        return PartCheck(
            part_id=part_id,
            root_id=entry.root,
            channels=[
                CheckChannel(name=name[:_NAME_CHARS], unit=unit[:_UNIT_CHARS] if unit else None)
                for name, unit in channels
            ],
            references=[
                CheckReference(
                    channel=channel[:_NAME_CHARS] if channel is not None else None,
                    quantity=quantity[:_QUANTITY_CHARS] if quantity is not None else None,
                    slot=slot,
                    source=source[:_SOURCE_CHARS],
                    # no single channel: no reading a rule could compare with the bound
                    judged=None not in (channel, quantity) and f"{quantity}.{slot}" in entry.judged,
                )
                for channel, quantity, slot, source in references
            ],
            unmet=list(unmet),
            dropped=dropped,
            rules_skipped=self._skipped.get(part_id, 0),
            set_aside=min(entry.set_aside, MAX_SET_ASIDE),
            truncated=more_channels or more_references or more_unmet or more_dropped,
        )

    def _dropped_of(self, part_id: UUID) -> tuple[CheckDropped, bool]:
        """The part's dropped channels by reason, sorted and cut, and whether a list was cut."""
        noted = self._dropped.get(part_id, {})
        lists: dict[DropReason, list[str]] = {}
        more = False
        for reason in _DROP_REASONS:
            kept, cut = _within_cap(sorted(noted.get(reason, ())), _MAX_DROPPED)
            lists[reason] = [name[:_NAME_CHARS] for name in kept]
            more = more or cut
        return CheckDropped(off_unit=lists["off_unit"], future=lists["future"]), more


def visible_checks(checks: SessionChecks, hidden: Collection[UUID]) -> SessionChecks:
    """`checks` as a viewer may read them: without the parts they may not see (`hidden`, their
    `GraphReadScope.hidden_ids`) and the parts of a root they may not see. Nothing given is
    changed."""
    kept = [
        part for part in checks.parts if part.part_id not in hidden and part.root_id not in hidden
    ]
    if len(kept) == len(checks.parts):
        return checks
    return checks.model_copy(update={"parts": kept})


async def write_missing_signals(
    db: AsyncSession,
    project_id: UUID,
    root_id: UUID,
    listed: Sequence[str],
    *,
    lock: ProjectLock | None = None,
) -> bool:
    """`listed` as a robot root's `attrs.missing_signals` (attrs reassigned, the version bumped),
    under the project lock like every robot-attrs writer (`lock`, else `lock_project`: re-entrant,
    so free once a finding was raised) and read after it. False, with nothing written, when the
    root is no live robot of the project (a part bound on its own is its own root and carries no
    such list: its checks are the structured ones) or says so already. The caller commits."""
    await (lock or lock_project)(db, project_id)
    root = await db.get(GraphEntity, root_id, populate_existing=True)
    if root is None or root.project_id != project_id or root.deleted_at is not None:
        return False
    if root.kind != kinds.PHYSICAL_ROBOT or root.attrs.get("missing_signals") == list(listed):
        return False
    root.attrs = {**root.attrs, "missing_signals": list(listed)}
    root.version += 1
    return True
