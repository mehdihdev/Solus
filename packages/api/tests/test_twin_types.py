"""SOLUSDEV-330 P8-02: the twin's frozen shapes (spec 1.2 to 1.6). No database.

Every model refuses an extra key and its out-of-bound values; the cross-field rules hold
(a scene-model root names its model, a not-moved binding says why, a broken link says why);
the bounds equal the caps they mirror; the worst-case pin fits in `PIN_MAX_BYTES`.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any, get_args

import pytest
from pydantic import BaseModel, ValidationError
from solus_api.connectors import step_tessellation
from solus_api.livebench.scene import cad_refresh
from solus_api.livebench.twin import twin_types as tt

LOG = logging.getLogger(__name__)
_TTT_NOW = datetime(2026, 11, 22, 12, 0, tzinfo=UTC)
_TTT_FLOAT = -1.2345678901234567e-05  # a long float repr: the worst case on the wire


def _ttt_id() -> uuid.UUID:
    return uuid.uuid4()


def _ttt_root(**overrides: Any) -> dict[str, Any]:
    return {"id": _ttt_id(), "name": "Arm", "kind": "cad", **overrides}


def _ttt_body(**overrides: Any) -> dict[str, Any]:
    return {
        "cad_node_id": _ttt_id(),
        "name": "Link 1",
        "root_id": _ttt_id(),
        "matrix": [0.0] * 16,
        **overrides,
    }


def _ttt_binding(**overrides: Any) -> dict[str, Any]:
    return {"part_id": _ttt_id(), "cad_node_id": _ttt_id(), "status": "bound", **overrides}


def _ttt_link(**overrides: Any) -> dict[str, Any]:
    return {"state": "live", "cad_node_id": _ttt_id(), "name": "Link 1", **overrides}


def _ttt_joint(**overrides: Any) -> dict[str, Any]:
    return {
        "id": _ttt_id(),
        "kind": "revolute",
        "parent_body": _ttt_id(),
        "child_body": _ttt_id(),
        "axis": [0.0, 0.0, 1.0],
        "origin_m": [0.0, 0.0, 0.0],
        "from_mate_order": True,
        **overrides,
    }


_TTT_VALID: list[tuple[type[BaseModel], dict[str, Any]]] = [
    (tt.TwinRootOut, _ttt_root()),
    (tt.TwinMeshRef, {"mesh_id": _ttt_id(), "key": "k", "status": "ready"}),
    (tt.TwinBody, _ttt_body()),
    (tt.TwinJoint, _ttt_joint()),
    (tt.TwinGroup, {"id": _ttt_id(), "name": "Wrist"}),
    (tt.TwinBinding, _ttt_binding()),
    (tt.CadLinkOut, _ttt_link()),
    (tt.TwinOut, {}),
    (tt.CadNodeRow, {"id": _ttt_id(), "name": "Arm", "kind": "assembly", "source_name": "S"}),
    (tt.CadNodesOut, {}),
    (tt.MeshRequestIn, {"cad_node_ids": [_ttt_id()]}),
    (tt.MeshRequestOut, {"queued": 0, "ready": 0, "refused": 0}),
    (tt.TwinPinIn, {}),
]


@pytest.mark.parametrize(("model", "payload"), _TTT_VALID, ids=lambda v: getattr(v, "__name__", ""))
def test_every_model_accepts_its_minimal_shape_and_refuses_an_extra_key(
    model: type[BaseModel], payload: dict[str, Any]
) -> None:
    model.model_validate(payload)
    with pytest.raises(ValidationError):
        model.model_validate({**payload, "extra": 1})


@pytest.mark.parametrize("size", [15, 17])
def test_a_body_matrix_is_exactly_sixteen_floats(size: int) -> None:
    with pytest.raises(ValidationError):
        tt.TwinBody.model_validate(_ttt_body(matrix=[0.0] * size))


@pytest.mark.parametrize("field", ["bbox_min_m", "bbox_max_m"])
def test_a_bbox_of_two_floats_is_refused(field: str) -> None:
    with pytest.raises(ValidationError):
        tt.TwinBody.model_validate(_ttt_body(**{field: [0.0, 0.0]}))


def test_a_mesh_key_of_2049_characters_is_refused() -> None:
    ref = {"mesh_id": _ttt_id(), "status": "ready"}
    tt.TwinMeshRef.model_validate({**ref, "key": "k" * tt.TWIN_KEY_MAX_CHARS})
    with pytest.raises(ValidationError):
        tt.TwinMeshRef.model_validate({**ref, "key": "k" * 2049})


@pytest.mark.parametrize(
    ("field", "row", "count"),
    [("bodies", _ttt_body, 129), ("roots", _ttt_root, 9), ("bindings", _ttt_binding, 65)],
)
def test_twin_out_refuses_more_than_its_caps(field: str, row: Any, count: int) -> None:
    tt.TwinOut.model_validate({field: [row() for _ in range(count - 1)]})
    with pytest.raises(ValidationError):
        tt.TwinOut.model_validate({field: [row() for _ in range(count)]})


def test_a_scene_model_root_names_its_model_and_no_other_root_does() -> None:
    model_id = _ttt_id()
    tt.TwinRootOut.model_validate(_ttt_root(kind="scene_model", scene_model_id=model_id))
    with pytest.raises(ValidationError):
        tt.TwinRootOut.model_validate(_ttt_root(kind="scene_model"))
    for kind in ("cad", "auto"):
        with pytest.raises(ValidationError):
            tt.TwinRootOut.model_validate(_ttt_root(kind=kind, scene_model_id=model_id))


def test_a_not_moved_binding_says_why() -> None:
    tt.TwinBinding.model_validate(_ttt_binding(status="not_moved", reason="two_joints"))
    with pytest.raises(ValidationError):
        tt.TwinBinding.model_validate(_ttt_binding(status="not_moved"))


def test_a_bound_binding_carries_only_the_zero_out_of_range_reason() -> None:
    tt.TwinBinding.model_validate(_ttt_binding(reason="zero_out_of_range"))
    with pytest.raises(ValidationError):
        tt.TwinBinding.model_validate(_ttt_binding(reason="two_joints"))


def test_a_binding_direction_defaults_to_one() -> None:
    assert tt.TwinBinding.model_validate(_ttt_binding()).direction == 1


@pytest.mark.parametrize("direction", [1, -1])
def test_a_binding_direction_of_one_or_minus_one_is_taken(direction: int) -> None:
    binding = tt.TwinBinding.model_validate(_ttt_binding(direction=direction))
    assert binding.direction == direction


@pytest.mark.parametrize("direction", [0, 2, 1.5, "1", True])
def test_any_other_binding_direction_is_refused(direction: object) -> None:
    with pytest.raises(ValidationError):
        tt.TwinBinding.model_validate(_ttt_binding(direction=direction))


def test_a_link_reason_is_set_exactly_when_the_link_is_broken() -> None:
    tt.CadLinkOut.model_validate(
        _ttt_link(state="broken", reason="removed_from_cad", broken_at=_TTT_NOW)
    )
    with pytest.raises(ValidationError):
        tt.CadLinkOut.model_validate(_ttt_link(state="broken"))
    with pytest.raises(ValidationError):
        tt.CadLinkOut.model_validate(_ttt_link(reason="link_retracted"))
    with pytest.raises(ValidationError):
        tt.CadLinkOut.model_validate(_ttt_link(state="broken", reason="source_disconnected"))


@pytest.mark.parametrize("count", [0, 129])
def test_a_mesh_request_takes_one_to_128_ids(count: int) -> None:
    with pytest.raises(ValidationError):
        tt.MeshRequestIn.model_validate({"cad_node_ids": [_ttt_id() for _ in range(count)]})


def test_a_body_name_of_161_characters_is_refused() -> None:
    tt.TwinBody.model_validate(_ttt_body(name="n" * tt.TWIN_NAME_MAX_CHARS))
    with pytest.raises(ValidationError):
        tt.TwinBody.model_validate(_ttt_body(name="n" * 161))


def test_every_twin_reason_of_the_spec_is_accepted() -> None:
    words = {
        "no_stored_geometry", "too_large", "too_detailed", "unreadable", "preparing",
        "connection_revoked", "no_geometry_here", "over_twin_cap", "not_in_workspace", "no_size",
    }  # fmt: skip
    assert set(get_args(tt.TwinReason)) == words
    for word in words:
        assert tt.TwinBody.model_validate(_ttt_body(reason=word)).reason == word


def test_the_bounds_equal_the_caps_they_mirror() -> None:
    assert tt.TWIN_MAX_TRIANGLES == step_tessellation.MAX_TRIANGLES
    assert tt.TWIN_MAX_BODIES == 128
    assert tt.MESH_ELEMENT_MAX_KEYS == 128
    assert tt.TWIN_ID_PATTERN == cad_refresh._ID.pattern


def test_the_module_defines_no_joint_zero_name() -> None:
    assert [name for name in vars(tt) if name.startswith("TWIN_ZERO")] == []


def _ttt_full_body() -> dict[str, Any]:
    return _ttt_body(
        name="n" * tt.TWIN_NAME_MAX_CHARS,
        group_id=_ttt_id(),
        parent_body=_ttt_id(),
        joint_id=_ttt_id(),
        matrix=[_TTT_FLOAT] * 16,
        bbox_min_m=[_TTT_FLOAT] * 3,
        bbox_max_m=[_TTT_FLOAT] * 3,
        mesh={
            "mesh_id": _ttt_id(),
            "key": "k" * tt.TWIN_KEY_MAX_CHARS,
            "status": "refused",
            "triangles": tt.TWIN_MAX_TRIANGLES,
        },
        reason="connection_revoked",
        linked_part_id=_ttt_id(),
    )


def _ttt_worst_pin() -> tt.TwinOut:
    name = "n" * tt.TWIN_NAME_MAX_CHARS
    return tt.TwinOut.model_validate(
        {
            "roots": [
                _ttt_root(
                    name=name, kind="scene_model", robot_id=_ttt_id(), scene_model_id=_ttt_id()
                )
                for _ in range(tt.TWIN_MAX_ROOTS)
            ],
            "bodies": [_ttt_full_body() for _ in range(tt.TWIN_MAX_BODIES)],
            "joints": [
                _ttt_joint(kind="prismatic", axis=[_TTT_FLOAT] * 3, origin_m=[_TTT_FLOAT] * 3)
                for _ in range(tt.TWIN_MAX_BODIES)
            ],
            "groups": [{"id": _ttt_id(), "name": name} for _ in range(tt.TWIN_MAX_GROUPS)],
            "bindings": [
                _ttt_binding(
                    status="not_moved",
                    reason="two_position_channels",
                    joint_id=_ttt_id(),
                    channel="c" * 128,
                    zero=_TTT_FLOAT,
                    direction=-1,
                    zero_state="out_of_range",
                    lower=_TTT_FLOAT,
                    upper=_TTT_FLOAT,
                )
                for _ in range(tt.TWIN_MAX_PARTS)
            ],
            "links": [
                _ttt_link(state="broken", name=name, reason="link_retracted", broken_at=_TTT_NOW)
                for _ in range(tt.TWIN_MAX_PARTS)
            ],
            "synced_at": _TTT_NOW,
            "cut": 10_000,
            "pinned": True,
        }
    )


def test_the_worst_case_pin_fits_in_pin_max_bytes() -> None:
    size = len(_ttt_worst_pin().model_dump_json().encode())
    LOG.info("twin_types.worst_pin_bytes", extra={"bytes": size, "cap": tt.PIN_MAX_BYTES})
    print(f"worst-case pin: {size} bytes of {tt.PIN_MAX_BYTES}")  # noqa: T201 - the card asks the test to print it
    assert size < tt.PIN_MAX_BYTES
