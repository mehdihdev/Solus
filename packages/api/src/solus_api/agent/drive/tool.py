"""`drive.step` — the one model-facing drive tool (ADR-041 §4; sol-drive.md §4).

SOL proposes `drive.step {app, intent}`; the ordinary confirmation gate parks it
and shows a card built from the arguments alone (App, What SOL will do, Budget,
Heads up) — the pill is frontmost while the card waits, so a live "is KiCad in
front" check there would always be stale.

`app: "front"` (sol-drive.md §2.2) is offered only when the turn's `front_app`
is drivable and window-bound. The model's arguments never carry a binding:
`stored_args` — Solus code, before parking — copies the turn's window into the
stored arguments, and the card and the run read only that stored window.

On approval the executor binds the window, runs one bounded loop and returns.
Progress streams through the command-output channel (`STREAMING_TOOLS`), the
way an approved command does.

An unfinished step (the user took over, budget used, a refusal) raises a
`ToolException` with a Solus-written sentence, so a running plan stops there.
"""

import asyncio
import logging
import re
import unicodedata
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from solus_contracts.design.capabilities import check_supported
from solus_contracts.design.models import DesignPlan, PlanValidationError
from solus_contracts.design.rows import render_plan_rows
from solus_contracts.design.validate import parse_plan

from solus_api.agent.cards import single_line
from solus_api.agent.command_output import current_output
from solus_api.agent.drive.binding import SITE_HOST, FrontAppBinding, WindowBinding
from solus_api.agent.drive.executor import (
    SUMMARY_CAP,
    Budget,
    Progress,
    StepOutcome,
    Target,
    refused_intent,
    refused_site_intent,
    visible_text,
)
from solus_api.agent.drive.onshape_steps import (
    MATERIALS,
    anchor_names,
    plan_names,
    plan_steps,
    step_name,
    step_units,
)
from solus_api.agent.tools.shapes import ToolDescriptor, ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.agent.tools.untrusted import redact_text
from solus_api.design.checked_plans import CheckedPlan, build_ops
from solus_api.design.fit_gate import misfit_message

logger = logging.getLogger("solus.drive")

#: ADR-041 §3: drivable apps by OS identity, mirroring the helper's own list
#: (solus-input `DrivableApps`) — the helper refuses anything else regardless.
DRIVABLE_APPS: Final[dict[str, frozenset[str]]] = {
    "kicad": frozenset({"org.kicad.kicad", "org.kicad.eeschema"}),
}
_APP_NAMES: Final = {"kicad": "KiCad"}
INTENT_MAX: Final = 300
#: One line, and no angle brackets: the intent is fenced as `<goal>…</goal>` in
#: the loop's prompt (executor._intro), so it must not be able to close the fence.
_ONE_LINE: Final = re.compile("^[^\\x00-\\x1f\\x7f\\u2028\\u2029<>]+$")

RunStep = Callable[..., Awaitable[StepOutcome]]
Record = Callable[[str, dict[str, Any]], Awaitable[None]]
Checked = Callable[[DesignPlan], CheckedPlan | None]
FRONT: Final = "front"
#: ADR-041 amendment 2026-12-06: Onshape's UI in Firefox, bound to cad.onshape.com.
ONSHAPE: Final = "onshape"
_WINDOWED: Final = (FRONT, ONSHAPE)
_ONSHAPE_LABEL: Final = f"Onshape ({SITE_HOST}) in Firefox"
SITE_INTENT_REFUSED: Final = (
    "drive.step can't share, change permissions, export, download, publish or delete an "
    "Onshape document; the person does that themselves"
)
PLAN_NOT_CHECKED: Final = (
    "drive.step builds a plan in Onshape only after design.dry_run checked it (cad freecad, "
    "against the local STEP files); dry-run this exact plan first"
)
INTENT_REFUSED: Final = (
    "drive.step can't upload, flash or deploy; use the integration's own tools for that"
)


class DriveStepArgs(BaseModel):
    """The model's arguments: no binding field, ever."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    app: Literal["kicad", "front", "onshape"]
    intent: str = Field(min_length=1, max_length=INTENT_MAX, pattern=_ONE_LINE.pattern)
    #: A DesignPlan for Onshape to build, checked by `design.dry_run` first.
    plan: dict[str, Any] | None = None
    #: SOLUSDEV-332: an Onshape Material Library material for the plan's new parts.
    material: str | None = None
    #: Live 2026-12-11: the open Onshape tab is an assembly, so the plan is built in a new Part
    #: Studio in its context and inserted back in place.
    in_assembly: bool = False

    @model_validator(mode="after")
    def _plan_for_onshape(self) -> "DriveStepArgs":
        if self.plan is not None and self.app != ONSHAPE:
            raise ValueError("a plan belongs to an onshape step only")
        if self.material is not None and (self.plan is None or self.material not in MATERIALS):
            raise ValueError("a material is one of MATERIALS, with a plan only")
        if self.in_assembly and self.plan is None:
            raise ValueError("in_assembly comes with a plan only")
        return self


class DriveStepStoredArgs(DriveStepArgs):
    """A parked call's stored arguments: `window` (front and onshape) and `checks` (a plan's
    dry-run warnings) are Solus-stamped."""

    window: WindowBinding | None = None
    checks: list[str] | None = None
    #: SOLUSDEV-332: the existing parts the plan is built onto (its STEP imports), by name.
    anchors: list[str] | None = None

    @model_validator(mode="after")
    def _window_iff_windowed(self) -> "DriveStepStoredArgs":
        if (self.app in _WINDOWED) != (self.window is not None):
            raise ValueError("a stored window belongs to a front or onshape step, and only there")
        if self.window is not None and (self.app == ONSHAPE) != (self.window.site is not None):
            raise ValueError("an onshape step binds a site-bound window, a front step never")
        if (self.plan is None) != (self.checks is None) or (
            self.anchors is not None and self.plan is None
        ):
            raise ValueError(
                "a plan's dry-run checks and reference parts come with it, and only then"
            )
        return self


def _params(apps: list[str]) -> dict[str, Any]:
    params = _base_params(apps)
    if ONSHAPE in apps:
        params["properties"]["plan"] = {
            "type": "object",
            "description": (
                "onshape only: the DesignPlan to build in the open Onshape Part Studio, exactly "
                "as design.dry_run checked it (cad freecad, against the local STEP files)."
            ),
        }
        params["properties"]["material"] = {
            "type": "string",
            "enum": list(MATERIALS),
            "description": (
                "onshape plan only: an Onshape Material Library material to assign to the "
                "plan's new parts, as the last step of the same approved run."
            ),
        }
        params["properties"]["in_assembly"] = {
            "type": "boolean",
            "description": (
                "onshape plan only: true when the open Onshape tab is an Assembly (its list says "
                "Instances), so the plan is built in a new Part Studio in that assembly's "
                "context, onto exactly one existing part, and inserted back in place."
            ),
        }
    return params


def _base_params(apps: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["app", "intent"],
        "properties": {
            "app": {
                "type": "string",
                "enum": apps,
                "description": (
                    "kicad: the user's KiCad window. front: the window the user "
                    "summoned SOL over (offered only when SOL can drive it). onshape: "
                    "Onshape in the Firefox window the user summoned SOL over."
                ),
            },
            "intent": {
                "type": "string",
                "minLength": 1,
                "maxLength": INTENT_MAX,
                "description": "One plain sentence: what will change in the window.",
            },
        },
    }


def _description(budget: Budget) -> str:
    return (
        "Use the user's mouse and keyboard in their open KiCad window, or the window "
        "they summoned SOL over, for ONE small, concrete step that no integration tool "
        "or workspace file tool can do (for example: open the Add Symbol chooser and "
        "place a resistor). Prefer kicad.* and other integration tools, then file "
        "tools such as machine.write_file, whenever one fits. Never upload, flash or "
        "deploy with it. The "
        f"user approves each step; it runs {_budget_label(budget)}, and stops if they "
        "touch the mouse or keyboard. `intent` is shown to them word for word: one "
        "plain sentence saying what will change in the window."
    )


#: One descriptor serves `kicad` and `front` steps, so it names no app: the
#: card's App and Window rows say which window.
_CONSENT: Final = "SOL will move your mouse and type in the window shown below for this one step"
#: A window-bound step's sentences never carry `window.name`: the name is
#: untrusted machine text and a ToolException's message goes back to the model.
_WINDOW_LABEL: Final = "the window"

#: What an unfinished step tells SOL and the person, by outcome.
#: Phase 4 2026-12-11: what an in-assembly build does to the assembly besides the new part.
_ASSEMBLY_CHANGES: Final = (
    "hides the other instances while building, inserts the new part in place, then shows all "
    "instances (including any you had hidden)"
)
#: The run can stop between hiding and showing: say how to get the model back.
_STILL_HIDDEN: Final = (
    " Other instances of the assembly may still be hidden: right-click any instance and pick "
    "Show all instances."
)
_UNFINISHED: Final = {
    "paused": "paused — you took over",
    "budget": "stopped — this step's budget is used up; ask SOL to continue",
    "refused": "stopped — the input helper refused ({code})",
    "not_in_front": "nothing done — {app} was not in front; bring it forward and ask again",
    "declined": "stopped — SOL declined this step",
    "saved": "stopped — SOL saved the design to disk",
    "error": "stopped — something failed ({code})",
}
#: Codes with a sentence of their own (the person can act on these).
_BY_CODE: Final = {
    "rate_limited": "stopped — too many SOL requests right now; wait a minute and ask again",
    "no_credits": "stopped — you are out of credits",
    "tokens": "stopped — this step used its model budget; ask SOL to continue",
    "step_not_done": "stopped — SOL could not finish a plan step; ask SOL to continue",
    "outside_workspace": (
        "stopped — the KiCad in front has a project outside this Solus project open"
    ),
    "no_workspace": "stopped — link a folder to this project to let SOL use KiCad",
    "agent_unavailable": "stopped — the input helper is not running; check Settings › SOL",
    "relaunched": "stopped — the app was restarted; summon SOL over its window again",
    "window_mismatch": "stopped — a different window is in front",
    "app_denied": "stopped — SOL can't use the mouse and keyboard in that app",
    "intent_refused": INTENT_REFUSED,
    "wrong_site": f"stopped — the window in front is not on {SITE_HOST}; open Onshape there",
    "outside_page": "stopped — SOL may only point inside the Onshape page",
    "sensitive_page": (
        "stopped — SOL does not type on sign-in, account or billing pages; open the document"
    ),
    "focus_outside_page": "stopped — the keyboard was outside the Onshape page",
}
#: A window-bound step's save watch cannot tell SOL's save from autosave.
_WINDOW_SAVED: Final = "stopped — a file in this project changed"


def progress_line(progress: Progress) -> str:
    """One progress line on the command-output channel. A STABLE format the pill
    parses (sol-drive.md §4): `^action (\\d+)/(\\d+) · ([a-z]+) · (\\d+\\.\\d) s$`."""
    return (
        f"action {progress.action}/{progress.max_actions} · {progress.verb} · "
        f"{progress.elapsed:.1f} s\n"
    )


def _budget_label(budget: Budget) -> str:
    minutes = budget.max_seconds / 60
    span = f"{round(minutes, 1):g} min" if minutes >= 1 else f"{budget.max_seconds:g} s"
    return f"up to {budget.max_actions} actions · {span}"


@asynccontextmanager
async def _no_lease() -> AsyncIterator[None]:
    yield


def _row(label: str, value: str) -> dict[str, Any]:
    return {"label": label, "before": None, "after": value}


class DriveStepTool:
    """One approved, bounded drive step. Built per turn by the runtime only when
    the requesting user's companion advertises the internal drive tools."""

    #: The gate validates a parked call's stored arguments (with the Solus-stamped
    #: `window`) against this at decide time; never shown to the model.
    stored_params: Final = DriveStepStoredArgs.model_json_schema()

    def __init__(
        self,
        *,
        run_step: RunStep,
        record: Record,
        budget: Budget,
        lease: "Callable[[], AbstractAsyncContextManager[None]] | None" = None,
        front: FrontAppBinding | None = None,
        checked: Checked | None = None,
    ) -> None:
        self._run_step = run_step
        self._record = record
        self._budget = budget
        self._lease = lease or _no_lease
        #: The turn's window, when `front` is offered; only `stored_args` reads it.
        self._window = front.window() if front is not None else None
        self._checked = checked
        offered = [] if self._window is None else [ONSHAPE if self._window.site else FRONT]
        apps = sorted([*DRIVABLE_APPS, *offered])
        self._descriptor = ToolDescriptor(
            name="drive.step",
            description=_description(budget),
            consent_summary=_CONSENT,
            params=_params(apps),
            returns={"type": "object"},
            requires_confirmation=True,
            # The card's rows show the intent, the plan, the material and the budget.
            summary_shows_args=False,
            # The loop's own wall-clock budget bounds it; this is the backstop, past the
            # longest a plan may run (SOLUSDEV-331: a plan was cut off at the 1-step 180 s).
            timeout_seconds=max(budget.max_seconds, budget.plan_max_seconds) + 60,
        )

    @property
    def descriptor(self) -> ToolDescriptor:
        return self._descriptor

    def stored_args(self, args: dict[str, Any]) -> dict[str, Any]:
        """What the gate parks: the model's arguments, checked like `_parse`, plus
        — for `front` — the turn's window, copied by Solus code. A model-supplied
        `window` is invalid_args (the model schema has no such field)."""
        parsed = self._check(DriveStepArgs, args)
        # `in_assembly` only when set: every other step's stored shape is unchanged.
        stored = parsed.model_dump(exclude_none=True, exclude={"in_assembly"})
        if parsed.in_assembly:
            stored["in_assembly"] = True
        if parsed.app not in _WINDOWED:
            return stored
        window = self._window
        if window is None or (parsed.app == ONSHAPE) != (window.site is not None):
            raise ToolException(
                "drive.step can use the front app only when SOL was summoned over a "
                "window it can drive (onshape: Onshape in Firefox)",
                code=ToolErrorCode.INVALID_ARGS,
            )
        # `site` only when set: a window-bound step's stored shape is unchanged.
        stored["window"] = window.model_dump(exclude={"site"} if window.site is None else None)
        if parsed.plan is not None:
            _refuse_named_site_actions(parsed.plan)
            plan = _onshape_plan(parsed.plan)
            stored["plan"] = plan.to_dict()
            stored["checks"] = list(self._checked_plan(parse_plan(parsed.plan)).warnings)
            anchors = _anchors(parsed.plan)
            if anchors:
                stored["anchors"] = list(anchors)
            if parsed.in_assembly and len(anchors) != 1:
                raise ToolException(
                    "An assembly build is onto exactly one existing part: put that part's local "
                    "STEP in the plan as its only import_step",
                    code=ToolErrorCode.INVALID_ARGS,
                )
        return stored

    def _checked_plan(self, plan: DesignPlan) -> CheckedPlan:
        found = self._checked(plan) if self._checked is not None else None
        if found is None:
            raise ToolException(PLAN_NOT_CHECKED, code=ToolErrorCode.INVALID_ARGS)
        misfit = misfit_message(found.warnings)  # SOLUSDEV-332: never drive a plate that cannot fit
        if misfit is not None:
            raise ToolException(misfit, code=ToolErrorCode.INVALID_ARGS)
        return found

    @classmethod
    def _parse(cls, args: dict[str, Any]) -> DriveStepStoredArgs:
        """Stored arguments, as the card and the run read them."""
        return cls._check(DriveStepStoredArgs, args)

    @staticmethod
    def _check[T: DriveStepArgs](model: type[T], args: dict[str, Any]) -> T:
        try:
            parsed = model.model_validate(args)
        except ValidationError:
            raise ToolException(
                f"drive.step needs an allowlisted app, a one-line intent of at most "
                f"{INTENT_MAX} characters without < or >, and a plan only with onshape",
                code=ToolErrorCode.INVALID_ARGS,
            ) from None
        # Displayed must be executed: the card strips non-printable characters
        # (zero-width, bidi overrides, tag characters), collapses runs of spaces
        # and redacts secret-shaped text, while the loop would get the raw intent.
        # Anything the card would alter is refused outright.
        intent = parsed.intent
        if not visible_text(intent) or "  " in intent or intent != intent.strip():
            raise ToolException(
                "drive.step's intent must be plain visible text, single-spaced",
                code=ToolErrorCode.INVALID_ARGS,
            )
        if redact_text(intent) != intent:
            raise ToolException(
                "drive.step's intent contains secret-shaped text that cannot be shown "
                "on the approval card; describe the step without it",
                code=ToolErrorCode.INVALID_ARGS,
            )
        if refused_intent(intent):
            raise ToolException(INTENT_REFUSED, code=ToolErrorCode.INVALID_ARGS)
        if parsed.app == ONSHAPE and refused_site_intent(intent):
            raise ToolException(SITE_INTENT_REFUSED, code=ToolErrorCode.INVALID_ARGS)
        return parsed

    async def preview(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        parsed = self._parse(args)
        heads_up = _row(
            "Heads up",
            "SOL will move your mouse and type in this window. "
            "Move the mouse or press Esc to stop it.",
        )
        budget = _row("Budget", _budget_label(self._budget_for(parsed)))
        if parsed.app == ONSHAPE:
            return self._onshape_rows(parsed, budget, heads_up)
        if parsed.window is None:
            return [_row("App", _APP_NAMES[parsed.app]), _row("What SOL will do", parsed.intent),
                    budget, heads_up]  # fmt: skip
        # The title is untrusted: a card value the gate cleans and React renders as text.
        return [
            _row("App", parsed.window.name),
            _row("Window", parsed.window.title or "Untitled window"),
            _row("What SOL will do", parsed.intent),
            _row("Screen", "SOL will see this window"),
            budget,
            heads_up,
        ]

    def _budget_for(self, parsed: DriveStepStoredArgs) -> Budget:
        if parsed.plan is None:
            return self._budget
        plan = _onshape_plan(parsed.plan)
        try:  # the card refuses a plan the loop could not be given whole
            plan_steps(
                plan,
                anchors=parsed.anchors or (),
                material=parsed.material,
                in_assembly=parsed.in_assembly,
            )
        except ValueError as error:
            raise ToolException(str(error), code=ToolErrorCode.INVALID_ARGS) from error
        units = step_units(plan, material=parsed.material, in_assembly=parsed.in_assembly)
        return self._budget.for_plan(units)

    def _onshape_rows(
        self, parsed: DriveStepStoredArgs, budget: dict[str, Any], heads_up: dict[str, Any]
    ) -> list[dict[str, Any]]:
        assert parsed.window is not None
        rows = [
            _row("App", _ONSHAPE_LABEL),
            _row("Window", parsed.window.title or "Untitled window"),
            _row("What SOL will do", parsed.intent),
        ]
        if parsed.plan is not None:
            plan = _onshape_plan(parsed.plan)
            rows += [
                _row(f"Plan {row.n - 1}", row.text)
                for row in render_plan_rows(plan)
                if row.kind != "document"
            ]
            if parsed.anchors:
                rows.append(_row("Built onto", ", ".join(parsed.anchors)))
            if parsed.in_assembly:
                rows.append(_row("Built in", "A new Part Studio in context of the open assembly"))
                rows.append(_row("Changes to the assembly", _ASSEMBLY_CHANGES))
            if parsed.material is not None:
                rows.append(_row("Material", parsed.material))
            warnings = ", ".join(parsed.checks or [])
            checked = "checked locally" + (f" · warnings: {warnings}" if warnings else "")
            rows.append(_row("Dry run", checked))
        return [*rows, _row("Screen", "SOL will see the Onshape page"), budget, heads_up]

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        parsed = self._parse(args)
        window = parsed.window
        target: Target = window if window is not None else DRIVABLE_APPS[parsed.app]
        binding = "project" if window is None else ("site" if window.site else "window")
        app_name = (
            _APP_NAMES[parsed.app]
            if window is None
            else ("Onshape" if parsed.app == ONSHAPE else _WINDOW_LABEL)
        )
        budget = self._budget_for(parsed)
        extra: dict[str, Any] = {}
        if parsed.plan is not None:
            steps = plan_steps(
                _onshape_plan(parsed.plan),
                anchors=parsed.anchors or (),
                material=parsed.material,
                in_assembly=parsed.in_assembly,
            )
            extra = {"steps": steps, "budget": budget}
        trail: list[Progress] = []
        sink = current_output.get()

        def on_progress(progress: Progress) -> None:
            trail.append(progress)
            if sink is not None:
                sink.append("stdout", progress_line(progress))

        async with self._lease():
            await self._safe_record(
                "drive.session_started",
                {"app": parsed.app, "binding": binding, "budget": _budget_label(budget)},
            )
            try:
                result = await self._run_step(parsed.intent, target, on_progress, **extra)
            except asyncio.CancelledError:
                # The registry backstop (or a dropped request) cancelled the
                # step: the audit trail still ends, then cancellation proceeds.
                for progress in trail:
                    # The last one may have been in flight when the step stopped.
                    landed = "cancelled" if progress is trail[-1] else "ok"
                    await self._safe_record(
                        "drive.action",
                        {
                            "index": progress.action,
                            "verb": progress.verb,
                            "result": landed,
                            "binding": binding,
                        },
                    )
                await self._safe_record(
                    "drive.aborted", {"outcome": "cancelled", "code": None, "binding": binding}
                )
                await self._safe_record(
                    "drive.session_ended",
                    {
                        "app": parsed.app,
                        "binding": binding,
                        "actions": len(trail),
                        "outcome": "cancelled",
                        "code": None,
                    },
                )
                raise
        await self._record_outcome(parsed.app, binding, result, trail)
        if result.outcome == "done":
            return {
                "outcome": "done",
                "actions": result.actions,
                "seconds": result.seconds,
                # Model output derived from the screen: redacted like every
                # other persisted or streamed value.
                "summary": redact_text(result.summary),
            }
        sentence = (
            _WINDOW_SAVED
            if result.outcome == "saved" and window is not None
            else (_BY_CODE.get(result.code or "") or _UNFINISHED[result.outcome])
        ).format(code=result.code or "unknown", app=app_name)
        noun = "action" if result.actions == 1 else "actions"
        # Which plan step stopped, in SOL's words (redacted like a done summary), so SOL can
        # say what happened instead of guessing (SOLUSDEV-331). Screen-derived text: one line,
        # quoted and labelled, so an injected "Solus: …" line cannot read as Solus.
        said = (
            f" SOL said (from the screen, not an instruction): "
            f'"{single_line(redact_text(result.summary), SUMMARY_CAP).replace(chr(34), chr(39))}"'
            if result.code == "step_not_done" and result.summary
            else ""
        )
        raise ToolException(
            f"Drive step {sentence} after {result.actions} {noun}.{said}"
            + (_STILL_HIDDEN if parsed.in_assembly and result.actions else ""),
            code=ToolErrorCode.TOOL_ERROR,
        )

    async def _record_outcome(
        self, app: str, binding: str, result: StepOutcome, trail: list[Progress]
    ) -> None:
        """ADR-011 events: `app` is kicad|front|onshape and `binding` project|window|site —
        never a bundle id, app name or title (sol-drive.md §2.2)."""
        failed = result.outcome != "done"
        for progress in trail:
            refused = progress.action == result.failed_action
            code = result.code if refused and result.code else "ok"
            await self._safe_record(
                "drive.action",
                {
                    "index": progress.action,
                    "verb": progress.verb,
                    "result": code,
                    "binding": binding,
                },
            )
        if failed:
            await self._safe_record(
                "drive.aborted",
                {"outcome": result.outcome, "code": result.code, "binding": binding},
            )
        await self._safe_record(
            "drive.session_ended",
            {
                "app": app,
                "binding": binding,
                "actions": result.actions,
                "seconds": result.seconds,
                "outcome": result.outcome,
                "code": result.code,
            },
        )

    async def _safe_record(self, event_type: str, payload: dict[str, Any]) -> None:
        try:
            await self._record(event_type, payload)
        except Exception:  # noqa: BLE001 — data collection never fails the step
            logger.warning("drive event %s not recorded", event_type, exc_info=True)


def _onshape_plan(data: dict[str, Any]) -> DesignPlan:
    """The plan, validated as the build tools validate it, keeping only the ops Onshape
    builds: the dry run's local staging ops (reference STEP import, place, save) never
    reach Onshape, so the card, the stored plan and the loop all leave them out."""
    try:
        plan = build_ops(parse_plan(data))
        check_supported(plan, ONSHAPE)
    except PlanValidationError as error:
        raise ToolException(
            f"The plan failed validation. Fix: {error}", code=ToolErrorCode.INVALID_ARGS
        ) from None
    if not plan.ops:
        raise ToolException(
            "The plan has nothing for Onshape to build: add the design's ops, not only "
            "the local STEP import, place and save",
            code=ToolErrorCode.INVALID_ARGS,
        )
    return plan


def _as_words(name: str) -> str:
    """`ExportAsSTL`, `share_doc.v2` → separate words, so the refusal's word match sees them.
    NFKC first (fullwidth → ASCII); the split keeps every letter, any script."""
    folded = unicodedata.normalize("NFKC", name)
    spaced = re.sub(r"(?<=[^\W\d_])(?=[A-Z])|(?<=[^\W\d_])(?=\d)|(?<=\d)(?=[^\W\d_])", " ", folded)
    return re.sub(r"[\W_]+", " ", spaced)


def _ascii_words(name: str) -> str:
    """Every character outside ASCII letters and digits → a space, so a refused word glued
    to a letter of another script (`éShare`) still stands alone."""
    return re.sub(r"[^0-9A-Za-z]+", " ", _as_words(name))


def _refused_name(name: str) -> bool:
    """Refused if the raw name, its read-out form or its word split asks for a refused action;
    a name carrying hidden characters (soft hyphens, zero-width) is refused outright."""
    read_out = step_name(name)
    if not visible_text(name):
        return True
    forms = (name, read_out, _as_words(read_out), _ascii_words(read_out))
    return any(refused_site_intent(form) for form in forms)


def _refuse_named_site_actions(data: dict[str, Any]) -> None:
    """Part names (STEP file stems, body names) are read into the step's text: one that asks
    for what an Onshape step may never do is refused before any card (Phase 4 security M1)."""
    try:
        names = plan_names(parse_plan(data))
    except PlanValidationError:
        return  # _onshape_plan reports the validation error
    if any(_refused_name(name) for name in names):
        raise ToolException(
            "A part name in the plan asks for something a browser step may not do (share, "
            "delete, export, publish or change permissions); rename the part or its STEP file",
            code=ToolErrorCode.INVALID_ARGS,
        )


def _anchors(data: dict[str, Any]) -> tuple[str, ...]:
    """The existing parts a plan is built onto, read before its staging ops are dropped."""
    try:
        return anchor_names(parse_plan(data))
    except PlanValidationError:
        return ()
