"""Code-owned Build authorization; advertised tool metadata cannot opt into it."""

from __future__ import annotations

import hashlib
import json
import logging
from copy import deepcopy
from typing import Any

from solus_api.agent.command_auto import (
    AUTO_COMMAND_TOOL,
    AUTO_INPUT_TOOL,
    AUTO_TOOLS,
    SYSTEM_SCOPE,
    auto_judge,
    confinement_refused,
)
from solus_api.agent.confirmations import _build_preview, validate_tool_arguments

# ADR-040 §5: a row with this label defers an owned routine to the card (one definition,
# shared with the simulator wrappers' per-call hooks).
from solus_api.agent.dynamic_gate import APPROVAL_REQUIRED_LABEL
from solus_api.agent.modes import ActionMode
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolCall, ToolError, ToolErrorCode, ToolResult
from solus_api.agent.tools.tool import Tool

logger = logging.getLogger("solus.agent.execution_policy")


def _plan_changed(result: ToolResult) -> bool:
    """The adapter's snapshot refusal: the plan moved between preview and run (nothing ran)."""
    return result.error is not None and result.error.code is ToolErrorCode.UNAUTHORIZED


_AUTHORITY = object()
_ONSHAPE = frozenset(
    {
        "onshape.create_circle_sketch",
        "onshape.extrude_cut",
        "onshape.set_variable",
        "onshape.update_feature",
        "onshape.insert_part",
        "onshape.create_face_mate_connector",
        "onshape.create_circle_mate_connector",
        "onshape.create_fastened_mate",
        "onshape.restore_fastened_pose",
        "onshape.create_revolute_mate",
    }
)

# Reviewed native schemas, canonical JSON SHA256. A fork schema change requires
# review before automatic execution; it cannot expand its own authority.
_BRIDGE_SCHEMAS = {
    "kicad.set_symbol_property": "fe54d27bb16d416c581bd0e935214c727494cb19dde9118087f3a2b68ef95460",
    "kicad.create_schematic": "1abaefefb6d7b3d1ce1991a6f3cd9ae0866dbd5fb0e25b8d258967b624069697",
    "kicad.add_symbol": "5fefa1e99937b7296ba450416560c3dba64463169278ef49d5644b905c601069",
    "kicad.add_wire": "5e6e4a48cc7945f30ca4e991d6957455bf12b97cfa3369bd084819f4f8711b3a",
    "kicad.add_net_label": "a33b8244417c825119c92bbf85cb2ef83dd4063af4eeb948ff2cc57dc3b50b49",
    "kicad.mark_no_connect": "17ad67f23274702a4adf46d6a03f140a7465c8fa448dfd4d79f379be357bff81",
    # SOLUSDEV-330 board writes (ADR-040 amendment 2), hashed from the fork's advertised schemas.
    # Ratified in chat 2026-12-01: like the sheet writes, Build runs them without a card when the
    # board is closed; an open board's preview asks for approval, so it keeps its card.
    "kicad.sync_board_from_schematic": (
        "14d987d1b241f3df608319ed21b6bfe430d5ab542885a25fc36d980dacc66eb6"
    ),
    "kicad.set_board_outline": "72ba4e1eab3c4bbbf15f1472c27b032572b39821c741cbf7f80d795930630711",
    "kicad.place_footprints": "9b697d638b5a1d23933e0fbcdb263d730666e6303a6f2b677ff358b6e0429f86",
    "kicad.add_tracks": "25bfb08e0078f9bfdc03392e1aa67ce95c225d5c87221678fa7c5534b35f6f1a",
    "kicad.add_zone": "8bab677cec25ea7c288952161a64dbf71743ff768bbd1b0873895d289ebe7e2f",
    "code.git_commit": "4e10d162cd7921a0ea88d7b2440421d2818da182c2d82cc0b07ad863d4195665",
}
#: SOLUSDEV-331 (ADR-045, ADR-047): the design writes ALWAYS park for the user's card, in Build
#: mode as in Guide. Code-owned and checked before any schema match, so a later edit to the table
#: above cannot quietly hand them Build authority.
_NEVER_AUTO_RUN = frozenset(
    {"freecad.build_design", "freecad.save_document", "onshape.build_design"}
)
#: Reviewed KiCad writes whose fork commits nothing when `dry_run` is true
#: (`development/common.finish`); their schemas are pinned above. Only these may run
#: the model's own dry run without the card their live preview asks for.
_DRY_RUN_WRITES_NOTHING = frozenset(name for name in _BRIDGE_SCHEMAS if name.startswith("kicad."))


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def register_owned_routine(tool: Tool, *, family: str) -> None:
    """Called only by trusted assembly, after scope and implementation binding."""
    from solus_api.agent.tools.machine_writes import MachineWriteTool
    from solus_api.bridge.tool import BridgeTool
    from solus_api.connectors.onshape_confirmation import ConfirmedOnshapeTool
    from solus_api.services.code_environment_adapter import PlannedTool

    name = tool.descriptor.name
    eligible = (
        (family == "onshape" and type(tool) is ConfirmedOnshapeTool and name in _ONSHAPE)
        or (family == "machine" and type(tool) is MachineWriteTool and name == "machine.write_file")
        # §10.1/§11.2: the plan-snapshot `code.exec` and `code.process_input`
        # ONLY, never as a blanket routine — `prepare` re-judges every call
        # (`auto_judge`; program_scope for exec, a waiting process for input).
        or (family == "command" and type(tool) is PlannedTool and name in AUTO_TOOLS)
    )
    if name in _NEVER_AUTO_RUN:
        return
    if family == "bridge" and type(tool) is BridgeTool and name in _BRIDGE_SCHEMAS:
        digest = hashlib.sha256(_canonical(tool.descriptor.params).encode()).hexdigest()
        eligible = digest == _BRIDGE_SCHEMAS[name]
    if (
        eligible
        and tool.descriptor.requires_confirmation
        and getattr(tool, "requires_complete_preview", False) is True
        and callable(getattr(tool, "preview", None))
    ):
        owned: Any = tool
        owned._build_authority = _AUTHORITY, _canonical(tool.descriptor.model_dump())


def _refuse(
    call: ToolCall, message: str, code: ToolErrorCode = ToolErrorCode.UNAUTHORIZED
) -> ToolResult:
    return ToolResult.failure(call.call_id, ToolError(code=code, message=message, retryable=False))


def _scope_withheld(tool: Tool, args: dict[str, Any]) -> str | None:
    """Why the plan's scope was dropped (`not_confinable`, `not_isolated`), else None."""
    reader = getattr(tool, "scope_withheld", None)
    why = reader(args) if callable(reader) else None
    return why if isinstance(why, str) else None


def _program_scope(tool: Tool, args: dict[str, Any]) -> str | None:
    """The plan-snapshot's `program_scope` for `args` (PlannedTool), else None."""
    reader = getattr(tool, "program_scope", None)
    scope = reader(args) if callable(reader) else None
    return scope if isinstance(scope, str) else None


class BuildExecutionPolicy:
    """One turn's authorizations; consuming before await prevents parallel replay."""

    def __init__(
        self,
        registry: ToolRegistry,
        mode: ActionMode,
        *,
        force_confirmation: bool = False,
        enter_only_process: str | None = None,
    ) -> None:
        self.registry = registry
        self.mode = mode
        self._force_confirmation = force_confirmation
        #: A wake turn (§11.2, Phase 4 M1) forces every card except a bare Enter to the process
        #: that woke it, which still passes `auto_judge` and the two-preview waiting check below.
        #: The caller sets it only when the wake alone forced the turn, never over a surface's
        #: own review-only flag; an Enter to any other process parks a card.
        self._enter_only_process = enter_only_process
        self._consumed: set[str] = set()
        self._consumed_ids: set[str] = set()
        #: Command keys whose plan kept the card (§10.1): later identical calls
        #: go straight to the gate, never to "already attempted".
        self._deferred: set[str] = set()
        self.executed_calls: set[str] = set()
        self._keys: dict[str, str] = {}  # call_id -> consumed key, for `finish`

    def _enter_exempt(self, call: ToolCall) -> bool:
        return (
            self._enter_only_process is not None
            and call.tool == AUTO_INPUT_TOOL
            and call.args.get("process_id") == self._enter_only_process
            and auto_judge(call.tool, call.args)
        )

    async def prepare(self, call: ToolCall) -> bool | ToolResult:
        from solus_api.agent.firmware_recipe import routed_by_firmware
        from solus_api.agent.tools.apply_sim_change import routed_by_simulation

        # Review-only requests retain the normal central confirmation gate,
        # including for tools otherwise eligible for automatic Build execution.
        # So does a routine `simulate` routed this turn to (SOLUSDEV-321 R115):
        # the person asked to simulate, not to run a routine. And so does the
        # write a firmware recipe routed this turn to (P6, R134): the person
        # asked for firmware, not for a write.
        forced = (
            (self._force_confirmation and not self._enter_exempt(call))
            or routed_by_simulation(call.tool)
            or routed_by_firmware(call.tool)
        )
        tool = None if forced else self._owned(call)
        if tool is None:
            return False
        command = call.tool == AUTO_COMMAND_TOOL
        # §10.1/§11.2: judged per call BEFORE anything is planned; a risky,
        # denied, text-carrying or oddly shaped call goes to the card.
        if call.tool in AUTO_TOOLS and not auto_judge(call.tool, call.args):
            return False
        claimed = self._claim(tool, call)
        if not isinstance(claimed, str):
            return claimed
        # Same-task previews preserve scoped adapter ContextVar bindings. The
        # second observation must match the first; invoke checks native state too.
        quota_failures: list[str] = []
        before = await _build_preview(
            tool, deepcopy(call.args), force_complete=True, quota_failures=quota_failures
        )
        scopes = [_program_scope(tool, call.args)]
        whys = [_scope_withheld(tool, call.args)]
        if not before:
            return _refuse(
                call,
                quota_failures[0]
                if quota_failures
                else "The complete routine preview is unavailable. Nothing was executed.",
                ToolErrorCode.UNAVAILABLE,
            )
        after = await _build_preview(
            tool, deepcopy(call.args), force_complete=True, quota_failures=quota_failures
        )
        scopes.append(_program_scope(tool, call.args))
        whys.append(_scope_withheld(tool, call.args))
        if quota_failures:
            return _refuse(call, quota_failures[0], ToolErrorCode.UNAVAILABLE)
        if not after or before != after:
            return _refuse(
                call,
                "The routine changed during validation. "
                "Nothing was executed; inspect current state.",
            )
        # A reviewed KiCad call the model itself made with dry_run=True writes nothing, so
        # the approval row (a live KiCad sheet always shows it) belongs to the real write.
        dry_run = call.tool in _DRY_RUN_WRITES_NOTHING and call.args.get("dry_run") is True
        if not dry_run and any(row.get("label") == APPROVAL_REQUIRED_LABEL for row in before):
            self._deferred.add(claimed)
            return False
        if command and scopes != [SYSTEM_SCOPE, SYSTEM_SCOPE]:
            # A workspace (or unknown) program is project code: it keeps its card. A system
            # program the server cannot confine (§3.1) keeps it too; the log says which.
            self._deferred.add(claimed)
            # The scope that kept the card; None means unconfinable or unscoped.
            # Scope and reason come from the SAME preview, so the log never mixes two.
            i = next((i for i, c in enumerate(scopes) if c != SYSTEM_SCOPE), 0)
            scope = scopes[i]
            reason = "scope" if scope else whys[i] or "no_scope"
            logger.info(
                "build kept the card tool=%s call_id=%s reason=%s scope=%s",
                call.tool,
                call.call_id,
                reason,
                scope or "none",
                extra={"tool": call.tool, "call_id": call.call_id, "reason": reason},
            )
            return False
        self._keys[call.call_id] = claimed
        return True

    def _owned(self, call: ToolCall) -> Tool | None:
        tool = next(
            (tool for tool in self.registry.tools() if tool.descriptor.name == call.tool), None
        )
        if self.mode is not ActionMode.DO or tool is None:
            return None
        authority = getattr(tool, "_build_authority", None)
        if authority != (_AUTHORITY, _canonical(tool.descriptor.model_dump())):
            return None
        return tool

    def _claim(self, tool: Tool, call: ToolCall) -> str | bool | ToolResult:
        """Validate and consume the call BEFORE any await; the consumed key, or
        False (back to the gate) / a refusal."""
        invalid = validate_tool_arguments(tool.descriptor, call.args)
        if invalid:
            return _refuse(call, "Invalid routine arguments.", ToolErrorCode.INVALID_ARGS)
        try:
            key = _canonical({"tool": call.tool, "args": call.args})
        except (TypeError, ValueError):
            return _refuse(call, "Invalid routine arguments.", ToolErrorCode.INVALID_ARGS)
        if key in self._deferred:
            return False  # already sent to the card once; the gate dedups it
        if key in self._consumed or call.call_id in self._consumed_ids:
            return _refuse(
                call,
                "This Build action was already attempted. "
                "Inspect its outcome; do not retry automatically.",
            )
        self._consumed.add(key)
        self._consumed_ids.add(call.call_id)
        return key

    def execution_started(self, call: ToolCall) -> None:
        self.executed_calls.add(call.call_id)
        logger.info(
            "build action authorized tool=%s call_id=%s authorization_origin=build_policy",
            call.tool,
            call.call_id,
        )

    def finish(self, result: ToolResult) -> ToolResult:
        key = self._keys.pop(result.call_id, None)
        if key is not None and (confinement_refused(result) or _plan_changed(result)):
            # Nothing ran: SOL's next identical proposal parks its card, not "already attempted".
            self._consumed.discard(key)
            self._deferred.add(key)
        if result.error is not None and result.error.retryable:
            return result.model_copy(
                update={"error": result.error.model_copy(update={"retryable": False})}
            )
        return result
