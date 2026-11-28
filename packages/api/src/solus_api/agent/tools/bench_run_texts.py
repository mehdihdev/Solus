"""SOLUSDEV-330 P6-04 — the words of SOL's four bench run reads (`bench_run_tools`): each tool's
description, as the model reads it, and the line each says while it works. Moved out of
`bench_run_tools.py` unchanged so that module stays under its size cap."""

from __future__ import annotations

from typing import Any, Final

from solus_api.agent.tools.tool import InProcessTool

#: Each tool's working line.
LISTING_LINE: Final = "Listing recorded sessions"
OPENING_LINE: Final = "Opening the recording"
COMPARING_LINE: Final = "Comparing two recordings"
CHECKING_LINE: Final = "Checking what changed between recordings"
LIST_TEXT: Final = (
    "The recorded bench sessions (runs) the person may see, newest first: each run's id, name, "
    "status, origin, times, what it is of (subject: a robot, a part, parts or a recording, its "
    "root and how many parts it recorded), packet and drop counts, and whether it is its "
    "subject's baseline. With subject_id, the runs of that robot or part: a robot's run is "
    "listed for each part it recorded. The first row holds next_cursor when there are more; "
    "pass it back as cursor. Comparing, asking what changed and setting a baseline all work "
    "from these runs."
)
OPEN_TEXT: Final = (
    "One recorded run by id. Without part_ids: its summary (what it is of, its parts by name, "
    "packet and drop counts, the baseline flag, up to 16 of its findings, whether the capture "
    "was truncated), no samples. With part_ids: those parts' signals as a window, each series "
    "in at most points buckets (the low and high of each; t_ms from the run's start, or from "
    "t0 when the first row has one), optionally only some signals, only from_ms to to_ms. The "
    "detail is read from the full-rate recording when the run kept one, else from its sample. "
    "Series that do not fit are counted in more; ask for fewer parts or signals to see them. "
    "A recording opened from a file also lists its channels: raw ones have no part, and "
    "looks_like names parts they may belong to (bench.map_channel maps one)."
)
COMPARE_TEXT: Final = (
    "Compare two recorded runs of one robot or part, baseline_id against candidate_id, or one "
    "run against a simulation's expectation (sim_result_id, with that run as both ids): config "
    "changes, signal divergences, finding deltas, clamp attributions and what could not be "
    "compared. The first row counts each list and what was left out. Two runs need an earlier "
    "session: find it with bench.list_runs, never guess an id."
)
CHANGED_TEXT: Final = (
    "What changed between two recorded sessions: give run_id and other_run_id, or subject_id "
    "with from and to (ISO 8601 times, UTC without an offset; each picks the newest run of that "
    "robot or part that started at or before it). It reports firmware builds, code commits, CAD "
    "revisions, config versions, entity revisions with the data keys that changed, parts added "
    "and removed and device ids, and only what both runs recorded. Everything else is listed "
    "under not_recorded: say it was not recorded, never that it did not change."
)


class WorkingRead(InProcessTool):
    """A bounded read that says what it is doing (`cards.working_line`): a fixed line in Solus's
    own words, never a value of the model's."""

    def __init__(self, tool: InProcessTool, line: str) -> None:
        super().__init__(tool.descriptor, tool.invoke)
        self.line = line

    def working(self, args: dict[str, Any]) -> str:
        return self.line
