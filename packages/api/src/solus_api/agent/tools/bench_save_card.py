"""SOLUSDEV-330 P9-10 — SOL's `bench.save_test` card (P9 spec 1.8, docs/api/bench-tools.md).

It saves one test (a routine and a pass rule over findings) as one `sol` entry of `.solus`
`tests`, by id; a name that exists is replaced in place (the store's oldest of that name). A
static card that resumes SOL (a Guide turn refuses it in the mode layer): a call parks and writes
nothing; the preview and the approval (the STORED arguments only) plan again as the member and
refuse once `shown` no longer holds. A hidden, foreign or unknown part is `Part not found.`. A
name is data: on the card only in a chip. A pass rule only NAMES rules the evaluator has.
"""

from __future__ import annotations

import hashlib
import json
import logging
import unicodedata
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, ClassVar, Final

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.agent.cards import chip, fitted, single_line
from solus_api.agent.preview_refusal import PreviewRefusal
from solus_api.agent.tools.bench_baseline_card import NEEDS_CARD, PROJECT_GONE
from solus_api.agent.tools.bench_run_tools import _UUID
from solus_api.agent.tools.bench_tool_types import SAVE_TEST
from solus_api.agent.tools.hardware_card_words import _counted
from solus_api.agent.tools.hardware_cards import CHANGED
from solus_api.agent.tools.hardware_onboarding import _HardwareRead, _tool_refusal
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.agent.tools.untrusted import redact_text
from solus_api.contracts.action_gate import Card
from solus_api.core.errors import APIError
from solus_api.graph.live import graph_changed_frame
from solus_api.graph.read_scope import bind_scope, system_view
from solus_api.hardware.store import PART_KINDS
from solus_api.livebench.bench_subject_types import BenchDeps
from solus_api.livebench.sim_runs import robot_of_part
from solus_api.livebench.sim_tests import sim_test_types as stt
from solus_api.livebench.sim_tests.sim_test_edit import TWO_ROBOTS, UNKNOWN_RULE, check_test_name
from solus_api.livebench.sim_tests.sim_test_store import (
    TEST_RUNNING_SAVE,
    save_target,
    save_test,
)
from solus_api.models import GraphEntity, Project, SolusEntry, SolusSection, User, utcnow
from solus_api.services.events import emit_event
from solus_api.services.physical_robots import GraphChangeCounts
from solus_api.services.solus_config import MAX_ENTRIES_PER_SECTION
from solus_api.services.solus_graph import lock_project

if TYPE_CHECKING:
    from solus_api.graph.live import LiveHub

logger = logging.getLogger("solus.agent.tools.bench_save_card")

CONSENT: Final = "Save this test to the project's .solus, by id"
SAVED_EVENT: Final = "bench.test_saved"
NO_PART: Final = "Part not found."
FULL: Final = f"This project holds {MAX_ENTRIES_PER_SECTION} tests, the most it keeps."
TOO_WIDE: Final = "This test does not fit on one card; save fewer waypoints or parts."
NOT_REPLACING: Final = "none"
REPLACING: Final = "replaced (its last result is cleared)"
#: The invalid-arguments sentence's words, keyed by the first error's top-level key only: a
#: CLOSED table, so no key, path or value the model sent is ever echoed.
_WORDS: Final = {
    "name": "its name", "part_ids": "its parts", "routine": "its routine",
    "pass_rule": "its pass rule", "notes": "its notes",
}  # fmt: skip
_OTHER: Final = "an argument it does not take"
#: Characters outside category Zs that draw as blank (Braille blank, Hangul fillers).
_BLANK_DRAWN: Final = frozenset("⠀ㅤﾠᅟᅠ")
_LABEL: Final = 200
_VALUE: Final = 500
_ROBOT: Final = 80
_NAME: Final = stt.TEST_NAME_MAX_CHARS
_NUMBER: Final = {"type": "number"}
_RAD: Final = {**_NUMBER, "minimum": -stt.RAD_ABS_MAX, "maximum": stt.RAD_ABS_MAX}
type _Names = Mapping[uuid.UUID, str]
type _Rows = list[dict[str, Any]]
type _Spec = stt.BenchTestSpec


def _bsc_object(required: Sequence[str], **properties: Any) -> dict[str, Any]:
    return {
        "type": "object", "additionalProperties": False, "required": list(required),
        "properties": properties,
    }  # fmt: skip


def _bsc_array(items: dict[str, Any], most: int, least: int = 0, **more: Any) -> dict[str, Any]:
    fewest = {"minItems": least} if least else {}
    return {"type": "array", "items": items, **fewest, "maxItems": most, **more}


def _bsc_text(most: int, least: int = 1, kind: Any = "string") -> dict[str, Any]:
    return {"type": kind, **({"minLength": least} if least else {}), "maxLength": most}


_PARTS: Final = _bsc_array(_UUID, stt.MAX_TEST_PARTS, uniqueItems=True)
_TARGET: Final = _bsc_object(("part_id", "rad"), part_id=_UUID, rad=_RAD)
_WAYPOINT: Final = _bsc_object(
    ("t_s", "targets"), t_s={**_NUMBER, "minimum": 0, "maximum": stt.DURATION_MAX_S},
    targets=_bsc_array(_TARGET, stt.MAX_TEST_PARTS, 1),
)  # fmt: skip
_SWEEP: Final = _bsc_object(
    ("part_id", "lower_rad", "upper_rad", "speed_rad_s"), part_id=_UUID, lower_rad=_RAD,
    upper_rad=_RAD, speed_rad_s={**_NUMBER, "exclusiveMinimum": 0, "maximum": stt.SPEED_MAX_RAD_S},
)  # fmt: skip
#: The routine's other half may be sent as null (bench-tools.md section 11: `... | null`).
_ROUTINE: Final = _bsc_object(
    ("kind", "duration_s"), kind={"enum": ["joint_trajectory", "sweep"]},
    duration_s={**_NUMBER, "minimum": stt.DURATION_MIN_S, "maximum": stt.DURATION_MAX_S},
    waypoints={**_bsc_array(_WAYPOINT, stt.MAX_WAYPOINTS), "type": ["array", "null"]},
    sweep={**_SWEEP, "type": ["object", "null"]},
)  # fmt: skip
_RULE: Final = {"type": "string", "pattern": stt.RULE_ID_PATTERN}
_CLAUSE: Final = _bsc_object(
    ("rule_ids", "part_ids"), part_ids=_PARTS,
    rule_ids=_bsc_array(_RULE, stt.MAX_CLAUSE_RULES, 1, uniqueItems=True),
    severity_at_least={"enum": ["info", "warning", "critical"]},
)  # fmt: skip
_ROW: Final = _bsc_object(
    ("label", "before", "after"), label=_bsc_text(_LABEL),
    before=_bsc_text(_VALUE, 0, ["string", "null"]),
    after=_bsc_text(_VALUE),
)  # fmt: skip
#: What `stored_args` stamps: never the model's to send (the model schema admits no `shown`).
_SHOWN: Final = _bsc_object(
    ("fingerprint", "name", "robot", "replaces", "rows"),
    fingerprint={"type": "string", "pattern": "^[0-9a-f]{64}$"}, name=_bsc_text(_NAME),
    robot=_bsc_text(_ROBOT, 0, ["string", "null"]),
    replaces={"type": ["string", "null"], "pattern": _UUID["pattern"]},
    rows=_bsc_array(_ROW, 50, 1),
)  # fmt: skip


def _bsc_invalid(words: str) -> ToolException:
    return ToolException(f"The test is not valid: {words}.", code=ToolErrorCode.INVALID_ARGS)


def _bsc_words(exc: ValidationError) -> str:
    """The closed table's words for the first error; a whole-test check is about its parts."""
    loc = exc.errors()[0]["loc"]
    return _WORDS.get(str(loc[0]), _OTHER) if loc else _WORDS["part_ids"]


def _bsc_as_shown(text: str) -> bool:
    """Whether a stored free text is exactly what its row shows: one line with no run of spaces
    (`single_line` keeps it) that the gate's redaction leaves as it is, in composed form (NFC),
    with no character that draws as blank but U+0020. Look-alike letters of other scripts are
    not refused: the rule is a row shows what is stored, not that no two names look alike."""
    if unicodedata.normalize("NFC", text) != text or any(map(_bsc_blank, text)):
        return False
    return single_line(text, len(text)) == text and redact_text(text) == text


def _bsc_blank(char: str) -> bool:
    return char in _BLANK_DRAWN or (char != " " and unicodedata.category(char) == "Zs")


def _bsc_name(value: object) -> str:
    """The test's name once stripped, by the edit module's name rule and shown as it is stored;
    its refusal in the card's closed sentence."""
    name = value.strip() if isinstance(value, str) else ""
    try:
        check_test_name(name)
    except APIError:
        raise _bsc_invalid(_WORDS["name"]) from None
    if not _bsc_as_shown(name):
        raise _bsc_invalid(_WORDS["name"])
    return name


def _bsc_notes(value: object) -> None:
    """The model's notes, when sent: exactly what their row shows, one printable line of 1 to
    500 characters (`single_line` and redaction change nothing), else refused: never cut."""
    shown = single_line(value, _VALUE) if isinstance(value, str) else None
    if value is not None and (not shown or shown != value or not _bsc_as_shown(shown)):
        raise _bsc_invalid(_WORDS["notes"])


def _bsc_parsed(args: Mapping[str, Any]) -> tuple[str, stt.BenchTestSpec]:
    """A name and a spec, or the closed-table refusal; a key it does not take is refused first."""
    given = {key: value for key, value in args.items() if key != "shown"}
    if not set(given) <= set(_WORDS):
        raise _bsc_invalid(_OTHER)
    name = _bsc_name(given.get("name"))
    _bsc_notes(given.get("notes"))
    routine = given.get("routine")
    if isinstance(routine, Mapping):
        routine = {"waypoints": None, "sweep": None, **routine}
    held = {key: given.get(key) for key in ("part_ids", "pass_rule", "notes")}
    try:
        return name, stt.BenchTestSpec.model_validate({**held, "routine": routine})
    except ValidationError as exc:
        raise _bsc_invalid(_bsc_words(exc)) from None


def _bsc_number(value: float) -> str:
    """A number exactly as stored, shortest: `2`, `0.5`, `-1.25`."""
    text = repr(float(value))
    return text[:-2] if text.endswith(".0") else text


def _bsc_row(label: str, after: str, before: str | None = None) -> dict[str, Any]:
    """One preview row, each text one printable line, never cut: past its bound it refuses. A
    row that replaces nothing has no `before` (None, `DiffRow`'s value row)."""
    label, after = single_line(label, len(label)), single_line(after, len(after))
    if len(label) > _LABEL or len(after) > _VALUE or not after:
        raise ToolException(TOO_WIDE, code=ToolErrorCode.INVALID_ARGS)
    shown = None if before is None else single_line(before, _VALUE)
    return {"label": label or "-", "before": shown, "after": after}


def _bsc_part_row(name: str) -> dict[str, Any]:
    """A part's row: its name is the one text cut, to the label's bound, ending `…`."""
    label = name if len(name) <= _LABEL else single_line(name, _LABEL - 1).rstrip() + "…"
    return {"label": label or "-", "before": None, "after": "in the test"}


def _bsc_routine_rows(routine: stt.SimRoutine, names: _Names) -> _Rows:
    seconds = _bsc_number(routine.duration_s)
    if (sweep := routine.sweep) is not None:
        lower, upper = _bsc_number(sweep.lower_rad), _bsc_number(sweep.upper_rad)
        moved = f"{names[sweep.part_id]} from {lower} to {upper} rad at "
        moved += f"{_bsc_number(sweep.speed_rad_s)} rad/s"
        return [_bsc_row("Routine", f"sweep · {seconds} s"), _bsc_row("Sweep", moved)]
    points = routine.waypoints or []
    head = f"joint trajectory · {seconds} s · {_counted(len(points), 'waypoint')}"
    return [_bsc_row("Routine", head)] + [
        _bsc_row(
            f"At {_bsc_number(point.t_s)} s",
            ", ".join(f"{names[t.part_id]} {_bsc_number(t.rad)} rad" for t in point.targets),
        )
        for point in points
    ]


def _bsc_clause_row(clause: stt.PassClause, names: Mapping[uuid.UUID, str]) -> dict[str, Any]:
    parts = ", ".join(names[part] for part in clause.part_ids) or "every part"
    rules = ", ".join(clause.rule_ids)
    return _bsc_row("Must not raise", f"{rules} on {parts} at {clause.severity_at_least} or worse")


def _bsc_rows(name: str, spec: _Spec, names: _Names, *, replaces: bool) -> _Rows:
    """Every row of the card, in 1.8's order, then the notes the approval writes, when sent; at
    most 1 + 16 + 1 + 16 + 8 + 1 = 43."""
    return [
        _bsc_row("Test", name, REPLACING if replaces else NOT_REPLACING),
        *(_bsc_part_row(names[part]) for part in spec.part_ids),
        *_bsc_routine_rows(spec.routine, names),
        *(_bsc_clause_row(clause, names) for clause in spec.pass_rule),
        *([] if spec.notes is None else [_bsc_row("Notes", spec.notes)]),
    ]


def _bsc_fingerprint(name: str, spec: _Spec, robot: uuid.UUID | None, replaces: str | None) -> str:
    held = [stt.bench_test_fingerprint(spec), spec.notes, name, robot and str(robot), replaces]
    return hashlib.sha256(json.dumps(held, separators=(",", ":")).encode()).hexdigest()


class SaveTest(_HardwareRead):
    """`bench.save_test`, as the member, behind an offer card (the module docstring)."""

    name = SAVE_TEST
    description = (
        "Save a test of one robot's parts: a routine (joint_trajectory waypoints or a sweep, by "
        "part_id, radians, 1 to 60 s) and a pass rule that lists the SIGNAL_RULES findings it "
        "must NOT raise, on which parts, at or above which severity. It is stored in this "
        "project's .solus under Tests, by id; saving a name that exists replaces that test. It "
        "runs with bench.run_test in sim, or on hardware if it lasts 5 s at most. Parks a card "
        "that lists every row; nothing is saved until the person approves it."
    )
    params: ClassVar[dict[str, Any]] = _bsc_object(
        ("name", "part_ids", "routine", "pass_rule"),
        name={**_SHOWN["properties"]["name"], "pattern": "^[^\\x00-\\x1f\\x7f]+$"},
        part_ids={**_PARTS, "minItems": 1}, routine=_ROUTINE,
        pass_rule=_bsc_array(_CLAUSE, stt.MAX_PASS_CLAUSES, 1),
        notes=_bsc_text(_VALUE),  # its row's bound: everything the approval writes is shown
    )  # fmt: skip
    #: A PARKED call's arguments: the model's, plus what the card showed.
    stored_params: ClassVar[dict[str, Any]] = {
        **params, "properties": {**params["properties"], "shown": _SHOWN},
        "required": [*params["required"], "shown"],
    }  # fmt: skip
    requires_complete_preview: ClassVar[bool] = True
    card_resumes: ClassVar[bool] = True

    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], project_id: uuid.UUID,
        user_id: uuid.UUID, hub: LiveHub,
    ) -> None:  # fmt: skip
        super().__init__(sessions, project_id, user_id, None)  # it needs no local runner
        self.hub = hub
        self._descriptor = self._descriptor.model_copy(
            update={"requires_confirmation": True, "consent_summary": CONSENT}
        )

    def working(self, args: dict[str, Any]) -> str:
        return "Preparing the test to approve"

    @asynccontextmanager
    async def _as_member(self) -> AsyncIterator[AsyncSession]:
        """The tool's own database session, with the member's read scope bound for the block."""
        async with self.sessions() as session:
            with bind_scope(self.scope()):
                yield session

    async def stored_args(self, args: dict[str, Any]) -> dict[str, Any]:
        """The model's arguments with `shown`, planned now as the member; a refusal parks none."""
        async with self._as_member() as session:
            *_, shown = await self._showing(session, args)
        return {**args, "shown": shown}

    async def preview(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        """The card's rows from the stored arguments, once what they show still holds."""
        try:
            async with self._as_member() as session:
                *_, shown = await self._showing(session, args)
        except ToolException as exc:
            raise PreviewRefusal(f"{exc.message.rstrip('.')}. Nothing was applied.") from None
        if shown != args.get("shown"):
            raise PreviewRefusal(CHANGED)
        return list(shown["rows"])

    def card(self, stored: dict[str, Any]) -> Card:
        shown = stored["shown"]
        name = chip(shown["name"], _NAME)
        rules = {rule for clause in stored["pass_rule"] for rule in clause["rule_ids"]}
        counted = f"{_counted(len(stored['part_ids']), 'part')} and {_counted(len(rules), 'rule')}"
        body = f"{name} is saved to this project's .solus with {counted} it must not raise."
        if shown["replaces"] is not None:
            body += " It replaces the test of that name; its last result is cleared."
        more = (
            "A test is a routine and a rule over findings. Running it opens a session in a world "
            "Solus started, and only the findings the bench's checks raise there decide it. "
            "Anyone in this project can read it in .solus, with the ids of its parts, and edit "
            "it there."
        )
        return Card(
            **fitted({
                "kind": "offer", "title": "Save this test", "body": body, "more": more,
                "primary": "Save test", "secondary": "Not now", "receipt": f"{name} is saved",
            })
        )  # fmt: skip

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        """The approved card's stored call only, planned again under the lock; one test written."""
        if "shown" not in args:
            raise ToolException(NEEDS_CARD, code=ToolErrorCode.UNAUTHORIZED)
        async with self._as_member() as session:
            await self._locked(session)
            name, spec = await self._still_shown(session, args)
            try:
                entry, replaced = await save_test(
                    session, self.project_id, name=name, spec=spec,
                    created_by=self.user_id, now=utcnow(),
                )  # fmt: skip
            except APIError as exc:
                raise _tool_refusal(exc) from None
            await self._emit(session, entry, spec, replaced)
            await session.commit()
        await self._publish(replaced)
        return {"test_id": str(entry.id), "replaced": replaced}

    async def _locked(self, session: AsyncSession) -> None:
        try:
            await lock_project(session, self.project_id)
        except APIError:
            raise ToolException(PROJECT_GONE, code=ToolErrorCode.NOT_FOUND) from None

    async def _still_shown(
        self, session: AsyncSession, args: Mapping[str, Any]
    ) -> tuple[str, _Spec]:
        """The stored call planned again; a refusal or a difference is `CHANGED`, no write."""
        try:
            name, spec, shown = await self._showing(session, args)
        except ToolException:
            shown = None
        if shown is None or shown != args["shown"]:
            logger.info("save_test card is stale project=%s user=%s", self.project_id, self.user_id)
            raise ToolException(CHANGED, code=ToolErrorCode.UNAVAILABLE)
        return name, spec

    async def _showing(
        self, session: AsyncSession, args: Mapping[str, Any]
    ) -> tuple[str, stt.BenchTestSpec, dict[str, Any]]:
        """The test planned now as the member and its `shown`, else 1.8's refusal, in order."""
        name, spec = _bsc_parsed(args)
        if stt.unknown_rules(spec):
            raise ToolException(UNKNOWN_RULE, code=ToolErrorCode.INVALID_ARGS)
        names = await self._part_names(session, spec.part_ids)
        robot = await self._robot(session, spec.part_ids)
        replaces = await self._replaces(session, name)
        rows = _bsc_rows(name, spec, names, replaces=replaces is not None)
        shown = {
            "fingerprint": _bsc_fingerprint(name, spec, robot, replaces), "name": name,
            "robot": await self._robot_name(session, robot), "replaces": replaces, "rows": rows,
        }  # fmt: skip
        return name, spec, shown

    async def _part_names(self, session: AsyncSession, part_ids: Sequence[uuid.UUID]) -> _Names:
        """Each part's name, one printable line, read as the member: a live part of this project
        they may see, else `Part not found.` (hidden, another team's and unknown alike)."""
        found = await session.execute(
            select(GraphEntity.id, GraphEntity.name).where(
                *self.visible(), GraphEntity.project_id == self.project_id,
                GraphEntity.kind.in_(PART_KINDS), GraphEntity.id.in_(part_ids),
            )
        )  # fmt: skip
        names = {row.id: single_line(row.name or "", len(row.name or "")) or "-" for row in found}
        if set(names) != set(part_ids):
            logger.info("save_test part refused project=%s user=%s", self.project_id, self.user_id)
            raise ToolException(NO_PART, code=ToolErrorCode.NOT_FOUND)
        return names

    async def _robot(self, session: AsyncSession, parts: Sequence[uuid.UUID]) -> uuid.UUID | None:
        """The one robot the parts share (a part on none is its own), read in the system view as
        `.solus`'s edit hook reads it; None when the test is one part on no robot."""
        with system_view():
            robots = {await robot_of_part(session, self.project_id, p) or p for p in parts}
        if len(robots) > 1:
            raise ToolException(TWO_ROBOTS, code=ToolErrorCode.INVALID_ARGS)
        (robot,) = robots
        return None if robot in parts else robot

    async def _robot_name(self, session: AsyncSession, robot: uuid.UUID | None) -> str | None:
        """The robot's name as the member may read it; None when there is none to read."""
        name = None if robot is None else await session.scalar(
            select(GraphEntity.name).where(*self.visible(), GraphEntity.id == robot)
        )  # fmt: skip
        return None if name is None else single_line(name, _ROBOT) or None

    async def _replaces(self, session: AsyncSession, name: str) -> str | None:
        """The id the save replaces (the store's pick), None if new; refused if running or full."""
        target = await save_target(session, self.project_id, name)
        if target is None:
            if await self._held(session) >= MAX_ENTRIES_PER_SECTION:
                raise ToolException(FULL, code=ToolErrorCode.INVALID_ARGS)
            return None
        if target.test is not None and stt.is_running(target.test, utcnow()):
            raise ToolException(TEST_RUNNING_SAVE, code=ToolErrorCode.UNAVAILABLE)
        return str(target.entry.id)

    async def _held(self, session: AsyncSession) -> int:
        """The section's live entries, counted as the `.solus` cap counts them."""
        count = await session.scalar(
            select(func.count()).select_from(SolusEntry).where(
                SolusEntry.project_id == self.project_id, SolusEntry.section == SolusSection.TESTS,
                SolusEntry.deleted_at.is_(None), SolusEntry.configured_entity_id.is_(None),
            )
        )  # fmt: skip
        return int(count or 0)

    async def _emit(
        self, session: AsyncSession, entry: SolusEntry, spec: _Spec, replaced: bool
    ) -> None:
        """`bench.test_saved`, ids and counts only, in the write's own transaction."""
        user = await session.get(User, self.user_id)
        project = await session.get(Project, self.project_id)
        if user is None or project is None:
            raise ToolException(PROJECT_GONE, code=ToolErrorCode.NOT_FOUND)
        counts = {"parts": len(spec.part_ids), "clauses": len(spec.pass_rule)}
        emit_event(
            session, user=user, event_type=SAVED_EVENT, team_id=project.team_id,
            project_id=self.project_id,
            payload={"entry_id": str(entry.id), **counts, "replaced": replaced},
        )  # fmt: skip

    async def _publish(self, replaced: bool) -> None:
        """One `graph.changed` after the commit, in its own guard: fan-out never undoes the save."""
        updated = int(replaced)
        counts = GraphChangeCounts(entities_created=1 - updated, entities_updated=updated)
        frame = graph_changed_frame(
            project_id=self.project_id, source_id=None, sync_id=None, counts=counts,
            at=utcnow().isoformat(),
        )  # fmt: skip
        try:
            await self.hub.publish(self.project_id, frame)
        except Exception:  # noqa: BLE001 — the test is committed; fan-out never undoes it
            logger.exception("graph fan-out failed project=%s (the test stands)", self.project_id)


def register_bench_save_card(
    registry: ToolRegistry, sessions: async_sessionmaker[AsyncSession], project_id: uuid.UUID,
    *, user_id: uuid.UUID, deps: BenchDeps,
) -> None:  # fmt: skip
    """The save card beside the baseline card: only with the live hub; no local runner needed."""
    if deps.hub is None:
        return
    registry.register(SaveTest(sessions, project_id, user_id, deps.hub))


__all__ = ["CONSENT", "SAVED_EVENT", "SaveTest", "register_bench_save_card"]
