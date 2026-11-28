"""SOLUSDEV-330 P4-09: the write-up plan (P4 spec 1.10). Pure. The server decides a session
write-up's blocks and numbered facts; a model may only word them (WU3), else the fixed lines do.
No line writes a time (`from_ms`/`to_ms` carry it). Every name a fact states is untrusted data,
kept under `"subjects"`."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Final, Literal, get_args
from uuid import UUID

from solus_api.agent.finding_narration import grounded_numbers
from solus_api.livebench.runs.models import PartEvidence, RunFinding, RunManifest
from solus_api.livebench.runs.recording_types import (
    PROJECT_RECORDING_CAP,
    SESSION_RECORDING_CAP,
    OverviewRow,
    RevisionWhat,
    RunRecording,
    RunWriteUp,
    WriteUpBlocks,
    WriteUpLine,
)

Block = Literal["what_happened", "findings", "comparison", "what_changed", "try_next"]
BLOCK_ORDER: Final[tuple[Block, ...]] = get_args(Block)
#: The lines a block holds at most (`WriteUpBlocks`' bounds); the facts it lists at most (61
#: in all, within `MAX_FACTS`).
_WUP_LINE_BOUNDS: Final[Mapping[str, int]] = {
    block: next(m.max_length for m in WriteUpBlocks.model_fields[block].metadata)
    for block in BLOCK_ORDER
}
_WUP_FACT_CAPS: Final = dict(zip(BLOCK_ORDER, (20, 16, 5, 8, 12), strict=True))
MAX_FACTS: Final = 64
MAX_REPLY_BYTES: Final = 32 * 1024
_WUP_MAX_PARTS: Final = 6
_WUP_MAX_DIVERGENCES: Final = 4
_WUP_RANGED: Final = ("battery", "voltage", "temp")
_WUP_CHANGES: Final = ("new", "cleared", "persisting")
_WUP_LINE_CHARS: Final = 300
_WUP_MAX_REFS: Final = 8
_WUP_MAX_LINE_PARTS: Final = 16
_WUP_UNSAFE: Final = re.compile(r"[<>\[\]{}\\\x00-\x1f\x7f]|https?://|www\.", re.IGNORECASE)
_WUP_UUID: Final = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_WUP_MS: Final = timedelta(milliseconds=1)
_WUP_SESSION_MIB: Final = SESSION_RECORDING_CAP // 2**20
_WUP_PROJECT_GIB: Final = PROJECT_RECORDING_CAP // 2**30
_WUP_INTERRUPTED: Final = (
    "Full-rate recording stopped: the API recording it stopped, so nothing after that was saved "
    "at full rate."
)
_WUP_SPOOL_UNAVAILABLE: Final = (
    "Recorded as an overview only: this computer's recording folder was not available."
)
#: `snapshot_changes`' lists of changed rows (the field each states: its key in words).
_WUP_CHANGE_LISTS: Final = "config_versions entity_revisions device_ids cad_revisions code_sites"
_WUP_REVISIONS: Final[tuple[str, ...]] = get_args(RevisionWhat)
NO_FINDINGS: Final = "No findings."
#: Guide mode's one fixed explanatory line a block (no number, no name), last in the block.
GUIDE_LINES: Final[Mapping[str, str]] = {
    "what_happened": "Each signal is one stream of readings a part sent while you recorded.",
    "findings": "A finding is something a check flagged in the readings; open one to see when it "
    "happened.",
    "comparison": "SOL compared this session with the newest earlier session of the same parts.",
    "what_changed": "These are differences in what was on the robot between the two sessions.",
    "try_next": "These are possible causes the checks found evidence for, not certainties.",
}

type _Span = tuple[int | None, int | None]
type _Names = Mapping[UUID, str]
type _Data = Mapping[str, Any]


@dataclass(frozen=True)
class PlanFact:
    """One numbered fact; `data` holds numbers as `{"value", "unit"}` leaves, names under
    `"subjects"`."""

    id: str
    block: Block
    part_ids: tuple[UUID, ...]
    finding_id: UUID | None
    from_ms: int | None
    to_ms: int | None
    data: Mapping[str, Any]
    fixed: str


@dataclass(frozen=True)
class WriteUpPlan:
    """A session's facts and blocks; `names`: every part name it was given (WU3's check)."""

    facts: tuple[PlanFact, ...]
    blocks: frozenset[str]
    compared_with: UUID | None
    digest: str
    names: Mapping[UUID, str]


def _wup_ms(at: datetime | None, t0: datetime) -> int | None:
    return None if at is None else (at - t0) // _WUP_MS


def _wup_span(starts: Iterable[datetime], ends: Iterable[datetime], t0: datetime) -> _Span:
    return _wup_ms(min(starts, default=None), t0), _wup_ms(max(ends, default=None), t0)


def _wup_num(value: float) -> str:
    return str(int(value)) if value.is_integer() and abs(value) < 1e15 else f"{value:.6g}"


def _wup_leaf(value: float, unit: str | None) -> dict[str, Any]:
    return {"value": value, "unit": unit} if unit else {"value": value}


def _wup_one_line(text: str | None, limit: int = _WUP_LINE_CHARS) -> str:
    return " ".join((text or "").split())[:limit]


def _wup_words(key: str) -> str:
    return key.removesuffix("s").replace("_", " ").replace("cad", "CAD")


def _wup_fact(
    block: Block, fixed: str, data: _Data, parts: Iterable[UUID] = (), span: _Span = (None, None)
) -> PlanFact:
    return PlanFact("", block, tuple(parts), None, *span, data, _wup_one_line(fixed))


def _wup_with_unit(text: str, unit: str | None) -> str:
    return f"{text} {unit}." if unit else f"{text}."


def _wup_stop_fact(recording: RunRecording, t0: datetime) -> PlanFact | None:
    """A full-rate stop the write-up states, at its time: the session cap, or the API recording
    it stopping (`interrupted`, a lost run's close). None for any other stop."""
    if recording.stop_reason == "session_cap":
        line = f"Full-rate recording stopped: the session reached {_WUP_SESSION_MIB} MiB."
        data: _Data = {"limit": _wup_leaf(_WUP_SESSION_MIB, "MiB")}
    elif recording.stop_reason == "interrupted":
        line = _WUP_INTERRUPTED
        data = {}
    else:
        return None
    at = _wup_ms(recording.stopped_at, t0)
    return _wup_fact("what_happened", line, data, span=(at, at))


def _wup_overview_only_fact(recording: RunRecording) -> PlanFact | None:
    """Why the recording is an overview only: this computer's recording folder, else (the
    project cap, or a record that states no reason) the project's 20 GiB."""
    if recording.mode != "overview_only":
        return None
    if recording.overview_only_reason == "spool_unavailable":
        return _wup_fact("what_happened", _WUP_SPOOL_UNAVAILABLE, {})
    line = f"Recorded as an overview only: the project holds {_WUP_PROJECT_GIB} GiB of recordings."
    return _wup_fact("what_happened", line, {"limit": _wup_leaf(_WUP_PROJECT_GIB, "GiB")})


def _wup_recording_facts(recording: RunRecording | None, t0: datetime) -> list[PlanFact]:
    """The recording's gaps, its full-rate stop, and an overview-only recording."""
    if recording is None:
        return []
    facts: list[PlanFact] = []
    if gaps := recording.gaps:
        total = sum(gap.count for gap in gaps)
        data = {"samples": _wup_leaf(total, "samples"), "gaps": _wup_leaf(len(gaps), "gaps")}
        span = _wup_span((g.from_at for g in gaps), (g.to_at for g in gaps), t0)
        line = f"{total} samples were not recorded at full rate."
        facts.append(_wup_fact("what_happened", line, data, span=span))
    stated = (_wup_stop_fact(recording, t0), _wup_overview_only_fact(recording))
    return [*facts, *(fact for fact in stated if fact is not None)]


def _wup_count(part: PartEvidence, name: str, rows: list[OverviewRow], t0: datetime) -> PlanFact:
    n = len(rows)
    line = f"{name}: {n} signal{'' if n == 1 else 's'} recorded."
    data = {"signals": _wup_leaf(n, "signals"), "subjects": [name]}
    span = _wup_span((r.first_at for r in rows), (r.last_at for r in rows), t0)
    return _wup_fact("what_happened", line, data, (part.entity_id,), span)


def _wup_range_fact(part: PartEvidence, name: str, row: OverviewRow, t0: datetime) -> PlanFact:
    between = f"{_wup_num(row.min)} and {_wup_num(row.max)}"
    line = _wup_with_unit(f"{name} {row.signal} stayed between {between}", row.unit)
    leaves = {"min": _wup_leaf(row.min, row.unit), "max": _wup_leaf(row.max, row.unit)}
    data = {"signal": row.signal, **leaves, "subjects": [name, row.signal]}
    span = _wup_span((row.first_at,), (row.last_at,), t0)
    return _wup_fact("what_happened", line, data, (part.entity_id,), span)


def _wup_happened(run: RunManifest, rec: RunRecording | None, names: _Names) -> list[PlanFact]:
    """The recording's state, each part's signal count (six parts with overview rows at most,
    manifest order), then their ranged signals: the order fixed lines are cut in."""
    counts: list[PlanFact] = []
    ranges: list[PlanFact] = []
    for part in run.parts:
        rows = [row for row in run.overview if row.device_id == part.device_id]
        if not rows or len(counts) == _WUP_MAX_PARTS:
            continue
        name = names.get(part.entity_id, part.name)
        counts.append(_wup_count(part, name, rows, run.started_at))
        ranged = (r for r in rows if any(w in r.signal.casefold() for w in _WUP_RANGED))
        ranges.extend(_wup_range_fact(part, name, row, run.started_at) for row in ranged)
    return [*_wup_recording_facts(rec, run.started_at), *counts, *ranges]


def _wup_first_time(finding: RunFinding) -> datetime:
    return min((o.from_at for o in finding.occurrences), default=finding.first_seen)


def _wup_headline(finding: RunFinding) -> str:
    return _wup_one_line(finding.headline) or finding.rule_id.replace("_", " ")


def _wup_about(block: Block, line: str, data: _Data, finding: RunFinding, t0: datetime) -> PlanFact:
    occurrences = finding.occurrences
    span = _wup_span((o.from_at for o in occurrences), (o.to_at for o in occurrences), t0)
    parts, found = tuple(finding.subjects), finding.finding_id
    return PlanFact("", block, parts, found, *span, data, _wup_one_line(line))


def _wup_subjects(finding: RunFinding, names: _Names, *more: str) -> list[str]:
    return [*(names[s] for s in finding.subjects if s in names), *more]


def _wup_finding_fact(finding: RunFinding, names: _Names, t0: datetime) -> PlanFact:
    headline = _wup_headline(finding)
    occurrences = _wup_leaf(len(finding.occurrences), "occurrences")
    data = {"headline": headline, "severity": finding.severity, "occurrences": occurrences}
    more = {"raised": _wup_leaf(finding.count, "times")}
    subjects = _wup_subjects(finding, names, headline)
    return _wup_about("findings", headline, {**data, **more, "subjects": subjects}, finding, t0)


def _wup_cause_facts(finding: RunFinding, names: _Names, t0: datetime) -> list[PlanFact]:
    """Each cause kind of a finding in words, with its first piece of evidence for it."""
    headline = _wup_headline(finding)
    facts = []
    for cause in finding.causes:
        kind = cause.kind.replace("_", " ")
        first = _wup_one_line(cause.evidence_for[0]) if cause.evidence_for else ""
        line = f"{headline}: a possible cause is {kind}" + (f": {first}." if first else ".")
        subjects = _wup_subjects(finding, names, headline, *([first] if first else []))
        data = {"headline": headline, "cause": kind, "evidence_for": first, "subjects": subjects}
        facts.append(_wup_about("try_next", line, data, finding, t0))
    return facts


def _wup_count_line(comparison: _Data, earlier_name: str | None) -> PlanFact:
    deltas = [d for d in comparison.get("finding_deltas") or () if isinstance(d, Mapping)]
    counts = {c: sum(d.get("change") == c for d in deltas) for c in _WUP_CHANGES}
    label = _wup_one_line(earlier_name, 120) or "the earlier session"
    a, b, c = counts.values()
    line = f"Compared with {label}: {a} new, {b} cleared, {c} persisting findings."
    leaves = {change: _wup_leaf(n, "findings") for change, n in counts.items()}
    return _wup_fact("comparison", line, {"session": label, **leaves, "subjects": [label]})


def _wup_divergence_fact(row: _Data, part: PartEvidence, name: str) -> PlanFact | None:
    signal, diff, unit = row.get("signal"), row.get("max_difference"), row.get("unit")
    number = (
        float(diff) if isinstance(diff, int | float) and not isinstance(diff, bool) else math.nan
    )
    if not isinstance(signal, str) or not math.isfinite(number):
        return None
    unit = unit if isinstance(unit, str) else None
    line = _wup_with_unit(f"{name} {signal} differs by up to {_wup_num(number)}", unit)
    data = {"signal": signal, "difference": _wup_leaf(number, unit), "subjects": [name, signal]}
    return _wup_fact("comparison", line, data, (part.entity_id,))


def _wup_compared(
    run: RunManifest, comparison: _Data | None, earlier_name: str | None, names: _Names
) -> list[PlanFact]:
    """The finding deltas' counts, then the first divergences of a part's device (a device no
    part is mapped to is never named: it may be another member's); no comparison, none."""
    if comparison is None:
        return []
    by_device = {part.device_id: part for part in run.parts}
    rows = [row for row in comparison.get("divergences") or () if isinstance(row, Mapping)]
    facts = [_wup_count_line(comparison, earlier_name)]
    for row in rows:
        part = by_device.get(str(row.get("device_id")))
        name = "" if part is None else names.get(part.entity_id, part.name)
        fact = None if part is None else _wup_divergence_fact(row, part, name)
        if fact is not None and len(facts) <= _WUP_MAX_DIVERGENCES:
            facts.append(fact)
    return facts


def _wup_rows(value: object) -> list[_Data]:
    """A list of rows, or the capped form `{"items": [...]}`, as its mapping rows."""
    rows = value.get("items") if isinstance(value, Mapping) else value
    return [row for row in rows if isinstance(row, Mapping)] if isinstance(rows, list) else []


def _wup_change_fact(field: str, row: _Data) -> PlanFact:
    name = row.get("subject_name") or row.get("name")
    subject = _wup_one_line(name if isinstance(name, str) else None, 160)
    head = field[:1].upper() + field[1:]
    line = f"{head} of {subject} changed." if subject else f"{head} changed."
    raw = str(row.get("subject_id") or row.get("entity_id") or "")
    parts = (UUID(raw),) if _WUP_UUID.fullmatch(raw) else ()
    data = {"field": field, "subject": subject, "subjects": [subject] if subject else []}
    return _wup_fact("what_changed", line, data, parts)


def _wup_changed(changes: _Data) -> list[PlanFact]:
    """The rows of `snapshot_changes`' changed lists, `revisions` (`revision_changes`' changed
    rows) first; a change in two lists is one fact, the first. Not-recorded rows never count."""
    revs = [r for r in _wup_rows(changes.get("revisions")) if r.get("what") in _WUP_REVISIONS]
    pairs = [(str(r["what"]), r) for r in revs]
    pairs += [(k, r) for k in _WUP_CHANGE_LISTS.split() for r in _wup_rows(changes.get(k))]
    first: dict[tuple[str, tuple[UUID, ...]], PlanFact] = {}
    for fact in (_wup_change_fact(_wup_words(what), row) for what, row in pairs):
        first.setdefault((fact.fixed, fact.part_ids), fact)
    return list(first.values())


def _wup_numbered(drafts: Mapping[Block, list[PlanFact]]) -> tuple[PlanFact, ...]:
    """Each block's facts within its cap, all within `MAX_FACTS`, numbered `f1` .. in order."""
    capped = [fact for block in BLOCK_ORDER for fact in drafts[block][: _WUP_FACT_CAPS[block]]]
    return tuple(replace(fact, id=f"f{n}") for n, fact in enumerate(capped[:MAX_FACTS], start=1))


def plan_write_up(
    manifest: RunManifest,
    recording: RunRecording | None,
    *,
    names: Mapping[UUID, str],
    earlier_id: UUID | None,
    earlier_name: str | None,
    comparison: Mapping[str, Any] | None,
    changes: Mapping[str, Any] | None,
) -> WriteUpPlan:
    """The plan (1.10's table). `comparison`: `analysis.compare(earlier, manifest)`, only for a
    comparable earlier session; `changes`: `run_changes.snapshot_changes(earlier, manifest)`."""
    known = {**{part.entity_id: part.name for part in manifest.parts}, **names}
    t0 = manifest.started_at
    ordered = sorted(manifest.findings, key=_wup_first_time)
    compared = None if earlier_id is None else comparison
    drafts: dict[Block, list[PlanFact]] = {
        "what_happened": _wup_happened(manifest, recording, known),
        "findings": [_wup_finding_fact(finding, known, t0) for finding in ordered],
        "comparison": _wup_compared(manifest, compared, earlier_name, known),
        "what_changed": _wup_changed(changes) if changes else [],
        "try_next": [fact for f in ordered for fact in _wup_cause_facts(f, known, t0)],
    }
    facts = _wup_numbered(drafts)
    present = {fact.block for fact in facts} | {"what_happened", "findings"}
    dumped = [asdict(fact) for fact in facts]
    encoded = json.dumps(dumped, default=str, sort_keys=True, separators=(",", ":"))
    return WriteUpPlan(
        facts=facts,
        blocks=frozenset(present),
        compared_with=earlier_id if "comparison" in present else None,
        digest=hashlib.sha256(encoded.encode()).hexdigest(),
        names=known,
    )


def _wup_mode(sol_mode: str) -> Literal["guide", "expert"]:
    return "guide" if sol_mode == "guide" else "expert"


def _wup_line_of(text: str, cited: Sequence[PlanFact], *, fixed: bool) -> WriteUpLine | None:
    """A line with its parts, finding and times from its cited facts. A model's line over 16
    parts is None (fail closed); a fixed line keeps 16 (its finding id still hides it)."""
    parts = list(dict.fromkeys(part for fact in cited for part in fact.part_ids))
    if len(parts) > _WUP_MAX_LINE_PARTS and not fixed:
        return None
    found = [fact.finding_id for fact in cited if fact.finding_id is not None]
    starts = [fact.from_ms for fact in cited if fact.from_ms is not None]
    ends = [fact.to_ms for fact in cited if fact.to_ms is not None]
    return WriteUpLine(
        text=text,
        fact_ids=[fact.id for fact in cited],
        part_ids=parts[:_WUP_MAX_LINE_PARTS],
        finding_id=found[0] if len(found) == 1 else None,
        from_ms=min(starts, default=None),
        to_ms=max(ends, default=None),
    )


def _wup_fixed_lines(plan: WriteUpPlan, block: Block) -> list[WriteUpLine]:
    """A block's fixed lines, cut to its bound; findings with none say so."""
    facts = [fact for fact in plan.facts if fact.block == block][: _WUP_LINE_BOUNDS[block]]
    if block == "findings" and not facts:
        return [WriteUpLine(text=NO_FINDINGS)]
    return [line for f in facts if (line := _wup_line_of(f.fixed, [f], fixed=True)) is not None]


def _wup_blocks(plan: WriteUpPlan, kept: Mapping[Block, list[WriteUpLine]]) -> WriteUpBlocks:
    """Each block of the plan with its `kept` lines, else its fixed lines; others None."""
    lines = {
        block: (kept.get(block) or _wup_fixed_lines(plan, block)) if block in plan.blocks else None
        for block in BLOCK_ORDER
    }
    return WriteUpBlocks.model_validate(lines)


def guided_blocks(blocks: WriteUpBlocks, sol_mode: str) -> WriteUpBlocks:
    """Guide mode: each present block cut to its bound less one, ended by its Guide line (apply
    once, to fixed and model-made blocks alike). Expert mode: the blocks as they are."""
    if _wup_mode(sol_mode) != "guide":
        return blocks
    guided: dict[str, list[WriteUpLine] | None] = {}
    for block in BLOCK_ORDER:
        lines: list[WriteUpLine] | None = getattr(blocks, block)
        bound = _WUP_LINE_BOUNDS[block] - 1
        guide = WriteUpLine(text=GUIDE_LINES[block])
        guided[block] = None if lines is None else [*lines[:bound], guide]
    return WriteUpBlocks.model_validate(guided)


def fixed_write_up(plan: WriteUpPlan, *, sol_mode: str, at: datetime) -> RunWriteUp:
    """The write-up with no model: every block's fixed lines, in the reader's SOL mode."""
    mode = _wup_mode(sol_mode)
    stamp = {"state": "written", "sol_mode": mode, "generated_at": at, "model_made": False}
    blocks = guided_blocks(_wup_blocks(plan, {}), mode)
    made = {"plan_digest": plan.digest, "compared_with": plan.compared_with, "blocks": blocks}
    return RunWriteUp.model_validate({**stamp, **made})


def _wup_row(row: object) -> tuple[str, list[str]] | None:
    """A reply line's text and its refs once each: shaped, bounded, no markup and no link."""
    if not isinstance(row, dict):
        return None
    text, refs = row.get("text"), row.get("refs")
    if not isinstance(text, str) or not text.strip() or len(text) > _WUP_LINE_CHARS:
        return None
    if _WUP_UNSAFE.search(text) or not isinstance(refs, list):
        return None
    if not 1 <= len(refs) <= _WUP_MAX_REFS or not all(isinstance(ref, str) for ref in refs):
        return None
    return text, list(dict.fromkeys(refs))


def _wup_cited(refs: Iterable[str], block: Block, plan: WriteUpPlan) -> list[PlanFact] | None:
    by_id = {fact.id: fact for fact in plan.facts if fact.block == block}
    cited = [by_id.get(ref) for ref in refs]
    facts = [fact for fact in cited if fact is not None]
    return facts if len(facts) == len(cited) else None


def _wup_names_only_cited(text: str, cited: Sequence[PlanFact], names: _Names) -> bool:
    """The line names no part outside its cited facts' parts (whole words, case-folded)."""
    allowed = {part for fact in cited for part in fact.part_ids}
    folded = text.casefold()
    words = (name.casefold().strip() for part, name in names.items() if part not in allowed)
    return not any(re.search(rf"(?<!\w){re.escape(w)}(?!\w)", folded) for w in words if w)


def _wup_model_line(row: object, block: Block, plan: WriteUpPlan) -> WriteUpLine | None:
    shaped = _wup_row(row)
    cited = None if shaped is None else _wup_cited(shaped[1], block, plan)
    if shaped is None or not cited:
        return None
    if not grounded_numbers(shaped[0], {"findings": [dict(fact.data) for fact in cited]}):
        return None
    if not _wup_names_only_cited(shaped[0], cited, plan.names):
        return None
    return _wup_line_of(shaped[0], cited, fixed=False)


def _wup_kept(rows: object, block: Block, plan: WriteUpPlan) -> list[WriteUpLine]:
    lines = (_wup_model_line(row, block, plan) for row in (rows if isinstance(rows, list) else ()))
    return [line for line in lines if line is not None][: _WUP_LINE_BOUNDS[block]]


def parse_write_up(text: str, plan: WriteUpPlan) -> WriteUpBlocks | None:
    """A reply as the plan's blocks (WU3): kept lines, else fixed lines; other blocks ignored;
    None past 32 KiB, not JSON, or no `blocks` object. Guide lines come after (`guided_blocks`)."""
    if len(text.encode("utf-8")) > MAX_REPLY_BYTES:
        return None
    try:
        reply = json.loads(text)
    except (ValueError, RecursionError):
        return None
    blocks = reply.get("blocks") if isinstance(reply, dict) else None
    if not isinstance(blocks, dict):
        return None
    return _wup_blocks(plan, {b: _wup_kept(blocks.get(b), b, plan) for b in BLOCK_ORDER})


def _wup_visible(line: WriteUpLine, hidden: frozenset[UUID], findings: frozenset[UUID]) -> bool:
    return not hidden.intersection(line.part_ids) and line.finding_id in {None, *findings}


def _wup_unguided(block: Block, lines: list[WriteUpLine] | None) -> list[WriteUpLine] | None:
    """`lines` less the block's fixed Guide line (no fact cited, its exact words)."""
    if lines is None:
        return None
    return [line for line in lines if line.fact_ids or line.text != GUIDE_LINES[block]]


def shown_write_up(
    write_up: RunWriteUp,
    *,
    hidden: frozenset[UUID],
    findings: frozenset[UUID],
    compared_readable: bool,
    sol_mode: str | None = None,
) -> dict[str, Any]:
    """One viewer's read: no line whose parts meet `hidden` or whose finding is not in
    `findings`; no comparison or what-changed block (both state the earlier session) when that
    session is not theirs to read; `trimmed` when anything was dropped. With the reader's
    `sol_mode` the stored Guide lines give way to that mode's (`guided_blocks`; model-made lines
    stay as written) and the answer states it; None keeps the lines and the mode as stored."""
    guiding = sol_mode if write_up.state == "written" else None  # a `writing` stamp: no line
    held: dict[Block, list[WriteUpLine] | None] = {
        block: getattr(write_up.blocks, block) for block in BLOCK_ORDER
    }
    if guiding is not None:
        held = {block: _wup_unguided(block, lines) for block, lines in held.items()}
    shown: dict[str, list[WriteUpLine] | None] = {}
    for block, lines in held.items():
        readable = compared_readable or block not in ("comparison", "what_changed")
        visible = lines if readable and lines is not None else None
        shown[block] = visible and [ln for ln in visible if _wup_visible(ln, hidden, findings)]
    trimmed = any(shown[block] != held[block] for block in BLOCK_ORDER)
    blocks = WriteUpBlocks.model_validate(shown)
    dumped = write_up.model_dump(mode="json")
    return {
        **dumped,
        "sol_mode": dumped["sol_mode"] if sol_mode is None else _wup_mode(sol_mode),
        "compared_with": dumped["compared_with"] if compared_readable else None,
        "blocks": (blocks if guiding is None else guided_blocks(blocks, guiding)).model_dump(
            mode="json"
        ),
        "trimmed": trimmed,
    }
