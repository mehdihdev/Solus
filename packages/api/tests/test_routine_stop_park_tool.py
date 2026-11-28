"""SOLUSDEV-330 Y5 (M2 review r5, finding 1) through the real tool: a Run's Stop that lands while
the approved routine's running card is being parked stops the runner, and the tool answers with
the stopped words; its Run is closed `stopped`. The rig is onboarding's
(`test_hardware_run_routine`, imported, not edited): a fake runner, faked Run calls. Nothing moves.
"""

# ruff: noqa: F401, F811 — the rig's fixtures are imported into this namespace for pytest to find
from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from hardware_host_rig import hc_identity, hc_room
from solus_api.agent.tools import hardware_routine as hr
from solus_api.hardware.routines import ROUTINES, STOPPED_WORDS
from solus_api.livebench.runs import routine_stop
from test_hardware_run_routine import (
    Rig,
    _approve,
    _clean_registry,
    _said,
    conversation_of,
    park,
    rig,
    rlocal,
)

_TY5T_WAIT_S = 10.0


async def test_a_runs_stop_while_the_running_card_parks_stops_the_routine_and_says_so(
    engine: Any, rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    parking, let_park = asyncio.Event(), asyncio.Event()
    real_park = hr._Callbacks.park  # noqa: SLF001

    async def held(self: Any, op: Any) -> Any:
        parking.set()
        await asyncio.wait_for(let_park.wait(), timeout=_TY5T_WAIT_S)
        return await real_park(self, op)

    monkeypatch.setattr(hr._Callbacks, "park", held)  # noqa: SLF001
    await conversation_of(rig.w)
    parked = await park(engine, rig, rig.args())
    task = asyncio.ensure_future(
        _approve(engine, rig.registry(engine), parked, rig.w.project.id, rig.w.owner.id)
    )
    try:
        await asyncio.wait_for(parking.wait(), timeout=_TY5T_WAIT_S)
        (reserved,) = ROUTINES._reserved.values()  # noqa: SLF001
        await routine_stop.stop_routines_of(uuid.UUID(reserved.run_id), rig.w.project.id)
    finally:
        let_park.set()
    result = await asyncio.wait_for(task, timeout=_TY5T_WAIT_S)

    assert not result.ok and STOPPED_WORDS in _said(result)
    # halted at the Stop itself, and again (a no-op) at attach's re-check (M2 review round 6)
    assert set(rig.local.handle.stops) == {"stopped"}
    assert ROUTINES._ops == {} and ROUTINES._reserved == {}  # noqa: SLF001
    assert ROUTINES.ending() == {}
    reasons = [s["end_reason"] for s in rig.stops]
    assert reasons and set(reasons) == {"stopped"}
