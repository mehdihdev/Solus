"""Plans SOL has dry-run, per user (ADR-041 amendment 2026-12-06).

SOL may drive Onshape's UI only for a plan `design.dry_run` checked against the local STEP files.
The key is the plan as it was checked, its local staging included: `import_step` and `place` set
the scene the fit is judged against, so a re-check without the part a plate mounts onto is not a
check of the plan with it (SOLUSDEV-332 Phase 4 H1). Only `save`, the title and the document
name are ignored. A record expires after `ttl_seconds`, and the oldest is dropped past
`max_entries`.
"""

from __future__ import annotations

import time
import uuid
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import Final

from solus_contracts.design.fingerprint import plan_fingerprint
from solus_contracts.design.models import DesignPlan

TTL_SECONDS: Final = 1800.0
MAX_ENTRIES: Final = 512
_STAGING_OPS: Final = frozenset({"import_step", "place", "save"})


def build_ops(plan: DesignPlan) -> DesignPlan:
    """The plan with only the ops Onshape builds (the local staging ops dropped)."""
    return replace(plan, ops=tuple(op for op in plan.ops if op.OP not in _STAGING_OPS))


def checked_key(plan: DesignPlan) -> str:
    """The fingerprint of the plan as checked: every op but `save`, with no title or document."""
    ops = tuple(op for op in plan.ops if op.OP != "save")
    return plan_fingerprint(replace(plan, ops=ops, title="", document=""))


@dataclass(frozen=True)
class CheckedPlan:
    checked_at: float
    warnings: tuple[str, ...]


class CheckedPlans:
    # ponytail: process-local, like drive_lease beside it; Redis (SET + TTL) when the API goes
    # multi-instance.
    def __init__(
        self,
        *,
        ttl_seconds: float = TTL_SECONDS,
        max_entries: int = MAX_ENTRIES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl = ttl_seconds
        self._max = max_entries
        self._clock = clock
        self._entries: OrderedDict[tuple[uuid.UUID, str], CheckedPlan] = OrderedDict()

    def record(self, user_id: uuid.UUID, plan: DesignPlan, warnings: Iterable[str]) -> None:
        key = (user_id, checked_key(plan))
        self._entries.pop(key, None)
        self._entries[key] = CheckedPlan(self._clock(), tuple(warnings))
        while len(self._entries) > self._max:
            self._entries.popitem(last=False)

    def lookup(self, user_id: uuid.UUID, plan: DesignPlan) -> CheckedPlan | None:
        key = (user_id, checked_key(plan))
        found = self._entries.get(key)
        if found is None or self._clock() - found.checked_at > self._ttl:
            return None
        return found


CHECKED: Final = CheckedPlans()

__all__ = ["CHECKED", "CheckedPlan", "CheckedPlans", "build_ops", "checked_key"]
