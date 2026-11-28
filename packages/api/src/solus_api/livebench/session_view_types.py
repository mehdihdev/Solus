"""What a robot session's window evaluator reads (SOLUSDEV-330 P6-03: moved whole out of
`sessions.py`, which still imports and answers it, to make room for `recorded`)."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID


@dataclass(frozen=True)
class SessionView:
    """What a robot session's window evaluator reads (SOLUSDEV-321 P2-T3): the ids that bind the
    session — server-side, never anything a packet claims — and, LIVE as its packets resolve,
    each part with the event time of the first sample the session saw on each of its channels."""

    project_id: UUID
    session_id: UUID
    robot_entity_id: UUID
    owner_user_id: UUID | None
    parts: Mapping[UUID, Mapping[str, datetime]]
    #: SOLUSDEV-322 P5-T3: a simulated session — its findings say so in their evidence.
    sim: bool = False
    #: SOLUSDEV-330 P1, LIVE: each resolved part → the root it is judged under (its robot, else
    #: itself). `robot_entity_id` is the declared root, else the root of the first resolved part.
    roots: Mapping[UUID, UUID] = field(default_factory=dict)
    #: the evaluator hands it a `SessionChecks`; the session keeps the latest
    checks: Callable[[Any], None] | None = None
    #: called with a `ModelCallKind` for each model call made for the session
    ledger: Callable[[str], None] | None = None
    #: SOLUSDEV-330 P6: a recording judged offline (recording_judge.py): its findings say so.
    recorded: bool = False

    def root_of(self, part_id: UUID) -> UUID:
        """The root a part is judged under; a part the mapping does not name is the session's."""
        return self.roots.get(part_id, self.robot_entity_id)
