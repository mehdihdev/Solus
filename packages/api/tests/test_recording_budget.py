"""SOLUSDEV-330 P5-08: the shared recording budget (P5 spec 1.6). One a run: the telemetry writer
and every video writer add the bytes of each closed segment and ask whether the session cap is
reached with their open file counted. Pure and thread-safe."""

import threading

import pytest
from solus_api.livebench.runs.recording_budget import RecordingBudget
from solus_api.livebench.runs.recording_types import SESSION_RECORDING_CAP

_TRB_THREADS = 8
_TRB_ADDS = 5_000


def _trb_add_from_threads(budget: RecordingBudget, n: int) -> None:
    """Eight threads released at once, each adding `n` bytes `_TRB_ADDS` times."""
    start = threading.Barrier(_TRB_THREADS)

    def adding() -> None:
        start.wait(5)
        for _ in range(_TRB_ADDS):
            budget.add(n)

    threads = [threading.Thread(target=adding) for _ in range(_TRB_THREADS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert not any(thread.is_alive() for thread in threads)


def test_a_new_budget_has_the_session_cap_and_nothing_used() -> None:
    budget = RecordingBudget()
    assert (budget.cap, budget.used) == (SESSION_RECORDING_CAP, 0)
    assert budget.reached() is False


def test_add_sums_and_reached_reads_used_against_the_cap() -> None:
    budget = RecordingBudget(cap=100)
    budget.add(40)
    budget.add(0)
    assert (budget.used, budget.reached()) == (40, False)
    budget.add(60)
    assert (budget.used, budget.reached()) == (100, True)
    budget.add(5)
    assert (budget.used, budget.reached()) == (105, True)


def test_reached_counts_the_open_file() -> None:
    budget = RecordingBudget(cap=100)
    budget.add(70)
    assert budget.reached(29) is False
    assert budget.reached(30) is True
    assert budget.reached(open_bytes=31) is True
    assert budget.used == 70  # asking never adds


def test_a_zero_cap_is_reached_at_once() -> None:
    assert RecordingBudget(cap=0).reached() is True


def test_a_negative_add_is_refused_and_changes_nothing() -> None:
    budget = RecordingBudget(cap=10)
    budget.add(3)
    with pytest.raises(ValueError, match="negative"):
        budget.add(-1)
    assert budget.used == 3


def test_a_negative_cap_is_refused() -> None:
    with pytest.raises(ValueError, match="negative"):
        RecordingBudget(cap=-1)


def test_eight_threads_adding_at_once_sum_exactly() -> None:
    budget = RecordingBudget()
    _trb_add_from_threads(budget, 3)
    assert budget.used == _TRB_THREADS * _TRB_ADDS * 3


def test_the_cap_is_reached_exactly_when_threads_together_fill_it() -> None:
    cap = _TRB_THREADS * _TRB_ADDS
    budget = RecordingBudget(cap=cap)
    _trb_add_from_threads(budget, 1)
    assert budget.used == cap
    assert budget.reached() is True
    assert RecordingBudget(cap=cap + 1).reached(cap) is False
