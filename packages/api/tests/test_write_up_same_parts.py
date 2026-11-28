"""SOLUSDEV-330 P4 review W1.1 (entry 501, live pass 2 step 2.1): the write-up compares a
session only with an earlier one of the same parts.

The partner is the newest earlier recorded session, stopped, readable by the writer and
comparable, whose set of part ids equals this session's. A newer session of only one of its
parts is passed over; with no session of the same parts there is no comparison and no
what-changed block. A robot's sessions compare as before when their parts are the same.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from solus_api.graph import kinds
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import PartEvidence
from solus_api.models import GraphEntity
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_run_tools import _brt_entity
from test_run_subject import _hide
from test_write_up import _twu_file, _twu_finding, _twu_part, _TwuRig
from test_write_up import twu as twu

_TWS_PART_COUNT = 7


async def _tws_parts(rig: _TwuRig, db: AsyncSession) -> list[PartEvidence]:
    """Seven parts, in the order of their ids: the first is the one a parts session's earlier
    runs are listed by."""
    parts = [await _twu_part(rig, db, f"part{index}") for index in range(_TWS_PART_COUNT)]
    return sorted(parts, key=lambda part: part.entity_id)


async def _tws_lone(rig: _TwuRig, db: AsyncSession, part: PartEvidence, *, at: int) -> uuid.UUID:
    """A one-part session of `part` on another device (so a what-changed row would state it)."""
    moved = part.model_copy(update={"device_id": f"{part.device_id}-moved"})
    return await _twu_file(rig, db, [moved], at=at)


async def test_a_newer_session_of_one_part_is_passed_over_for_the_same_parts(
    twu: _TwuRig, db: AsyncSession
) -> None:
    parts = await _tws_parts(twu, db)
    same = await _twu_file(twu, db, parts, at=0)
    await _tws_lone(twu, db, parts[0], at=30)
    session = await _twu_file(
        twu, db, parts, at=60, findings=[_twu_finding(parts[3].entity_id, "part3 ran hot")]
    )

    written = await twu.write(twu.writer(None), session)

    assert written.compared_with == same
    assert written.blocks.comparison is not None
    assert written.blocks.comparison[0].text == (
        "Compared with Session at 0: 1 new, 0 cleared, 0 persisting findings."
    )


async def test_with_no_session_of_the_same_parts_there_is_no_comparison_or_what_changed(
    twu: _TwuRig, db: AsyncSession
) -> None:
    parts = await _tws_parts(twu, db)
    await _tws_lone(twu, db, parts[0], at=0)
    session = await _twu_file(twu, db, parts, at=60)

    written = await twu.write(twu.writer(None), session)

    assert written.compared_with is None
    assert (written.blocks.comparison, written.blocks.what_changed) == (None, None)


async def test_a_robots_second_session_of_the_same_parts_compares_and_one_more_part_does_not(
    twu: _TwuRig, db: AsyncSession
) -> None:
    robot = await _brt_entity(db, twu.project, "arm", kinds.PHYSICAL_ROBOT)
    elbow, wrist = await _twu_part(twu, db, "elbow"), await _twu_part(twu, db, "wrist")
    gripper = await _twu_part(twu, db, "gripper")
    first = await _twu_file(twu, db, [elbow, wrist], at=0, robot=robot)
    second = await _twu_file(twu, db, [elbow, wrist], at=30, robot=robot)
    grown = await _twu_file(twu, db, [elbow, wrist, gripper], at=60, robot=robot)
    writer = twu.writer(None)

    again = await twu.write(writer, second)
    more = await twu.write(writer, grown)

    assert again.compared_with == first and again.blocks.comparison is not None
    assert (more.compared_with, more.blocks.comparison, more.blocks.what_changed) == (
        None,
        None,
        None,
    )


_TWS_LONE_COUNT = 40


async def test_many_newer_sessions_of_one_part_cost_no_load_and_the_same_parts_are_found(
    twu: _TwuRig, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review round 5, X1.3: a listed session whose stored subject does not hold every part of
    this one cannot match; its manifest is never loaded."""
    parts = await _tws_parts(twu, db)
    same = await _twu_file(twu, db, parts, at=0)
    lone = {await _twu_file(twu, db, [parts[0]], at=1 + n) for n in range(_TWS_LONE_COUNT)}
    session = await _twu_file(twu, db, parts, at=60)
    loaded: list[uuid.UUID] = []
    real = run_store.load

    async def counted(session: AsyncSession, artifacts: Any, entity: GraphEntity, *a: Any) -> Any:
        loaded.append(entity.id)
        return await real(session, artifacts, entity, *a)

    monkeypatch.setattr(run_store, "load", counted)

    written = await twu.write(twu.writer(None), session)

    assert written.compared_with == same
    assert not lone & set(loaded)


async def test_a_teammate_reads_the_comparison_with_the_session_of_the_same_parts(
    twu: _TwuRig,
    db: AsyncSession,
    client: AsyncClient,
    bob_headers: dict[str, str],
) -> None:
    """The per-viewer read is as before: a teammate who may read the earlier session is shown
    the stored comparison."""
    parts = await _tws_parts(twu, db)
    same = await _twu_file(twu, db, parts, at=0)
    await _tws_lone(twu, db, parts[0], at=30)
    session = await _twu_file(twu, db, parts, at=60)
    await twu.write(twu.writer(None), session)

    his = await client.get(twu.team.url("bench", "runs", str(session)), headers=bob_headers)

    assert his.status_code == 200, his.text
    shown = his.json()["data"]["write_up"]
    assert shown["compared_with"] == str(same)
    assert shown["blocks"]["comparison"][0]["text"].startswith("Compared with Session at 0:")


async def test_a_teammates_write_up_compares_across_a_part_hidden_from_them(
    twu: _TwuRig,
    db: AsyncSession,
    client: AsyncClient,
    bob_headers: dict[str, str],
) -> None:
    """Review round 6: the reader's hidden parts leave this session's set before a listed session
    is passed over unloaded (X1.3), so Bob, who cannot see the seventh part, still gets the
    comparison with the earlier session of the six parts he can see."""
    robot = await _brt_entity(db, twu.project, "arm", kinds.PHYSICAL_ROBOT)
    parts = await _tws_parts(twu, db)
    hidden = parts[-1]
    await _hide(db, twu.alice, hidden.entity_id)
    earlier = await _twu_file(twu, db, parts[:-1], at=0, robot=robot)
    later = await _twu_file(twu, db, parts, at=60, robot=robot)  # a robot's run stays readable
    url = twu.team.url("bench", "runs", str(later))

    told = await client.post(f"{url}/narrate", headers=bob_headers)

    assert told.status_code == 200, told.text
    shown = told.json()["data"]["write_up"]
    assert shown["compared_with"] == str(earlier)
    assert shown["blocks"]["comparison"] is not None
    assert hidden.name not in told.text and str(hidden.entity_id) not in told.text
