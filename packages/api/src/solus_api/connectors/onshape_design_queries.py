"""Selector and scope queries for compiled design steps (ADR-047.5, docs/api/onshape-design.md
section 5).

A `queryString` is built ONLY from finite numbers (anchor points the local preview computed) and
Onshape ids that came from Onshape responses or its parts list. Model text (names, labels, plan
ids) never enters one: every id is checked against a closed alphabet before it is interpolated,
and a failure raises rather than escaping or truncating.

RISK R1 (docs/api/onshape-design.md section 5): these point-containment queries are not yet
verified against a live Part Studio. If Onshape refuses a `queryString` query, the documented
fallback is a `bodydetails` read after each geometry-creating feature and deterministic ids
matched by the anchor point. Live verification (T9) decides; the seam is `entity_query`.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal

from solus_api.connectors.onshape import ONSHAPE_ID_RE
from solus_api.connectors.onshape_add_feature import _QUANTITY_RE, DEFAULT_PLANES
from solus_api.connectors.onshape_cut import FEATURE_ID_RE
from solus_api.connectors.onshape_design_steps import Ids

Vec3 = tuple[float, float, float]
EntityKind = Literal["FACE", "EDGE"]
Inference = Literal["CENTROID", "CENTER"]

_QUERY_TYPE: Final = "BTMIndividualQuery-138"
_ENTITY_KINDS: Final = frozenset({"FACE", "EDGE"})
_DECIMALS: Final = 9
_INFERENCES: Final = frozenset({"CENTROID", "CENTER"})
#: Instance ids Onshape issues may hold `+` and `/` (see `onshape_authoring`).
_INSTANCE_ID_RE: Final = re.compile(r"[A-Za-z0-9_+/-]{1,128}")
#: Plan plane -> Onshape default plane name (docs/api/onshape-design.md section 1).
PLANE_NAMES: Final = {"XY": "Top", "XZ": "Front", "YZ": "Right"}


def plain_number(value: float) -> str:
    """A finite number as plain decimal text: no exponent, no trailing zeros, never `-0`."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError("a query number must be finite")
    text = format(round(float(value), _DECIMALS), "f").rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def quantity(value: float, unit: str) -> str:
    """An Onshape quantity literal such as `3.2 mm`, held to the same grammar as `add_feature`."""
    text = f"{plain_number(value)} {unit}"
    if _QUANTITY_RE.fullmatch(text) is None:
        raise ValueError("quantity is outside the literal grammar")
    return text


@dataclass(frozen=True)
class BodyRef:
    """Where a body lives in Onshape: an existing part (`part_id`, from the parts list) or a
    body a step of this plan creates (`created_by`, that step's key; its feature id is known once
    it has been posted)."""

    part_id: str | None = None
    created_by: str | None = None

    def __post_init__(self) -> None:
        if (self.part_id is None) == (self.created_by is None):
            raise ValueError("a body ref names exactly one of part_id and created_by")


def _part_id(value: str) -> str:
    if ONSHAPE_ID_RE.fullmatch(value) is None:
        raise ValueError("part id is not an Onshape id")
    return value


def _feature_id(ids: Ids, key: str) -> str:
    feature_id = ids.feature(key)
    if FEATURE_ID_RE.fullmatch(feature_id) is None:
        raise ValueError("feature id is not a safe Onshape id")
    return feature_id


def _created_body(ref: BodyRef, ids: Ids) -> str:
    assert ref.created_by is not None
    return f'qCreatedBy(makeId("{_feature_id(ids, ref.created_by)}"), EntityType.BODY)'


def body_expression(ref: BodyRef, ids: Ids) -> str:
    """The FeatureScript query for a body."""
    if ref.part_id is not None:
        return f'qTransient("{_part_id(ref.part_id)}")'
    return _created_body(ref, ids)


def entity_query(ref: BodyRef, kind: EntityKind, point: Vec3, ids: Ids) -> dict[str, Any]:
    """The face or edge of `ref`'s body that contains the anchor `point` (millimetres)."""
    if kind not in _ENTITY_KINDS:
        raise ValueError("entity kind must be FACE or EDGE")
    x, y, z = (plain_number(c) for c in point)
    owned = f"qOwnedByBody({body_expression(ref, ids)}, EntityType.{kind})"
    string = f"query=qContainsPoint({owned}, vector({x}, {y}, {z}) * millimeter);"
    return {"btType": _QUERY_TYPE, "queryString": string}


def scope_query(ref: BodyRef, ids: Ids) -> dict[str, Any]:
    """The boolean scope of an ADD or REMOVE: one explicit body, never the default scope. An
    existing part uses the live-proven deterministic id (as `onshape.extrude_cut`)."""
    if ref.part_id is not None:
        return {"btType": _QUERY_TYPE, "deterministicIds": [_part_id(ref.part_id)]}
    return {"btType": _QUERY_TYPE, "queryString": f"query={_created_body(ref, ids)};"}


def default_plane_query(plane: str) -> dict[str, Any]:
    """One of Onshape's default planes. NOT YET LIVE-VERIFIED (see `DEFAULT_PLANES`)."""
    return {"btType": _QUERY_TYPE, "deterministicIds": [DEFAULT_PLANES[PLANE_NAMES[plane]]]}


def plane_query(plane_key: str, ids: Ids) -> dict[str, Any]:
    """The face a construction plane feature (already posted) created."""
    created = f'qCreatedBy(makeId("{_feature_id(ids, plane_key)}"), EntityType.FACE)'
    return {"btType": _QUERY_TYPE, "queryString": f"query={created};"}


def occurrence_query(path: Sequence[str], inference: Inference, point: Vec3) -> dict[str, Any]:
    """An implicit mate connector on the face of one assembly occurrence (`path` of instance
    ids from Onshape; empty for a part already in the assembly) containing the anchor `point`,
    in the assembly frame. NOT YET LIVE-VERIFIED (risk R1b): whether Onshape evaluates the point
    in the assembly or the occurrence's own frame."""
    if inference not in _INFERENCES or not all(_INSTANCE_ID_RE.fullmatch(p) for p in path):
        raise ValueError("unsupported inference type or occurrence path")
    x, y, z = (plain_number(c) for c in point)
    faces = "qEverything(EntityType.FACE)"
    return {
        "btType": "BTMInferenceQueryWithOccurrence-1083",
        "inferenceType": inference,
        "path": list(path),
        "queryString": f"query=qContainsPoint({faces}, vector({x}, {y}, {z}) * millimeter);",
    }
