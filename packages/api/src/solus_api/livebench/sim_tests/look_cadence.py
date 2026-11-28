"""The seam to P7's look cadence (SOLUSDEV-330 P9-11, spec 1.10).

A sim test arms the cadence when it starts and disarms it when it is judged. P7's scheduler, once
wired, is `deps.looks` and answers `set_test_running(project_id, session_id, on, until=None) ->
bool`; until then `deps` has no such attribute and the no-op stands in. `until` is the arm's end
(the test's mark's expiry; None: no end). Read through `getattr`, so the same code reaches the
scheduler once it lands, and nothing of P7's is imported here."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Protocol
from uuid import UUID

logger = logging.getLogger("solus.livebench.sim_tests.cadence")


class LookCadence(Protocol):
    def set_test_running(
        self, project_id: UUID, session_id: UUID, on: bool, until: datetime | None = None
    ) -> bool: ...


class NoLookCadence:
    """The cadence until P7's scheduler is wired: it arms nothing."""

    def set_test_running(
        self, project_id: UUID, session_id: UUID, on: bool, until: datetime | None = None
    ) -> bool:
        return False


def look_cadence(deps: object) -> LookCadence:
    """`deps.looks` when it has a callable `set_test_running`, else the no-op."""
    looks = getattr(deps, "looks", None)
    if looks is not None and callable(getattr(looks, "set_test_running", None)):
        found: LookCadence = looks
        return found
    return NoLookCadence()


def set_cadence(
    cadence: LookCadence,
    project_id: UUID,
    session_id: UUID,
    on: bool,
    *,
    until: datetime | None = None,
) -> None:
    """Arm (`on`, to end at `until`) or disarm the cadence; its answer is ignored and it never
    raises."""
    try:
        cadence.set_test_running(project_id, session_id, on, until=until)
    except Exception as exc:  # noqa: BLE001 — the seam never fails a test's start or judge
        logger.warning(
            "look cadence refused project_id=%s session_id=%s on=%s error=%s",
            project_id,
            session_id,
            on,
            type(exc).__name__,
        )
