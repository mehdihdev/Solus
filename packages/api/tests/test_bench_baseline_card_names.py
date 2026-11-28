"""SOLUSDEV-330 P11-A item 11, amended by the security review of 12e56b30 (L2): the baseline
card's words when the run is named as its subject.

A run's default name is its robot's, so "`Desk Arduino` becomes the baseline of `Desk Arduino`"
reads as a tautology. "This session" claimed an identity the model-chosen `run_id` does not
guarantee, so the card names the run by its start time in UTC instead: "The session of 25 Nov
2026, 11:02 UTC becomes the baseline of `Desk Arduino`". The same words are in the stored
`shown`, so the fingerprint comparison binds them. A run whose own name reads like such a phrase
is named by its true start time too, so the unquoted phrase is never a name a model chose.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from solus_api.agent.tools import bench_baseline_card
from solus_api.agent.tools.bench_baseline_card import SetBaseline, shown_run_name

_BCN_START = datetime(2026, 11, 25, 11, 2, 41, tzinfo=UTC)
_BCN_DATED = "The session of 25 Nov 2026, 11:02 UTC"


def _bcn_tool() -> SetBaseline:
    return SetBaseline(
        MagicMock(), uuid.uuid4(), uuid.uuid4(), MagicMock(), MagicMock(), MagicMock()
    )


def _bcn_card_of(run: str, subject: str) -> Any:
    shown = {"fingerprint": "f", "run": run, "subject": subject, "replaces": [], "rows": [{}, {}]}
    return _bcn_tool().card({"run_id": str(uuid.uuid4()), "shown": shown})


def test_a_run_named_as_its_subject_is_named_by_its_start_time_in_utc() -> None:
    assert shown_run_name("Desk ARDUINO", "Desk Arduino", _BCN_START) == _BCN_DATED
    later = _BCN_START.astimezone(timezone(timedelta(hours=5, minutes=30)))
    assert shown_run_name("desk arduino", "Desk Arduino", later) == _BCN_DATED
    assert shown_run_name("Morning sweep", "Desk Arduino", _BCN_START) == "Morning sweep"


def test_a_run_whose_name_reads_as_a_dated_session_is_named_by_its_true_start() -> None:
    forged = "The session of 1 Jan 2020, 00:00 UTC"
    assert shown_run_name(forged, "Desk Arduino", _BCN_START) == _BCN_DATED


def test_the_dated_run_reads_unquoted_in_the_body_and_the_receipt() -> None:
    card = _bcn_card_of(_BCN_DATED, "Desk Arduino")
    assert card.body == (
        f"{_BCN_DATED} becomes the baseline of `Desk Arduino`, with 2 measured bands. "
        "There is no baseline yet to replace."
    )
    assert card.receipt == f"{_BCN_DATED} is the baseline of `Desk Arduino`"
    assert "This session" not in card.body + card.receipt


def test_a_run_with_its_own_name_is_named_in_its_chip() -> None:
    card = _bcn_card_of("Morning sweep", "Desk Arduino")
    assert card.body.startswith("`Morning sweep` becomes the baseline of `Desk Arduino`, with ")
    assert card.receipt == "`Morning sweep` is the baseline of `Desk Arduino`"


async def test_the_stored_shown_carries_the_dated_words_so_the_fingerprint_binds_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = MagicMock(replaces=(), parts=[])
    plan.run.name, plan.run.started_at = "Desk Arduino", _BCN_START
    monkeypatch.setattr(bench_baseline_card, "plan_baseline", AsyncMock(return_value=plan))
    monkeypatch.setattr(bench_baseline_card.store, "record", AsyncMock())
    monkeypatch.setattr(bench_baseline_card, "baseline_fingerprint", lambda _: "0" * 64)
    tool = _bcn_tool()
    monkeypatch.setattr(tool, "reader_for", MagicMock())
    monkeypatch.setattr(tool, "_replaced_read", AsyncMock(return_value=[]))
    monkeypatch.setattr(tool, "_subject_name", AsyncMock(return_value="Desk Arduino"))

    _, shown = await tool._showing(MagicMock(), {"run_id": str(uuid.uuid4())})

    assert shown["run"] == _BCN_DATED
