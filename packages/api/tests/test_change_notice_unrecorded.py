"""SOLUSDEV-330 P8b review r3 [1]: a sweep hit on a probed CAD source (no healthy webhooks, so
no dirty generation for a recovery to act on) whose notice leaves an `automatic` unit marked
queues that unit's quiet sync, one unit a sweep; a `tell_me` unit, or an `automatic` policy set by
someone who does not own the account connection, keeps its badge and syncs nothing."""

from __future__ import annotations

import uuid
from typing import Any
from unittest.mock import AsyncMock

import pytest
from solus_api.connectors import worker
from solus_api.core.db import build_sessionmaker
from solus_api.models import Source, User
from solus_api.services.onshape_webhooks import state_for
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_change_notice_starters import (
    _tcns_cad,
    _tcns_marks,
    _tcns_row,
    _tcns_run,
    _tcns_state,
    _TcnsFrames,
)


@pytest.fixture
def _tcns_maker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return build_sessionmaker(engine, hub=_TcnsFrames())  # type: ignore[arg-type]


async def _tcnu_stranger_automatic(maker: async_sessionmaker[AsyncSession], source: Source) -> None:
    """dA set `automatic` by a member who does not own the source's account connection."""
    async with maker() as db:
        stranger = User(supabase_user_id=f"sb-{uuid.uuid4()}", email=f"{uuid.uuid4()}@x.test")
        db.add(stranger)
        await db.flush()
        db.add(_tcns_row(source, "dA", "automatic", stranger))
        await db.commit()


def _tcnu_quiet_job(source: Source, unit_key: str) -> tuple[tuple[Any, ...], dict[str, Any]]:
    return (
        ("sync_source", str(source.id)),
        {"_job_id": worker.quiet_job_id(source.id), "_defer_by": worker._quiet_period({}),
         "quiet": True, "unit_key": unit_key},
    )  # fmt: skip


@pytest.mark.parametrize("policy", ["automatic", "tell_me", "stranger"])
async def test_a_probed_sweep_hit_queues_an_automatic_units_own_sync(
    policy: str, _tcns_maker: async_sessionmaker[AsyncSession]
) -> None:
    source, _ = await _tcns_cad(_tcns_maker, policy=None if policy == "stranger" else policy)
    if policy == "stranger":
        await _tcnu_stranger_automatic(_tcns_maker, source)
    redis = AsyncMock()

    await worker._enqueue_sweep_hit({"sessionmaker": _tcns_maker, "redis": redis}, source.id)

    state = await _tcns_state(_tcns_maker, source.id)
    assert state.get("generation", 0) == state.get("acknowledged", 0)  # the cached signal kept
    assert set(await _tcns_marks(_tcns_maker, source.id)) == {"", "dA"}
    if policy != "automatic":
        redis.enqueue_job.assert_not_awaited()
        return
    assert [(c.args, c.kwargs) for c in redis.enqueue_job.await_args_list] == [
        _tcnu_quiet_job(source, "dA")
    ]
    await _tcns_run(_tcns_maker, source, "dA")
    assert set(await _tcns_marks(_tcns_maker, source.id)) == {""}  # '' keeps its tell_me badge


async def test_a_probed_sweep_hit_leaves_no_dirty_generation(
    _tcns_maker: async_sessionmaker[AsyncSession],
) -> None:
    source, _ = await _tcns_cad(_tcns_maker, policy="automatic")

    await worker._enqueue_sweep_hit({"sessionmaker": _tcns_maker, "redis": AsyncMock()}, source.id)

    async with _tcns_maker() as db:
        stored = await db.get(Source, source.id)
        assert stored is not None
        assert state_for(stored).get("generation", 0) == 0
        assert state_for(stored).get("last_hint_at") is not None
