"""SOLUSDEV-326 P6 (phase review): SOL's `.solus` entry delete, when the entry is a robot's hardware
config that names a robot computer. Shares the rig of `test_ssh_host_release.py`."""

from __future__ import annotations

import uuid

import pytest
import test_ssh_hosts as base
from solus_api.hardware.in_graph import set_in_graph
from solus_api.hardware.store import read_entity_config
from solus_api.models import DataEvent, User
from sqlalchemy import select
from test_ssh_host_release import Keys, _bare, _filled, _fresh, _Hub
from test_ssh_hosts import World, _robot_of

world, keys, _identity = base.world, base.keys, base._identity  # noqa: SLF001
pytestmark = pytest.mark.usefixtures("_identity")


async def test_sols_entry_delete_is_its_own_users_act_and_its_card_names_the_disconnect(
    world: World, keys: Keys
) -> None:
    """SOL's delete tool says on its card that the robot computer is disconnected, and files the
    release as the member the tool runs for, whether or not a read scope is bound around it."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from solus_api.agent.tools.solus_tools import _delete_rows, _SolusWriter  # noqa: PLC2701
    from solus_api.models import SolusEntryKind
    from sqlalchemy.ext.asyncio import async_sessionmaker

    user = await world.db.get(User, world.mate.id)
    assert user is not None
    user.data_collection_consent = True  # the mate consented; the owner, who connected it, did not
    await world.db.commit()
    brain_id = await _filled(world, keys)
    robot_id = uuid.UUID(await _robot_of(world, brain_id))
    await set_in_graph(world.db, world.project, world.owner, robot_id, True, hub=_Hub())  # type: ignore[arg-type]
    await world.db.commit()
    entry, _ = await read_entity_config(world.db, world.project.id, robot_id)
    assert entry is not None
    sessions = async_sessionmaker(world.db.bind, expire_on_commit=False)
    writer = _SolusWriter(sessions, AsyncMock(), world.project.id, world.mate.id)

    rows = await writer.delete_preview({"entry_id": str(entry.id)})
    computer = [row for row in rows if row["label"] == "Robot computer"]
    assert len(computer) == 1 and computer[0]["before"] == "1 connected"
    assert "disconnected" in computer[0]["after"] and "approved folders" in computer[0]["after"]
    plain = SimpleNamespace(kind=SolusEntryKind.CONFIG, payload={"identity": []}, text="t")
    assert [row["label"] for row in _delete_rows(plain)] == ["Entry"]  # no computer: no such row

    assert await writer.delete({"entry_id": str(entry.id)}) == {"ok": True}  # no scope bound

    _bare(await _fresh(world, brain_id))
    events = (
        await world.db.scalars(
            select(DataEvent).where(DataEvent.event_type == "hardware.host_released")
        )
    ).all()
    assert [e.user_id for e in events] == [world.mate.id]
