"""Pose-preserving SLIDER, CYLINDRICAL, PLANAR and BALL mates.

Onshape mates align connector Z axes; with ``primaryAxisAlignment`` true (its
default) the two Z axes end up opposed, as fastened and revolute already assume.
A mate is written only when the measured world frames already satisfy it, so
applying it cannot move an occurrence. With ``d = first_origin - second_origin``
and ``z1``/``z2`` the world Z axes (tolerance 1e-8):

* SLIDER: ``z1 == -z2``, ``d`` parallel to ``z1`` (any length), and the X/Y
  bases related by a native quarter turn exactly as for fastened. No offset.
* CYLINDRICAL: revolute's coaxial rule: ``z1 == +-z2`` (same direction posts
  primaryAxisAlignment false), ``d`` parallel to ``z1``; ``d`` must be zero or
  ``axial_offset_m`` must equal ``dot(d, z1)``.
* PLANAR: ``z1 == -z2``; ``dot(d, z1)`` must be zero or equal
  ``axial_offset_m``. Any in-plane offset or rotation is allowed.
* BALL: ``|d| == 0``. Axes are free.
"""

from __future__ import annotations

import math
from typing import Any

import httpx

from solus_api.connectors.contracts import ConnectorError
from solus_api.connectors.onshape import OnshapeConnector
from solus_api.connectors.onshape_circle_geometry import _connector_frame, _number, _poses
from solus_api.connectors.onshape_fastened_geometry import _alignment
from solus_api.connectors.onshape_mate_offsets import (
    _NATIVE_OFFSET_BOUND_M,
    _TOLERANCE,
    _path,
    measure_revolute_offset,
)
from solus_api.connectors.onshape_mates import (
    FastenedMateArgs,
    MateType,
    RevoluteMateArgs,
    _create,
    _preview,
)
from solus_api.connectors.onshape_ops import OnshapeOperation

_RULES = {
    "SLIDER": "collinear opposed connector Z axes with a native quarter-turn X alignment",
    "CYLINDRICAL": "coaxial connector Z axes, coincident or at axial_offset_m",
    "PLANAR": "opposed connector Z axes with coplanar origins, or at axial_offset_m",
    "BALL": "coincident connector origins",
}

MOTION = {
    "REVOLUTE": "One rotational degree of freedom",
    "SLIDER": "One translational degree of freedom along Z",
    "CYLINDRICAL": "Rotation about and translation along Z",
    "PLANAR": "Translation in the XY plane and rotation about Z",
    "BALL": "Three rotational degrees of freedom about the shared origin",
}


def _refuse(mate_type: str) -> ConnectorError:
    return ConnectorError(
        "config_invalid",
        f"{mate_type} mating requires {_RULES[mate_type]} that preserve the observed pose. "
        "Align the connectors first with onshape.move_instance (mode=snap or relative).",
    )


def _frames(
    root: dict[str, Any], first_id: str, second_id: str
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """World frames (with bases) of two connectors on distinct leaf occurrences."""
    paths = [_path(root, identity) for identity in (first_id, second_id)]
    if paths[0] == paths[1]:
        raise ConnectorError("config_invalid", "Mate connectors must be on distinct occurrences")
    poses = _poses(root)
    for path in paths:
        if any(len(other) > len(path) and other[: len(path)] == tuple(path) for other in poses):
            raise ConnectorError("config_invalid", "Mate connectors must be on part occurrences")
    first, second = (
        {
            key: [_number(v) for v in values]
            for key, values in _connector_frame(root, identity, path, include_basis=True).items()
        }
        for identity, path in zip((first_id, second_id), paths, strict=True)
    )
    common = {
        "first_frame": first,
        "second_frame": second,
        "first_occurrence_path": paths[0],
        "second_occurrence_path": paths[1],
    }
    return first, second, common


def _opposed(first: dict[str, Any], second: dict[str, Any]) -> bool:
    return math.dist(first["axis"], [-v for v in second["axis"]]) <= _TOLERANCE


def _separation(first: dict[str, Any], second: dict[str, Any]) -> tuple[list[float], float]:
    delta = [_number(a - b) for a, b in zip(first["origin"], second["origin"], strict=True)]
    return delta, _number(sum(d * z for d, z in zip(delta, first["axis"], strict=True)))


def _slider(root: dict[str, Any], first_id: str, second_id: str) -> dict[str, Any]:
    first, second, common = _frames(root, first_id, second_id)
    delta, along = _separation(first, second)
    if math.hypot(*(d - along * z for d, z in zip(delta, first["axis"], strict=True))) > _TOLERANCE:
        raise _refuse("SLIDER")
    try:
        # Fastened's quarter-turn rule, judged with the origins slid together along Z.
        label = _alignment(first, {**second, "origin": first["origin"]})
    except ConnectorError:
        raise _refuse("SLIDER") from None
    return {"alignment": {**common, "secondary_axis_alignment": label}}


def _planar(
    root: dict[str, Any], first_id: str, second_id: str, requested: float | None
) -> dict[str, Any]:
    first, second, common = _frames(root, first_id, second_id)
    _, measured = _separation(first, second)
    target = 0.0 if requested is None else _number(requested)
    if (
        not _opposed(first, second)
        or abs(measured) > _NATIVE_OFFSET_BOUND_M
        or abs(target - measured) > _TOLERANCE
    ):
        raise _refuse("PLANAR")
    applied = 0.0 if requested is None else measured
    return {
        "offset": {
            **common,
            "measured_offset_m": measured,
            "applied_offset_m": applied,
            "primary_axis_alignment": True,
        }
    }


def _ball(root: dict[str, Any], first_id: str, second_id: str) -> dict[str, Any]:
    first, second, common = _frames(root, first_id, second_id)
    if math.dist(first["origin"], second["origin"]) > _TOLERANCE:
        raise _refuse("BALL")
    return {"coincidence": common}


def measure_mate_type(
    root: dict[str, Any], mate_type: MateType, args: FastenedMateArgs
) -> dict[str, Any]:
    """Selected geometry for one new mate type, or a config_invalid refusal."""
    first_id, second_id = args.first_connector_id, args.second_connector_id
    requested = args.axial_offset_m if isinstance(args, RevoluteMateArgs) else None
    if mate_type == "SLIDER":
        return _slider(root, first_id, second_id)
    if mate_type == "PLANAR":
        return _planar(root, first_id, second_id, requested)
    if mate_type == "BALL":
        return _ball(root, first_id, second_id)
    if mate_type != "CYLINDRICAL":
        raise ConnectorError("config_invalid", "Unsupported mate type")
    try:
        return {"offset": measure_revolute_offset(root, first_id, second_id, requested)}
    except ConnectorError as error:
        if error.code != "config_invalid":
            raise
        raise _refuse("CYLINDRICAL") from None


_RECIPE = (
    "Create a connector on each part, align them with onshape.move_instance "
    "(mode=snap or relative) if needed, then mate. Poses are read back unchanged. "
    "Requires preview and approval."
)
_DESCRIPTIONS: dict[str, str] = {
    "SLIDER": "Slide along the shared Z axis: connector Z axes collinear and opposed, "
    "X axes a native quarter turn apart; origins may differ along Z only. ",
    "CYLINDRICAL": "Rotate about and slide along a shared axis: coaxial connectors; "
    "if apart, axial_offset_m = dot(first_origin-second_origin, first_world_z) in m. ",
    "PLANAR": "Slide and spin in a plane: connector Z axes opposed, origins coplanar, "
    "or axial_offset_m = their measured normal separation in m. ",
    "BALL": "Spherical joint: connector origins coincident, axes free. ",
}


def _operation(mate_type: MateType) -> OnshapeOperation:
    offset = mate_type in ("CYLINDRICAL", "PLANAR")
    model = RevoluteMateArgs if offset else FastenedMateArgs

    async def preview(
        connector: OnshapeConnector, client: httpx.AsyncClient, args: dict[str, Any]
    ) -> list[dict[str, Any]]:
        return await _preview(connector, client, args, "mate", mate_type)

    async def run(
        connector: OnshapeConnector, client: httpx.AsyncClient, args: dict[str, Any]
    ) -> dict[str, Any]:
        return await _create(connector, client, args, "mate", mate_type)

    return OnshapeOperation(
        name=f"onshape.create_{mate_type.lower()}_mate",
        description=_DESCRIPTIONS[mate_type] + _RECIPE,
        params=model.model_json_schema(),
        returns={"type": "object"},
        run=run,
        preview=preview,
        requires_confirmation=True,
        tags=("onshape", "write"),
    )


#: Register after MATE_OPERATIONS in onshape_ops.every_operation.
MATE_TYPE_OPERATIONS = (
    _operation("SLIDER"),
    _operation("CYLINDRICAL"),
    _operation("PLANAR"),
    _operation("BALL"),
)
