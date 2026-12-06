"""The JSON bodies of compiled design steps (docs/api/onshape-design.md section 5).

Encodings are the existing, mostly live-proven ones, reused rather than redone: the extrude
parameters of `onshape_cut` (enums, region query, depth quantity, boolean scope), the sketch of
`onshape_sketch`, the instance payload of `onshape_authoring`, the transform of `onshape_move` and
the mate of `onshape_mates`.

Not yet live-verified (T9 decides, each is a parameter id or enum value from the FeatureScript
standard library rather than from a recorded call): the `cPlane` parameters (`cplaneType` OFFSET,
`entities`, `offset`, `oppositeDirection`), the extrude end condition `SYMMETRIC`, the `fillet`
(`entities`, `radius`) and `chamfer` (`chamferType` EQUAL_OFFSETS, `entities`, `width`)
parameters, and the mate offset (`mateOffsetEnabled`, `mateOffsetDistanceZ`) on every mate kind.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, Final

from solus_api.connectors.onshape_cut import _enums
from solus_api.connectors.onshape_design_queries import quantity
from solus_api.connectors.onshape_design_steps import DesignTarget, Ids
from solus_api.connectors.onshape_mates import _ENUMS, _FLAGS

_MATE_KINDS: Final = {
    "fastened": "FASTENED",
    "revolute": "REVOLUTE",
    "slider": "SLIDER",
    "cylindrical": "CYLINDRICAL",
    "planar": "PLANAR",
}
_BOUNDS: Final = frozenset({"BLIND", "SYMMETRIC", "THROUGH_ALL"})
_OPERATIONS: Final = frozenset({"NEW", "ADD", "REMOVE"})
_TRANSLATION: Final = (3, 7, 11)
_METRES_PER_MM: Final = 0.001


def envelope(ids: Ids, feature: dict[str, Any]) -> dict[str, Any]:
    """A feature POST body: chained to the previous response's microversion, skew rejected, and
    carrying the serialization and library versions once an earlier response has revealed them."""
    return {
        **ids.versions,
        "rejectMicroversionSkew": True,
        "sourceMicroversion": ids.microversion,
        "feature": feature,
    }


def _feature(feature_type: str, name: str, parameters: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "btType": "BTMFeature-134",
        "featureType": feature_type,
        "name": name,
        "suppressed": False,
        "parameters": parameters,
    }


def _quantity(parameter_id: str, expression: str) -> dict[str, Any]:
    return {
        "btType": "BTMParameterQuantity-147",
        "parameterId": parameter_id,
        "expression": expression,
    }


def _boolean(parameter_id: str, value: bool) -> dict[str, Any]:
    return {"btType": "BTMParameterBoolean-144", "parameterId": parameter_id, "value": value}


def _enum(parameter_id: str, enum_name: str, value: str) -> dict[str, Any]:
    return {
        "btType": "BTMParameterEnum-145",
        "parameterId": parameter_id,
        "enumName": enum_name,
        "value": value,
    }


def _queries(parameter_id: str, queries: Sequence[dict[str, Any]]) -> dict[str, Any]:
    return {
        "btType": "BTMParameterQueryList-148",
        "parameterId": parameter_id,
        "queries": list(queries),
    }


def plane_feature(name: str, base_plane: dict[str, Any], offset_mm: float) -> dict[str, Any]:
    """A construction plane offset from a default plane; a negative offset flips the direction."""
    return _feature(
        "cPlane",
        name,
        [
            _queries("entities", [base_plane]),
            _enum("cplaneType", "CPlaneType", "OFFSET"),
            _quantity("offset", quantity(abs(offset_mm), "mm")),
            _boolean("oppositeDirection", offset_mm < 0),
        ],
    )


def sketch_feature(
    name: str, plane: dict[str, Any], entities: list[dict[str, Any]]
) -> dict[str, Any]:
    return {
        "btType": "BTMSketch-151",
        "featureType": "newSketch",
        "name": name,
        "suppressed": False,
        "parameters": [_queries("sketchPlane", [plane])],
        "entities": entities,
        "constraints": [],
    }


def extrude_feature(
    name: str,
    *,
    operation: str,
    bound: str,
    depth_mm: float | None,
    opposite: bool,
    sketch_feature_id: str,
    scope: dict[str, Any] | None,
) -> dict[str, Any]:
    """An extrude of every region of a sketch: NEW (a new body), or ADD / REMOVE scoped to one
    explicit body. The first three parameters follow `onshape_cut` exactly."""
    if operation not in _OPERATIONS or bound not in _BOUNDS:
        raise ValueError("unsupported extrude operation or end condition")
    if (operation != "NEW") != (scope is not None):
        raise ValueError("an ADD or REMOVE extrude needs a scope; a NEW one has none")
    if (bound != "THROUGH_ALL") != (depth_mm is not None):
        raise ValueError("a blind or symmetric extrude needs a depth; through-all has none")
    enums = {**_enums(operation), "endBound": ("BoundingType", bound)}
    parameters = [_enum(key, enum_name, value) for key, (enum_name, value) in enums.items()]
    region = {
        "btType": "BTMIndividualSketchRegionQuery-140",
        "featureId": sketch_feature_id,
        "filterInnerLoops": True,
    }
    parameters.append(_queries("entities", [region]))
    if depth_mm is not None:
        parameters.append(_quantity("depth", quantity(depth_mm, "mm")))
    parameters.append(_boolean("oppositeDirection", opposite))
    if scope is not None:
        parameters += [_queries("booleanScope", [scope]), _boolean("defaultScope", False)]
    return _feature("extrude", name, parameters)


def fillet_feature(name: str, edges: Sequence[dict[str, Any]], radius_mm: float) -> dict[str, Any]:
    return _feature(
        "fillet",
        name,
        [_queries("entities", edges), _quantity("radius", quantity(radius_mm, "mm"))],
    )


def chamfer_feature(name: str, edges: Sequence[dict[str, Any]], size_mm: float) -> dict[str, Any]:
    """An equal-distance chamfer."""
    return _feature(
        "chamfer",
        name,
        [
            _queries("entities", edges),
            _enum("chamferType", "ChamferType", "EQUAL_OFFSETS"),
            _quantity("width", quantity(size_mm, "mm")),
        ],
    )


def instance_body(target: DesignTarget, part_id: str, ids: Ids) -> dict[str, Any]:
    """One instance of a part of the target Part Studio (as `onshape_authoring`)."""
    return {
        "documentId": target.document_id,
        "elementId": target.element_id,
        "partId": part_id,
        "microversionId": ids.microversion,
        "isAssembly": False,
        "isWholePartStudio": False,
        "isHidden": False,
        "isSuppressed": False,
    }


def move_body(instance_id: str, transform_mm: Sequence[float]) -> dict[str, Any]:
    """A relative rigid move of one instance: the preview's `MateMove` exactly, translation in
    metres. (`onshape_move` posts absolute poses; the preview's move is a delta.)"""
    if len(transform_mm) != 16 or not all(math.isfinite(v) for v in transform_mm):
        raise ValueError("a transform is 16 finite numbers")
    metric = [
        v * _METRES_PER_MM if index in _TRANSLATION else v for index, v in enumerate(transform_mm)
    ]
    return {"occurrences": [{"path": [instance_id]}], "transform": metric, "isRelative": True}


def mate_feature(
    name: str, kind: str, connectors: Sequence[dict[str, Any]], offset_mm: float
) -> dict[str, Any]:
    """A mate between two implicit mate connectors (moving first, fixed second), with the
    fixed face's gap as the Z offset when nonzero. Parameters follow `onshape_mates`."""
    if kind not in _MATE_KINDS:
        raise ValueError("unsupported mate kind")
    enums = {**_ENUMS["mate"], "mateType": ("Mate type", _MATE_KINDS[kind])}
    parameters = [_enum(key, enum_name, value) for key, (enum_name, value) in enums.items()]
    parameters.insert(
        1,
        {
            "btType": "BTMParameterQueryWithOccurrenceList-67",
            "parameterId": "mateConnectorsQuery",
            "queries": list(connectors),
        },
    )
    flags = {**_FLAGS["mate"], "mateOffsetEnabled": offset_mm != 0}
    parameters += [_boolean(key, value) for key, value in flags.items()]
    if offset_mm != 0:
        parameters.append(_quantity("mateOffsetDistanceZ", quantity(offset_mm, "mm")))
    return {
        "btType": "BTMMate-64",
        "featureType": "mate",
        "name": name,
        "suppressed": False,
        "version": 2,
        "parameters": parameters,
    }
