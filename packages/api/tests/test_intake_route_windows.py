"""SOLUSDEV-330 P6 review round 2, finding 10: the upload route's charge and give-back address
the hour they read, once. The hour turns between the route's read and the budget's own (a
`window()` that answers W, then W+1): the charge lands in W, a refund lands in W, and no key of
W+1 is made or goes below zero."""

from __future__ import annotations

import pytest
from solus_api.livebench.recordings import intake_route
from solus_api.services.upload_budget import UploadBudget
from test_upload_budget import FakeRedis

_TIRW_W = 2  # the hour the charge reads


def _tirw_turning(monkeypatch: pytest.MonkeyPatch, budget: UploadBudget) -> list[int]:
    """`budget.window()` answers W on its first read and W+1 on every later one; the reads."""
    reads: list[int] = []

    def window() -> int:
        reads.append(_TIRW_W if not reads else _TIRW_W + 1)
        return reads[-1]

    monkeypatch.setattr(budget, "window", window)
    return reads


def _tirw_key(window: int) -> str:
    return f"solus:upload-budget:bytes:{window}:team-1"


async def test_a_charge_lands_in_the_hour_the_route_read(monkeypatch: pytest.MonkeyPatch) -> None:
    redis = FakeRedis()
    budget = UploadBudget("bytes", 3600, redis)
    _tirw_turning(monkeypatch, budget)
    assert await intake_route._ir_bump(budget, "team-1", 100) == (_TIRW_W, 100)
    assert redis.counts == {_tirw_key(_TIRW_W): 100}


async def test_a_give_back_lands_in_its_charge_s_hour_never_in_the_next(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis = FakeRedis()
    budget = UploadBudget("bytes", 3600, redis)
    redis.counts[_tirw_key(_TIRW_W)] = 100  # the charge
    _tirw_turning(monkeypatch, budget)
    await intake_route._ir_give_back(budget, "team-1", 40, _TIRW_W)
    assert redis.counts == {_tirw_key(_TIRW_W): 60}
