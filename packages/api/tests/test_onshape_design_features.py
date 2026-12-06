"""Feature payload builders: the JSON bodies the executor posts."""

from __future__ import annotations

from typing import Any

import pytest
from solus_api.connectors.onshape_design_features import (
    chamfer_feature,
    envelope,
    extrude_feature,
    fillet_feature,
    instance_body,
    mate_feature,
    move_body,
    plane_feature,
    sketch_feature,
)
from solus_api.connectors.onshape_design_steps import DesignTarget, Ids

IDS = Ids(microversion="mv1").with_microversion("mv1", {"libraryVersion": 9})
QUERY = {"btType": "BTMIndividualQuery-138", "queryString": "query=qNothing();"}


def _params(feature: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {p["parameterId"]: p for p in feature["parameters"]}


def test_envelope_chains_the_microversion_and_rejects_skew() -> None:
    body = envelope(IDS, {"btType": "BTMFeature-134"})
    assert body == {
        "libraryVersion": 9,
        "rejectMicroversionSkew": True,
        "sourceMicroversion": "mv1",
        "feature": {"btType": "BTMFeature-134"},
    }


def test_envelope_without_known_versions_omits_them() -> None:
    body = envelope(Ids(microversion="mv2"), {"btType": "BTMFeature-134"})
    assert set(body) == {"rejectMicroversionSkew", "sourceMicroversion", "feature"}


def test_offset_plane_is_a_cplane_from_a_default_plane() -> None:
    feature = plane_feature("Plane at 12", {"btType": "BTMIndividualQuery-138"}, 12.0)
    params = _params(feature)
    assert feature["btType"] == "BTMFeature-134" and feature["featureType"] == "cPlane"
    assert params["cplaneType"]["value"] == "OFFSET"
    assert params["offset"]["expression"] == "12 mm"
    assert params["oppositeDirection"]["value"] is False
    assert params["entities"]["queries"] == [{"btType": "BTMIndividualQuery-138"}]


def test_a_negative_plane_offset_flips_the_direction_instead() -> None:
    params = _params(plane_feature("p", QUERY, -7.5))
    assert params["offset"]["expression"] == "7.5 mm"
    assert params["oppositeDirection"]["value"] is True


def test_sketch_feature_binds_the_plane_and_carries_the_entities() -> None:
    feature = sketch_feature("Mount sketch", QUERY, [{"entityId": "e1"}])
    assert feature["btType"] == "BTMSketch-151" and feature["featureType"] == "newSketch"
    (plane,) = feature["parameters"]
    assert plane["parameterId"] == "sketchPlane" and plane["queries"] == [QUERY]
    assert feature["entities"] == [{"entityId": "e1"}]
    assert feature["constraints"] == []


def _extrude(**overrides: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "operation": "NEW",
        "bound": "BLIND",
        "depth_mm": 12.0,
        "opposite": False,
        "sketch_feature_id": "FsK1",
        "scope": None,
    }
    return extrude_feature("Mount", **{**args, **overrides})


def test_a_new_body_extrude_has_no_boolean_scope() -> None:
    feature = _extrude()
    params = _params(feature)
    assert feature["featureType"] == "extrude"
    assert params["operationType"]["value"] == "NEW"
    assert params["endBound"]["value"] == "BLIND"
    assert params["depth"]["expression"] == "12 mm"
    assert params["oppositeDirection"]["value"] is False
    assert "booleanScope" not in params and "defaultScope" not in params


def test_extrude_regions_come_from_the_sketch_feature_id() -> None:
    (query,) = _params(_extrude())["entities"]["queries"]
    assert query == {
        "btType": "BTMIndividualSketchRegionQuery-140",
        "featureId": "FsK1",
        "filterInnerLoops": True,
    }


def test_a_remove_extrude_is_scoped_to_one_body() -> None:
    params = _params(_extrude(operation="REMOVE", scope=QUERY))
    assert params["operationType"]["value"] == "REMOVE"
    assert params["booleanScope"]["queries"] == [QUERY]
    assert params["defaultScope"]["value"] is False


def test_through_all_has_no_depth() -> None:
    params = _params(_extrude(operation="REMOVE", bound="THROUGH_ALL", depth_mm=None, scope=QUERY))
    assert params["endBound"]["value"] == "THROUGH_ALL"
    assert "depth" not in params


def test_a_scoped_operation_without_a_scope_is_refused() -> None:
    with pytest.raises(ValueError):
        _extrude(operation="ADD", scope=None)


def test_a_blind_extrude_needs_a_depth() -> None:
    with pytest.raises(ValueError):
        _extrude(depth_mm=None)


def test_fillet_takes_edge_queries_and_a_radius() -> None:
    feature = fillet_feature("Round", [QUERY, QUERY], 1.5)
    params = _params(feature)
    assert feature["featureType"] == "fillet"
    assert params["entities"]["queries"] == [QUERY, QUERY]
    assert params["radius"]["expression"] == "1.5 mm"


def test_chamfer_is_equal_distance() -> None:
    feature = chamfer_feature("Break", [QUERY], 0.5)
    params = _params(feature)
    assert feature["featureType"] == "chamfer"
    assert params["chamferType"]["value"] == "EQUAL_OFFSETS"
    assert params["width"]["expression"] == "0.5 mm"


def test_instance_body_inserts_one_part_of_the_part_studio() -> None:
    target = DesignTarget(
        document_id="d" * 24, workspace_id="w" * 24, element_id="e" * 24, assembly_id="a" * 24
    )
    body = instance_body(target, "JHD", IDS)
    assert body == {
        "documentId": "d" * 24,
        "elementId": "e" * 24,
        "partId": "JHD",
        "microversionId": "mv1",
        "isAssembly": False,
        "isWholePartStudio": False,
        "isHidden": False,
        "isSuppressed": False,
    }


def test_move_body_converts_translation_to_metres_and_is_relative() -> None:
    transform = (1.0, 0, 0, 25.0, 0, 1.0, 0, -10.0, 0, 0, 1.0, 5.0, 0, 0, 0, 1.0)
    body = move_body("Iabc", transform)
    assert body["occurrences"] == [{"path": ["Iabc"]}]
    assert body["isRelative"] is True
    assert body["transform"] == [1.0, 0, 0, 0.025, 0, 1.0, 0, -0.01, 0, 0, 1.0, 0.005, 0, 0, 0, 1.0]


def test_move_body_refuses_a_malformed_transform() -> None:
    with pytest.raises(ValueError):
        move_body("Iabc", (1.0,) * 15)
    with pytest.raises(ValueError):
        move_body("Iabc", (float("nan"),) * 16)


def test_mate_feature_without_offset() -> None:
    feature = mate_feature("Fasten", "fastened", [QUERY, QUERY], 0.0)
    params = _params(feature)
    assert feature["btType"] == "BTMMate-64" and feature["featureType"] == "mate"
    assert feature["version"] == 2
    assert params["mateType"]["value"] == "FASTENED"
    assert params["mateConnectorsQuery"]["btType"] == "BTMParameterQueryWithOccurrenceList-67"
    assert params["mateConnectorsQuery"]["queries"] == [QUERY, QUERY]
    assert params["mateOffsetEnabled"]["value"] is False
    assert "mateOffsetDistanceZ" not in params


def test_mate_feature_with_a_gap_enables_the_offset() -> None:
    params = _params(mate_feature("Fasten", "planar", [QUERY, QUERY], 1.25))
    assert params["mateType"]["value"] == "PLANAR"
    assert params["mateOffsetEnabled"]["value"] is True
    assert params["mateOffsetDistanceZ"]["expression"] == "1.25 mm"


def test_mate_kind_is_a_closed_set() -> None:
    with pytest.raises(ValueError):
        mate_feature("x", "ball; drop", [QUERY, QUERY], 0.0)
