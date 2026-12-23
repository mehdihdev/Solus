"""One reply, many edits to one design file (SOLUSDEV-341).

Every KiCad write names the fingerprint of the file it was planned against, and the KiCad server
refuses it when the file no longer matches. So the second of two edits sent together was always
stale: the first had just changed the file. This carries the fingerprint across the turn's OWN
writes. The server's check is unchanged and still decides: a change by anyone else, in KiCad or on
disk, leaves a file that matches no fingerprint known here, and the write is refused as before.
"""

from dataclasses import dataclass, field

from solus_api.agent.tools.shapes import ToolCall, ToolResult
from solus_api.bridge.allowlist import is_kicad_design_write

_FINGERPRINT = "expected_fingerprint"
_PATHS = ("schematic_path", "board_path")


def _target(call: ToolCall) -> tuple[str, str] | None:
    """The file a design write changes, as the call names it, and the fingerprint it expects."""
    if not is_kicad_design_write(call.tool):
        return None
    # A board write may also name the schematic it reads; the board is what it changes.
    path = next((call.args[key] for key in reversed(_PATHS) if key in call.args), None)
    expected = call.args.get(_FINGERPRINT)
    if not isinstance(path, str) or not isinstance(expected, str):
        return None
    return path, expected


@dataclass
class DesignChain:
    """The turn's own writes: for each file and fingerprint, the one its write left behind."""

    _next: dict[tuple[str, str], str] = field(default_factory=dict)

    def carry(self, call: ToolCall) -> ToolCall:
        """`call`, expecting the file as this turn's own writes left it."""
        target = _target(call)
        if target is None:
            return call
        path, expected = target
        while (following := self._next.get((path, expected))) is not None:
            expected = following
        if expected == target[1]:
            return call
        return call.model_copy(update={"args": {**call.args, _FINGERPRINT: expected}})

    def note(self, call: ToolCall, result: ToolResult) -> None:
        """Record what a write that ran left behind; a preview or a failure leaves nothing."""
        target = _target(call)
        if target is None or not result.ok or not isinstance(result.value, dict):
            return
        after = result.value.get("after_fingerprint")
        if result.value.get("dry_run") is False and isinstance(after, str) and after != target[1]:
            # The file is at `after` now, so nothing follows it: put back to an earlier state, it
            # has no older successor, and the links can never form a loop.
            self._next = {
                key: value for key, value in self._next.items() if key != (target[0], after)
            }
            self._next[target] = after
