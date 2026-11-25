"""SOLUSDEV-330: a card approved while the turn that parked it is still streaming.

The decision route appends its "approved" tool row the moment the person clicks;
the proposing turn persists its own rows (the "parked" row, then SOL's reply) only
when the turn ends. Ordered by `created_at`, the history then ended on "parked,
awaiting your approval" AFTER the approved result, so every next turn SOL asked
for the same read again, forever.
"""

from typing import Any

from solus_api.agent.history_evidence import APPROVED_NOTE, enrich_history, settle_decisions
from solus_api.routers.sol import _tool_turn_attrs

PATH = "lerobot-stuff/lerobot-stuff.kicad_pcb"
CALL = {"tool": "machine.read_file", "args": {"path": PATH}, "call_id": "call_a"}


def parked(cid: str | None = "card-1") -> tuple[str, str, dict[str, Any]]:
    attrs: dict[str, Any] = {
        "call": CALL,
        "result": {"ok": False, "error": {"code": "unauthorized", "message": "waiting"}},
    }
    if cid is not None:
        attrs["parked_confirmation_id"] = cid
    return ("tool", "machine.read_file → parked, awaiting your approval", attrs)


def decided(cid: str = "card-1") -> tuple[str, str, dict[str, Any]]:
    return (
        "tool",
        "machine.read_file → approved by you and applied ok",
        {
            "confirmation_id": cid,
            "call": {"tool": "machine.read_file", "args": {"path": PATH}},
            "result": {"ok": True, "value": {"path": PATH, "content": "(kicad_pcb)"}},
        },
    )


USER: tuple[str, str, dict[str, Any]] = ("user", "add them again in real-time", {})
REPLY: tuple[str, str, dict[str, Any]] = (
    "assistant",
    "Approve that read and I'll add the circuit.",
    {},
)
NEXT: tuple[str, str, dict[str, Any]] = ("user", "okay i approved", {})


def test_mid_turn_approval_moves_after_the_turn_that_parked_it() -> None:
    # Stored order: the click landed before the proposing turn persisted.
    rows = [USER, decided(), parked(), REPLY, NEXT]
    assert settle_decisions(rows) == [USER, parked(), REPLY, decided(), NEXT]


def test_history_seen_by_sol_ends_on_the_approved_result() -> None:
    rows = settle_decisions([USER, decided(), parked(), REPLY])
    seen = enrich_history(rows)
    assert [content.split("\n")[0] for _, content in seen][-1].endswith("applied ok")
    assert "(kicad_pcb)" in seen[-1][1]


def test_decision_after_its_turn_is_left_where_it_is() -> None:
    rows = [USER, parked(), REPLY, decided(), NEXT]
    assert settle_decisions(rows) == rows


def test_legacy_parked_rows_without_a_card_id_keep_stored_order() -> None:
    rows = [USER, decided(), parked(cid=None), REPLY]
    assert settle_decisions(rows) == rows


def test_decision_with_no_closing_reply_goes_last() -> None:
    # A turn aborted before its reply: the parked row is the last thing it stored.
    rows = [USER, decided(), parked()]
    assert settle_decisions(rows) == [USER, parked(), decided()]


def test_only_the_matching_card_moves() -> None:
    other = decided("card-2")
    rows = [USER, other, decided(), parked(), REPLY]
    assert settle_decisions(rows) == [USER, other, parked(), REPLY, decided()]


def test_parked_row_records_its_card_id() -> None:
    result = {"ok": False, "call_id": "call_a", "error": {"code": "unauthorized"}}
    attrs = _tool_turn_attrs(CALL, result, {"call_a": "card-1"})
    assert attrs["parked_confirmation_id"] == "card-1"
    assert attrs["call"]["tool"] == "machine.read_file"


def test_unparked_row_carries_no_card_id() -> None:
    result = {"ok": True, "call_id": "call_b", "value": {}}
    attrs = _tool_turn_attrs({**CALL, "call_id": "call_b"}, result, {"call_a": "card-1"})
    assert "parked_confirmation_id" not in attrs


def test_approved_evidence_does_not_ask_for_another_read() -> None:
    # The evidence note told SOL to "re-read mutable state before acting" — for a read
    # that itself needs a card, that instruction alone restarts the loop.
    text = enrich_history([decided()])[0][1]
    assert APPROVED_NOTE in text
    assert "do not ask for the same approval again" in text.lower()
    # Phase 4 M2: the note never vouches that the result is still current — it may have moved.
    assert "current" not in APPROVED_NOTE
