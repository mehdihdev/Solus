"""SOLUSDEV-330 P7-02: the still request's fields on the media socket's wire (P7 spec 1.6):
`MediaOpen.stills` and `MediaStillsSent`; `MediaText` picks `stills_sent` (P7-03). Pure shapes."""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError
from solus_api.livebench.session_stream_types import (
    MEDIA_CODEC,
    MediaGap,
    MediaOpen,
    MediaPackets,
    MediaStillsSent,
    MediaText,
)

_TMSW_PART = uuid.UUID(int=0x7022)
_TMSW_REQUEST = uuid.UUID(int=0x7023)
_TMSW_TEXT: TypeAdapter[MediaPackets | MediaGap | MediaStillsSent] = TypeAdapter(MediaText)


def _tmsw_open(**fields: Any) -> dict[str, Any]:
    return {
        "type": "open",
        "part_id": str(_TMSW_PART),
        "kind": "video",
        "codec": MEDIA_CODEC,
        "width": 640,
        "height": 360,
        "fps": 15.0,
        **fields,
    }


def _tmsw_sent(**fields: Any) -> dict[str, Any]:
    return {"type": "stills_sent", "request_id": str(_TMSW_REQUEST), "count": 3, **fields}


def test_a_p5_open_reads_as_before_and_asks_for_no_stills() -> None:
    raw = json.dumps(_tmsw_open()).encode()
    opened = MediaOpen.model_validate_json(raw)
    assert opened.stills is False
    assert opened.model_dump(exclude={"stills"}) == {
        "type": "open",
        "part_id": _TMSW_PART,
        "kind": "video",
        "codec": MEDIA_CODEC,
        "width": 640,
        "height": 360,
        "fps": 15.0,
    }
    assert list(MediaOpen.model_fields)[-1] == "stills"


def test_an_open_that_answers_stills_says_so() -> None:
    assert MediaOpen.model_validate(_tmsw_open(stills=True)).stills is True
    assert MediaOpen.model_validate(_tmsw_open(stills=False)).stills is False


def test_an_open_still_refuses_an_extra_key() -> None:
    with pytest.raises(ValidationError):
        MediaOpen.model_validate(_tmsw_open(stills=True, ring=3))


@pytest.mark.parametrize("count", [0, 1, 2, 3])
def test_stills_sent_takes_zero_to_three(count: int) -> None:
    sent = MediaStillsSent.model_validate(_tmsw_sent(count=count))
    assert (sent.request_id, sent.count) == (_TMSW_REQUEST, count)


@pytest.mark.parametrize(
    "body",
    [
        _tmsw_sent(count=4),
        _tmsw_sent(count=-1),
        _tmsw_sent(request_id="not-a-uuid"),
        _tmsw_sent(request_id=""),
        _tmsw_sent(type="still"),
        _tmsw_sent(extra=1),
        {"type": "stills_sent", "request_id": str(_TMSW_REQUEST)},
    ],
)
def test_stills_sent_refuses_anything_else(body: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        MediaStillsSent.model_validate(body)


def test_the_text_union_picks_stills_sent_by_its_type_and_still_refuses_still() -> None:
    sent = _TMSW_TEXT.validate_python(_tmsw_sent(count=1))
    assert isinstance(sent, MediaStillsSent) and (sent.request_id, sent.count) == (_TMSW_REQUEST, 1)
    still = {"type": "still", "request_id": str(_TMSW_REQUEST), "mode": "ring", "at_us": 1}
    with pytest.raises(ValidationError):
        _TMSW_TEXT.validate_python({**still, "count": 1})
