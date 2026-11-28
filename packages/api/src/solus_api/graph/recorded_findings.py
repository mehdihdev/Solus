"""The recorded rule (SOLUSDEV-330 P6, decision 37 "Recording view only"; docs/api/findings.md
§2a): a finding raised while a recording is judged offline is read only by a read that names the
recording. Its one home: the findings reads (`graph/findings.py`) and the graph-node scope
(`graph/read_scope.py`) apply the clause; the live bench's by-id reads and Resolve apply the test.

A finding is recorded when its evidence holds the JSON boolean `true` under `RECORDED_KEY`, as
the window evaluator writes it for a recorded view (`_finding_evidence`); its `session_id` is the
run's id. Anything else (no key, `false`, the string `"true"`) is not recorded."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

from sqlalchemy import and_, not_, or_
from sqlalchemy.sql.elements import ColumnElement

from solus_api.graph import kinds
from solus_api.models import GraphEntity

#: The evidence key the window evaluator writes for a recorded view (a test pins they agree).
RECORDED_KEY: Final = "recorded"
#: Resolve's 409: Resolve files an errors entry and an Activity row that every member reads.
RECORDED_RESOLVE_REFUSED: Final = "A finding from a recording is dismissed, not resolved."


def recorded_finding_clause(run: UUID | None = None) -> ColumnElement[bool]:
    """`run` None: every row but a recorded finding (a row of another kind passes on its kind).
    `run` given: only that run's recorded findings. Bound values only (JSONB containment)."""
    if run is None:
        return or_(
            GraphEntity.kind != kinds.FINDING,
            not_(GraphEntity.attrs.contains({"evidence": {RECORDED_KEY: True}})),
        )
    return and_(
        GraphEntity.kind == kinds.FINDING,
        GraphEntity.attrs.contains({"evidence": {RECORDED_KEY: True, "session_id": str(run)}}),
    )


def is_recorded_finding(attrs: Mapping[str, Any] | None) -> bool:
    """The same test on a row already read."""
    evidence = (attrs or {}).get("evidence")
    return isinstance(evidence, Mapping) and evidence.get(RECORDED_KEY) is True
