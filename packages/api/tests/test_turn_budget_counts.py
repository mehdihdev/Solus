"""SOLUSDEV-330 P7-02: `TurnBudget.counts_calls` (P7 spec 1.13): a look inside a turn whose
budget already counts each call (a bench notice turn) is not counted again as `look`."""

from __future__ import annotations

from solus_api.agent.modes import ActionMode
from solus_api.agent.turn_budget import TurnBudget
from solus_api.agent.turn_limits import turn_limits

_TTBC_LIMITS = turn_limits(ActionMode.DO)


def test_a_budget_with_no_hook_does_not_count_calls() -> None:
    assert TurnBudget(_TTBC_LIMITS).counts_calls is False


def test_a_budget_with_a_hook_counts_calls() -> None:
    assert TurnBudget(_TTBC_LIMITS, on_call=lambda: None).counts_calls is True


def test_reading_it_calls_nothing_and_changes_no_count() -> None:
    heard: list[int] = []
    budget = TurnBudget(_TTBC_LIMITS, on_call=lambda: heard.append(1))
    assert budget.counts_calls and budget.counts_calls
    assert heard == []
    assert (budget.model_calls, budget.model_rounds, budget.tool_calls) == (0, 0, 0)
    budget.note_model_call()
    assert budget.counts_calls and heard == [1] and budget.model_calls == 1
