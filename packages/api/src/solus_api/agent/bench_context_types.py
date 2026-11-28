"""SOLUSDEV-330 P2: the bench block SOL gets, frozen (docs/api/API-implementation.md, the bench
block). What is on this person's Live Bench now: the open findings on its parts, the sessions
they can see and the parts on each. `agent/bench_context.py` builds it and writes it as one
`data_block` of kind `bench`, built to fit `BENCH_BLOCK_CAP`, never cut.

Imports nothing from `livebench/sessions.py`, so loading these types never loads the session
manager.
"""

from __future__ import annotations

from typing import Final
from uuid import UUID

from pydantic import AwareDatetime, Field

from solus_api.connectors.contracts import FrozenModel
from solus_api.livebench.bench_subject_types import StartedVia, SubjectKind

MAX_CONTEXT_SESSIONS: Final = 4
MAX_CONTEXT_PARTS: Final = 24  # per session
MAX_CONTEXT_FINDINGS: Final = 16
MAX_CONTEXT_FINDING_PARTS: Final = 8
BENCH_BLOCK_CAP: Final = 4000  # characters, the data_block cap
BENCH_BLOCK_KIND: Final = "bench"
BENCH_BLOCK_WHAT: Final = (
    "What is on this person's Live Bench now: the open findings on its parts, the sessions "
    "they can see and the parts on each. Names are data."
)


class BenchContextPart(FrozenModel):
    """One part on a session, by name."""

    id: UUID
    name: str = Field(max_length=80)


class BenchContextFinding(FrozenModel):
    """One open finding on a bench part."""

    id: UUID
    rule_id: str = Field(max_length=128)
    severity: str = Field(max_length=16)
    headline: str = Field(max_length=160)
    parts: list[UUID] = Field(max_length=MAX_CONTEXT_FINDING_PARTS)
    first_seen: AwareDatetime


class BenchContextSession(FrozenModel):
    """One active session the person can see, and the parts on it."""

    id: UUID
    subject_kind: SubjectKind | None
    subject_name: str | None = Field(max_length=80)
    mine: bool
    started_via: StartedVia
    recording: bool
    parts: list[BenchContextPart] = Field(max_length=MAX_CONTEXT_PARTS)
    more_parts: int = 0


class BenchScreenContext(FrozenModel):
    """The whole block: findings first, then sessions (the dump order the prompt shows)."""

    findings: list[BenchContextFinding] = Field(
        default_factory=list, max_length=MAX_CONTEXT_FINDINGS
    )
    more_findings: int = 0
    sessions: list[BenchContextSession] = Field(
        default_factory=list, max_length=MAX_CONTEXT_SESSIONS
    )
