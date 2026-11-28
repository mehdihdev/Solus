"""SOLUSDEV-330 P9-07 — the body of a scene turn: `MessageCreate.scene` (spec 1.6).

`scene` is the id of a scene node the person picked in the Simulation panel, never a path or a
name. It is taken only with `surface: "bench"`, carries no content, screenshot, resume, wake,
notice or answer, and makes the turn one whose words Solus writes. The model only: no database
is asked for (the conftest still migrates one for the session).
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from pydantic import ValidationError
from solus_api.routers.sol import MessageCreate

#: Fixed ids, never a random one made at import: a parameter id made of a random value differs
#: between the workers of a parallel run and breaks its collection.
_TSBSB_SCENE = "4823908b-0821-4b7d-bef4-05e0f6dbbea8"
_TSBSB_OTHER = "0f6c2a51-7d3e-4b8a-9c1d-5e2f7a9b3c64"
_TSBSB_REASON = "a scene pick carries no content, screenshot, resume, wake, notice or answer"
_TSBSB_SURFACE = "a scene is picked on the bench surface only"


def _tsbsb_refusal(body: dict[str, Any]) -> str:
    with pytest.raises(ValidationError) as refused:
        MessageCreate.model_validate(body)
    return str(refused.value)


def test_a_scene_on_the_bench_surface_needs_no_content_and_is_solus_written() -> None:
    body = MessageCreate.model_validate({"scene": _TSBSB_SCENE, "surface": "bench"})

    assert body.scene == uuid.UUID(_TSBSB_SCENE)
    assert body.content is None
    assert body.solus_written() is True
    assert MessageCreate(content="hi", surface="bench").scene is None


@pytest.mark.parametrize(
    "extra",
    [
        {"content": "run it"},
        {"screenshot": {"media_type": "image/png", "data": "iVBORw0KGgo="}},
        {"resume_confirmation_id": _TSBSB_OTHER},
        {"process_prompt": {"process_id": "p1", "prompt_seq": 0}},
        {"notice": {"kind": "bench", "event": "added", "ref": _TSBSB_OTHER}},
        {"notice": {"kind": "device", "device_ref": "usb:x"}},
        {"answer": {"question_id": _TSBSB_OTHER, "choice": 0}},
    ],
)
def test_a_scene_carries_nothing_else(extra: dict[str, Any]) -> None:
    body = {"scene": _TSBSB_SCENE, "surface": "bench", **extra}

    assert _TSBSB_REASON in _tsbsb_refusal(body)


@pytest.mark.parametrize("surface", [{}, {"surface": None}])
def test_a_scene_without_the_bench_surface_is_refused(surface: dict[str, Any]) -> None:
    assert _TSBSB_SURFACE in _tsbsb_refusal({"scene": _TSBSB_SCENE, **surface})


@pytest.mark.parametrize("surface", ["hardware", "sol", "BENCH", ""])
def test_a_scene_on_another_surface_is_refused(surface: str) -> None:
    _tsbsb_refusal({"scene": _TSBSB_SCENE, "surface": surface})


@pytest.mark.parametrize(
    "scene",
    [
        "worlds/arm.sdf",
        "/home/me/worlds/arm.sdf",
        "arm",
        "",
        7,
        uuid.UUID(_TSBSB_SCENE).int,
        f"{_TSBSB_SCENE} ",
        f" {_TSBSB_SCENE}",
        [_TSBSB_SCENE],
        {"id": _TSBSB_SCENE},
    ],
)
def test_a_scene_is_an_id_never_a_path_or_a_name(scene: Any) -> None:
    _tsbsb_refusal({"scene": scene, "surface": "bench"})
