"""SOLUSDEV-330 P7-02: the look's shapes (P7 spec 1.2 to 1.5, 1.8's `GuardKey`, 1.11's models,
1.12's `SessionLooksOut`, 1.19's decoder interface). Pure shapes: no database, no model call."""

from __future__ import annotations

import ast
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, get_args

import pytest
from pydantic import BaseModel, ValidationError
from solus_api.agent import prompt
from solus_api.agent.vision import vision_extract
from solus_api.livebench import media_units
from solus_api.livebench.bench_subject_types import ModelCallKind
from solus_api.livebench.looks import look_types as lt
from solus_api.livebench.media_units import AccessUnit
from solus_api.orchestration.enums import Purpose
from test_vendor_hygiene_api import VENDOR_WORDS

_TLT_AT = datetime(2026, 11, 22, 9, 0, tzinfo=UTC)
_TLT_ID = uuid.UUID(int=0x7021)
_TLT_MODEL_VENDOR = re.compile(
    r"\b(anthropic|openai|google|gemini|claude|gpt|mistral|ffmpeg)\b", re.IGNORECASE
)
_TLT_SOURCE = Path(lt.__file__)
_TLT_BANNED_IMPORTS = (
    "solus_api.agent",
    "solus_api.livebench.sessions",
    "solus_api.livebench.findings",
    "solus_api.agent.finding_narration",
)


def _tlt_still(**fields: Any) -> dict[str, Any]:
    return {"artifact_id": _TLT_ID, "at": _TLT_AT, "width": 640, "height": 360, **fields}


def _tlt_note(**fields: Any) -> dict[str, Any]:
    return {
        "finding_id": _TLT_ID,
        "look_id": _TLT_ID,
        "camera_id": _TLT_ID,
        "trigger": "finding",
        "at": _TLT_AT,
        "sees": "A gripper over an empty table.",
        **fields,
    }


def _tlt_looks(**fields: Any) -> dict[str, Any]:
    return {"used": 3, "cap": lt.LOOK_SESSION_CAP, "cadence_s": 5, "test_running": False, **fields}


def _tlt_answer(**fields: Any) -> dict[str, Any]:
    return {"sees": "A gripper over an empty table.", "concern": None, **fields}


_TLT_VALID: tuple[tuple[type[BaseModel], dict[str, Any]], ...] = (
    (lt.LookConcern, {"part": "P1", "what": "The lens is covered."}),
    (lt.LookAnswer, _tlt_answer()),
    (lt.LookSettingsIn, {"cadence_s": 5}),
    (lt.LookStillOut, _tlt_still()),
    (lt.LookNoteOut, _tlt_note()),
    (lt.SessionLooksOut, _tlt_looks()),
)


@pytest.mark.parametrize(("model", "body"), _TLT_VALID, ids=lambda v: getattr(v, "__name__", ""))
def test_every_model_reads_its_valid_body_and_refuses_an_extra_key(
    model: type[BaseModel], body: dict[str, Any]
) -> None:
    model.model_validate(body)
    with pytest.raises(ValidationError):
        model.model_validate({**body, "extra": 1})


@pytest.mark.parametrize("cadence", [0, 5, 60])
def test_look_settings_take_off_and_five_to_sixty(cadence: int) -> None:
    assert lt.LookSettingsIn.model_validate({"cadence_s": cadence}).cadence_s == cadence


@pytest.mark.parametrize("cadence", [1, 4, 61, -5, "5", "five", True, 5.5])
def test_look_settings_refuse_anything_else(cadence: object) -> None:
    with pytest.raises(ValidationError):
        lt.LookSettingsIn.model_validate({"cadence_s": cadence})


def test_session_looks_refuse_a_used_count_past_the_cap() -> None:
    lt.SessionLooksOut.model_validate(_tlt_looks(used=lt.LOOK_SESSION_CAP))
    with pytest.raises(ValidationError):
        lt.SessionLooksOut.model_validate(_tlt_looks(used=41))
    with pytest.raises(ValidationError):
        lt.SessionLooksOut.model_validate(_tlt_looks(used=-1))


@pytest.mark.parametrize("cadence", [1, 4, 61, -5])
def test_session_looks_refuse_a_cadence_outside_its_range(cadence: int) -> None:
    with pytest.raises(ValidationError):
        lt.SessionLooksOut.model_validate(_tlt_looks(cadence_s=cadence))


def test_session_looks_default_to_nothing_in_flight() -> None:
    looks = lt.SessionLooksOut.model_validate(_tlt_looks())
    assert (looks.in_flight, looks.watching, looks.watching_until) == (None, None, None)
    assert (looks.last_at, looks.note) == (None, None)
    with pytest.raises(ValidationError):
        lt.SessionLooksOut.model_validate(_tlt_looks(note="tired"))


def test_a_look_note_refuses_four_stills_a_long_sees_and_a_wide_still() -> None:
    three = [_tlt_still()] * 3
    assert len(lt.LookNoteOut.model_validate(_tlt_note(stills=three)).stills) == 3
    with pytest.raises(ValidationError):
        lt.LookNoteOut.model_validate(_tlt_note(stills=[_tlt_still()] * 4))
    with pytest.raises(ValidationError):
        lt.LookNoteOut.model_validate(_tlt_note(sees="x" * 401))
    with pytest.raises(ValidationError):
        lt.LookNoteOut.model_validate(_tlt_note(stills=[_tlt_still(width=641)]))
    with pytest.raises(ValidationError):
        lt.LookNoteOut.model_validate(_tlt_note(stills=[_tlt_still(height=361)]))
    with pytest.raises(ValidationError):
        lt.LookNoteOut.model_validate(_tlt_note(at=datetime(2026, 11, 22, 9, 0)))  # noqa: DTZ001


@pytest.mark.parametrize("part", ["P0", "P9", "p1", "P1 ", " P1", "P1\n", "P10", ""])
def test_a_concern_refuses_a_label_outside_p1_to_p8(part: str) -> None:
    with pytest.raises(ValidationError):
        lt.LookConcern.model_validate({"part": part, "what": "check it"})


def test_a_concern_takes_p1_to_p8_and_refuses_a_long_or_empty_what() -> None:
    for n in range(1, 9):
        assert lt.LookConcern.model_validate({"part": f"P{n}", "what": "x"}).part == f"P{n}"
    lt.LookConcern.model_validate({"part": "P1", "what": "x" * 200})
    for what in ("x" * 201, ""):
        with pytest.raises(ValidationError):
            lt.LookConcern.model_validate({"part": "P1", "what": what})


@pytest.mark.parametrize(
    "body",
    [
        _tlt_answer(severity="critical"),
        _tlt_answer(subjects=["P1"]),
        {"sees": "A table."},
        _tlt_answer(sees=""),
        _tlt_answer(sees="x" * 401),
        _tlt_answer(concern={"part": "P1", "what": "x", "severity": "critical"}),
        _tlt_answer(concern=["P1"]),
    ],
)
def test_an_answer_refuses_what_its_closed_shape_has_no_room_for(body: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        lt.LookAnswer.model_validate(body)


def test_an_answer_reads_its_concern() -> None:
    answer = lt.LookAnswer.model_validate(_tlt_answer(concern={"part": "P2", "what": "loose"}))
    assert answer.concern == lt.LookConcern(part="P2", what="loose")


def test_look_words_say_one_fixed_line_for_every_outcome_and_no_other() -> None:
    assert set(lt.LOOK_WORDS) == set(get_args(lt.LookOutcome))
    for outcome, words in lt.LOOK_WORDS.items():
        assert words.strip() == words and words, outcome
        assert "\n" not in words and len(words) < 160, outcome
        assert not VENDOR_WORDS.search(words), outcome
        assert not _TLT_MODEL_VENDOR.search(words), outcome


def test_look_words_cannot_be_changed() -> None:
    with pytest.raises(TypeError):
        lt.LOOK_WORDS["looked"] = "changed"  # type: ignore[index]


def test_the_notes_and_watch_ends_are_outcomes_or_their_own_words() -> None:
    assert set(get_args(lt.LookNote)) <= set(get_args(lt.LookOutcome))
    assert set(get_args(lt.LookTrigger)) == {"finding", "change", "cadence", "asked", "watch"}
    assert "breaker" in get_args(lt.WatchEnd)


def test_the_headline_names_nothing_and_the_rule_is_fixed() -> None:
    assert "{" not in lt.LOOK_HEADLINE
    assert not _TLT_MODEL_VENDOR.search(lt.LOOK_HEADLINE)
    assert lt.LOOK_RULE_ID == "sol_look"


def test_the_bounds_that_are_equalities_hold() -> None:
    assert lt.LOOK_MAX_TOKENS == vision_extract.EXTRACT_MAX_TOKENS
    assert lt.LOOK_STILL_MAX_WIDTH == 640
    assert lt.LOOK_STILL_MAX_HEIGHT == 360
    assert lt.LOOK_BLOCK_MAX_CHARS == prompt.DATA_CAP
    assert len({lt.STILL_FRAME_VERSION, media_units.MEDIA_UNIT_VERSION}) == 2  # they differ
    assert lt.STILL_HEADER_BYTES == 26 == 1 + 1 + 16 + 8
    assert lt.DECODE_MAX_STILLS == lt.LOOK_STILLS_MAX == lt.STILL_RING_SIZE == 3
    assert lt.LOOK_BYTES_MAX == lt.LOOK_STILLS_MAX * lt.LOOK_STILL_MAX_BYTES
    assert lt.LOOK_CADENCE_MIN_S <= lt.LOOK_CADENCE_DEFAULT_S <= lt.LOOK_CADENCE_MAX_S


def test_the_dataclasses_are_frozen() -> None:
    still = lt.LookStill(at_us=1, jpeg=b"\xff\xd8\xff\xd9", width=640, height=360)
    with pytest.raises(AttributeError):
        still.width = 1  # type: ignore[misc]
    result = lt.LookResult(outcome="looked", sees="a table", concern=None, stills=1, called=True)
    assert result.retry_after_s is None
    with pytest.raises(AttributeError):
        result.called = False  # type: ignore[misc]


def test_a_look_request_holds_its_camera_first_and_is_not_a_watch_by_default() -> None:
    camera = lt.OfferedPart(label="P1", part_id=_TLT_ID, name="wrist camera")
    still = lt.LookStill(at_us=1, jpeg=b"\xff\xd8\xff\xd9", width=640, height=360)
    request = lt.LookRequest(
        project_id=_TLT_ID,
        team_id=_TLT_ID,
        billed_user=_TLT_ID,
        bucket=_TLT_ID,
        recorded=False,
        recording_run=None,
        camera=camera,
        offered=(camera,),
        moment=_TLT_AT,
        stills=(still,),
        numbers={"P1": {"brightness": (0.0, "", 10)}},
        scan=lt.ScanNumbers(closest_m=None, bearing_deg=None, sectors_m=(None,) * 12),
        question=None,
        trigger="asked",
        root_id=_TLT_ID,
    )
    assert request.watch is False and request.offered[0] is request.camera


def test_a_guard_key_is_a_session_or_a_run_and_a_person() -> None:
    assert set(get_args(lt.GuardKey)) == {uuid.UUID, tuple[uuid.UUID, uuid.UUID]}


async def test_no_decoder_answers_unavailable() -> None:
    unit = AccessUnit(key=True, capture_us=1, payload=b"\x00\x00\x01\x65", nal_types=(5,))
    request = lt.DecodeRequest(
        scope=lt.DecodeScope(viewer_id=_TLT_ID, run_id=_TLT_ID, artifact_id=_TLT_ID),
        units=(unit,),
        want_us=(1,),
        max_width=640,
        max_height=360,
    )
    assert await lt.NO_DECODER.decode(request) == lt.DecodeRefusal("unavailable")


def test_the_look_purpose_and_the_call_kinds_exist() -> None:
    assert "look" in get_args(Purpose)
    assert {"look", "watch"} <= set(get_args(ModelCallKind))


def _tlt_imported_modules(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def _tlt_banned(name: str) -> bool:
    return any(name == b or name.startswith(f"{b}.") for b in _TLT_BANNED_IMPORTS)


def test_the_module_imports_nothing_that_would_make_a_cycle() -> None:
    imported = _tlt_imported_modules(ast.parse(_TLT_SOURCE.read_text(encoding="utf-8")))
    assert imported, "the walk found no import at all"
    assert not {name for name in imported if _tlt_banned(name)}


def test_the_cycle_guard_sees_an_offender() -> None:
    offender = "if True:\n    from solus_api.agent.finding_narration import x\n"
    assert {n for n in _tlt_imported_modules(ast.parse(offender)) if _tlt_banned(n)}
    assert not _tlt_banned("solus_api.agentish")
