"""SOLUSDEV-330 P8-23: the delivery 2 words, bounds and wire shapes (spec 1.18 and 1.22).

Every model refuses an extra key and an unknown word; a unit key is a document id or the whole
source's ``""``, never a path; the lists hold at most their bound; a connector without a display
word answers ``provider_label`` None.
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import BaseModel, ValidationError
from solus_api.services.node_sync.sync_unit_types import (
    CARD_USED_BY_ROWS,
    CHANGED_TOKEN_MAX_CHARS,
    MARKS_MAX_ENTITIES,
    MARKS_MAX_UNITS,
    REVIEW_IN_FLIGHT_PER_USER,
    REVIEW_MAX_BYTES,
    REVIEW_SUMMARY_MAX_BYTES,
    REVIEW_TTL_SECONDS,
    REVIEWS_AT_ONCE,
    UNIT_KEY_MAX_CHARS,
    USED_BY_MAX,
    WHOLE_SOURCE_KEY,
    WHOLE_SOURCE_PATH,
    NodeSyncIn,
    NodeSyncOut,
    ReviewApplyOut,
    ReviewChangesOut,
    ReviewOut,
    ReviewStartOut,
    ReviewUsedByOut,
    SourceChangedOut,
    SyncCostOut,
    SyncMarkOut,
    SyncMarksOut,
    SyncPolicyIn,
    SyncPolicyOut,
    SyncSectionOut,
    SyncUnitOut,
    UsedByOut,
    UsedByPartOut,
    unit_key_from_path,
)

_ID = "0190a3b4-0000-7000-8000-000000000001"
_ID2 = "0190a3b4-0000-7000-8000-000000000002"
_AT = "2026-11-22T10:00:00+00:00"
_DOC = "a1b2c3d4e5f6a1b2c3d4e5f6"

_UNIT = {"key": _DOC, "scope": "document", "label": "Arm"}
_CHANGED = {"at": _AT, "via": "webhook", "verified": True, "parts": 2}
_COST = {
    "estimate": 17,
    "used": 120,
    "allowance": 2500,
    "band": "ok",
    "notices_free": True,
    "counted": True,
}
_PART = {"id": _ID2, "name": "Shoulder motor", "link": "live"}
_USED_BY = {"twin": True, "parts": [_PART], "more": 0}
_SECTION = {
    "entity_id": _ID,
    "source_id": _ID2,
    "source_name": "Robot CAD",
    "provider_label": "Provider",
    "unit": _UNIT,
    "synced_at": _AT,
    "checked": False,
    "commit": None,
    "source_changed": _CHANGED,
    "sync_policy": "tell_me",
    "policy_default": True,
    "cost": _COST,
    "can_spend": True,
    "owner_name": None,
    "used_by": _USED_BY,
    "review_id": None,
}
_MARK = {"source_id": _ID, "unit_key": _DOC, "at": _AT, "via": "push", "policy": "tell_me"}
_REVIEW_ROW = {"id": _ID2, "name": "Shoulder motor", "change": "moved"}
_CHANGES = {
    "used_by": [_REVIEW_ROW],
    "created": 1,
    "updated": 2,
    "deleted": 0,
    "relations_changed": 3,
}
_REVIEW = {
    "review_id": _ID,
    "state": "ready",
    "entity_id": _ID2,
    "unit_key": _DOC,
    "expires_at": _AT,
    "calls": 9,
    "reason": None,
    "changes": _CHANGES,
}

# (model, a valid payload, the key holding a word, an unknown word): fixed literals only.
_WORDED: list[tuple[type[BaseModel], dict[str, Any], str, str]] = [
    (SyncUnitOut, _UNIT, "scope", "element"),
    (SourceChangedOut, _CHANGED, "via", "email"),
    (SyncCostOut, _COST, "band", "red"),
    (UsedByPartOut, _PART, "link", "dangling"),
    (SyncSectionOut, _SECTION, "sync_policy", "sometimes"),
    (SyncMarkOut, _MARK, "via", "poll"),
    (SyncPolicyIn, {"policy": "tell_me"}, "policy", "always"),
    (SyncPolicyOut, {"policy": "nothing", "policy_default": False}, "policy", "never"),
    (NodeSyncIn, {"scope": "unit"}, "scope", "element"),
    (NodeSyncOut, {"job_id": _ID, "unit_key": "", "status": "queued"}, "status", "running"),
    (ReviewStartOut, {"review_id": _ID, "state": "queued"}, "state", "ready"),
    (ReviewUsedByOut, _REVIEW_ROW, "change", "exploded"),
    (ReviewOut, _REVIEW, "state", "pending"),
]
_PLAIN: list[tuple[type[BaseModel], dict[str, Any]]] = [
    (UsedByOut, _USED_BY),
    (SyncMarksOut, {"units": [_MARK], "entity_ids": [_ID], "more": False}),
    (ReviewChangesOut, _CHANGES),
    (ReviewApplyOut, {"job_id": _ID}),
]


def test_the_bounds_are_the_spec_values() -> None:
    assert (WHOLE_SOURCE_KEY, WHOLE_SOURCE_PATH) == ("", "-")
    assert (UNIT_KEY_MAX_CHARS, CHANGED_TOKEN_MAX_CHARS) == (64, 128)
    assert (MARKS_MAX_UNITS, MARKS_MAX_ENTITIES, USED_BY_MAX) == (256, 4096, 64)
    assert (REVIEW_TTL_SECONDS, REVIEW_MAX_BYTES) == (900, 16 * 1024 * 1024)
    assert REVIEW_SUMMARY_MAX_BYTES == 64 * 1024
    assert (REVIEW_IN_FLIGHT_PER_USER, REVIEWS_AT_ONCE, CARD_USED_BY_ROWS) == (1, 2, 24)


@pytest.mark.parametrize(("model", "payload", "key", "word"), _WORDED)
def test_a_valid_payload_parses_and_an_unknown_word_is_refused(
    model: type[BaseModel], payload: dict[str, Any], key: str, word: str
) -> None:
    model.model_validate(payload)
    with pytest.raises(ValidationError):
        model.model_validate({**payload, key: word})


@pytest.mark.parametrize(("model", "payload"), [(m, p) for m, p, _, _ in _WORDED] + _PLAIN)
def test_every_model_refuses_an_extra_key(model: type[BaseModel], payload: dict[str, Any]) -> None:
    model.model_validate(payload)
    with pytest.raises(ValidationError):
        model.model_validate({**payload, "extra": 1})


def test_the_whole_source_unit_has_the_empty_key_and_the_source_scope() -> None:
    unit = SyncUnitOut.model_validate({"key": "", "scope": "source", "label": "Firmware"})
    assert unit.key == WHOLE_SOURCE_KEY
    with pytest.raises(ValidationError):
        SyncUnitOut.model_validate({"key": "", "scope": "document", "label": "x"})
    with pytest.raises(ValidationError):
        SyncUnitOut.model_validate({"key": _DOC, "scope": "source", "label": "x"})


@pytest.mark.parametrize("key", ["a" * 65, "../x", "a b", "doc/1", "doc\n"])
def test_a_unit_key_that_is_not_a_document_id_is_refused_everywhere(key: str) -> None:
    with pytest.raises(ValidationError):
        SyncUnitOut.model_validate({**_UNIT, "key": key})
    with pytest.raises(ValidationError):
        SyncMarkOut.model_validate({**_MARK, "unit_key": key})
    with pytest.raises(ValidationError):
        ReviewOut.model_validate({**_REVIEW, "unit_key": key})
    with pytest.raises(ValidationError):
        NodeSyncOut.model_validate({"job_id": _ID, "unit_key": key, "status": "queued"})


def test_a_unit_key_of_64_characters_is_kept() -> None:
    assert SyncUnitOut.model_validate({**_UNIT, "key": "a" * 64}).key == "a" * 64


@pytest.mark.parametrize(("path", "key"), [("-", ""), (_DOC, _DOC), ("A" * 64, "A" * 64)])
def test_a_route_path_unit_reads_as_its_key(path: str, key: str) -> None:
    assert unit_key_from_path(path) == key


@pytest.mark.parametrize("path", ["", "a" * 65, "../x", " ", "a b", "--", "%2e%2e"])
def test_a_route_path_unit_that_is_not_a_document_id_is_refused(path: str) -> None:
    with pytest.raises(ValueError, match="unit"):
        unit_key_from_path(path)


def test_used_by_holds_at_most_64_parts() -> None:
    UsedByOut.model_validate({**_USED_BY, "parts": [_PART] * USED_BY_MAX})
    with pytest.raises(ValidationError):
        UsedByOut.model_validate({**_USED_BY, "parts": [_PART] * (USED_BY_MAX + 1)})


def test_a_review_names_at_most_64_used_by_rows() -> None:
    ReviewChangesOut.model_validate({**_CHANGES, "used_by": [_REVIEW_ROW] * USED_BY_MAX})
    with pytest.raises(ValidationError):
        ReviewChangesOut.model_validate({**_CHANGES, "used_by": [_REVIEW_ROW] * (USED_BY_MAX + 1)})


def test_a_connector_without_a_display_word_answers_no_provider_label() -> None:
    section = SyncSectionOut.model_validate({**_SECTION, "provider_label": None})
    assert section.provider_label is None
    with pytest.raises(ValidationError):
        SyncSectionOut.model_validate({**_SECTION, "provider_label": "p" * 65})


def test_a_free_source_has_no_cost_and_a_marks_read_answers_its_bounds() -> None:
    assert SyncSectionOut.model_validate({**_SECTION, "cost": None}).cost is None
    SyncMarksOut.model_validate(
        {"units": [], "entity_ids": [_ID] * MARKS_MAX_ENTITIES, "more": True}
    )
    with pytest.raises(ValidationError):
        SyncMarksOut.model_validate(
            {"units": [_MARK] * (MARKS_MAX_UNITS + 1), "entity_ids": [], "more": True}
        )
    with pytest.raises(ValidationError):
        SyncMarksOut.model_validate(
            {"units": [], "entity_ids": [_ID] * (MARKS_MAX_ENTITIES + 1), "more": True}
        )


def test_a_marks_read_never_answers_a_do_nothing_unit() -> None:
    with pytest.raises(ValidationError):
        SyncMarkOut.model_validate({**_MARK, "policy": "nothing"})


def test_an_uncounted_cost_has_no_used_figure() -> None:
    uncounted = {**_COST, "used": None, "allowance": None, "counted": False}
    assert SyncCostOut.model_validate(uncounted).used is None
    with pytest.raises(ValidationError):
        SyncCostOut.model_validate({**_COST, "counted": False})
    with pytest.raises(ValidationError):
        SyncCostOut.model_validate({**_COST, "used": None})


def test_an_owner_name_is_set_only_for_a_metered_source_that_is_not_yours() -> None:
    other = {**_SECTION, "can_spend": False, "owner_name": "Ada"}
    assert SyncSectionOut.model_validate(other).owner_name == "Ada"
    with pytest.raises(ValidationError):
        SyncSectionOut.model_validate({**other, "can_spend": True})
    with pytest.raises(ValidationError):
        SyncSectionOut.model_validate({**other, "cost": None})
    with pytest.raises(ValidationError):
        SyncSectionOut.model_validate({**other, "owner_name": "a" * 81})


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("source_name", "n" * 161),
        ("commit", "c" * 13),
        ("synced_at", "2026-11-22T10:00:00"),
    ],
)
def test_the_section_refuses_a_value_past_its_bound(key: str, value: str) -> None:
    with pytest.raises(ValidationError):
        SyncSectionOut.model_validate({**_SECTION, key: value})


@pytest.mark.parametrize(
    ("model", "payload", "key", "value"),
    [
        (SourceChangedOut, _CHANGED, "parts", -1),
        (SyncCostOut, _COST, "estimate", -1),
        (UsedByOut, _USED_BY, "more", -1),
        (ReviewChangesOut, _CHANGES, "deleted", -1),
        (ReviewOut, _REVIEW, "calls", -1),
        (ReviewOut, _REVIEW, "reason", "r" * 65),
        (UsedByPartOut, _PART, "name", "n" * 161),
        (ReviewUsedByOut, _REVIEW_ROW, "name", "n" * 161),
    ],
)
def test_a_count_below_zero_or_a_word_past_its_bound_is_refused(
    model: type[BaseModel], payload: dict[str, Any], key: str, value: object
) -> None:
    with pytest.raises(ValidationError):
        model.model_validate({**payload, key: value})


def test_the_models_are_frozen() -> None:
    policy = SyncPolicyIn(policy="automatic")
    with pytest.raises(ValidationError):
        policy.policy = "nothing"
