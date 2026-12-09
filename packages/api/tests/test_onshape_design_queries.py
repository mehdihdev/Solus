"""Query strings are built from numbers and Onshape-issued ids only."""

from __future__ import annotations

import math

import pytest
from solus_api.connectors.onshape_design_queries import (
    BodyRef,
    default_plane_query,
    entity_query,
    plain_number,
    plane_query,
    quantity,
    scope_query,
)
from solus_api.connectors.onshape_design_steps import Ids

IDS = Ids(microversion="m").with_feature("mount.ex", "FabC_1").with_feature("plane.XY.5", "Fpl")


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (0, "0"),
        (-0.0, "0"),
        (100.0, "100"),
        (2.5, "2.5"),
        (-12.125, "-12.125"),
        (1e-12, "0"),
        (0.000001, "0.000001"),
        (1234.5, "1234.5"),
    ],
)
def test_num_has_no_exponent_or_trailing_zeros(value: float, text: str) -> None:
    assert plain_number(value) == text


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf, True, "5", None])
def test_num_refuses_non_finite_and_non_numbers(bad: object) -> None:
    with pytest.raises(ValueError):
        plain_number(bad)  # type: ignore[arg-type]


def test_quantity_is_a_literal_with_a_unit() -> None:
    assert quantity(3.2, "mm") == "3.2 mm"
    assert quantity(45, "deg") == "45 deg"


def test_quantity_refuses_values_the_expression_grammar_rejects() -> None:
    with pytest.raises(ValueError):
        quantity(1e12, "mm")


def test_existing_part_face_query_uses_the_transient_part_id() -> None:
    query = entity_query(BodyRef(part_id="JHD"), "FACE", (1.5, -2, 12), IDS)
    assert query == {
        "btType": "BTMIndividualQuery-138",
        "queryString": (
            'query=qContainsPoint(qOwnedByBody(qTransient("JHD"), EntityType.FACE), '
            "vector(1.5, -2, 12) * millimeter);"
        ),
    }


def test_created_body_edge_query_uses_the_feature_id_from_a_response() -> None:
    query = entity_query(BodyRef(created_by="mount.ex"), "EDGE", (0, 0, 3), IDS)
    assert query["queryString"] == (
        'query=qContainsPoint(qOwnedByBody(qCreatedBy(makeId("FabC_1"), EntityType.BODY), '
        "EntityType.EDGE), vector(0, 0, 3) * millimeter);"
    )


def test_a_feature_id_with_a_quote_never_reaches_a_query() -> None:
    hostile = Ids(microversion="m").with_feature("mount.ex", 'F"); evil(')
    with pytest.raises(ValueError):
        entity_query(BodyRef(created_by="mount.ex"), "FACE", (0, 0, 0), hostile)


def test_a_part_id_with_a_quote_never_reaches_a_query() -> None:
    with pytest.raises(ValueError):
        entity_query(BodyRef(part_id='J"HD'), "FACE", (0, 0, 0), IDS)


def test_entity_kind_is_a_closed_set() -> None:
    with pytest.raises(ValueError):
        entity_query(BodyRef(part_id="JHD"), "VERTEX; x", (0, 0, 0), IDS)  # type: ignore[arg-type]


def test_scope_of_an_existing_part_is_its_deterministic_id() -> None:
    assert scope_query(BodyRef(part_id="JHD"), IDS) == {
        "btType": "BTMIndividualQuery-138",
        "deterministicIds": ["JHD"],
    }


def test_scope_of_a_created_body_is_its_creating_feature() -> None:
    query = scope_query(BodyRef(created_by="mount.ex"), IDS)
    assert query["queryString"] == ('query=qCreatedBy(makeId("FabC_1"), EntityType.BODY);')


def test_a_body_ref_names_exactly_one_source() -> None:
    with pytest.raises(ValueError):
        BodyRef()
    with pytest.raises(ValueError):
        BodyRef(part_id="JHD", created_by="mount.ex")


def test_default_plane_query_is_a_deterministic_id() -> None:
    assert default_plane_query("XY") == {
        "btType": "BTMIndividualQuery-138",
        "deterministicIds": ["JDC"],
    }
    assert default_plane_query("XZ")["deterministicIds"] == ["JCC"]
    assert default_plane_query("YZ")["deterministicIds"] == ["JEC"]


def test_construction_plane_query_selects_the_face_the_plane_feature_created() -> None:
    assert plane_query("plane.XY.5", IDS)["queryString"] == (
        'query=qCreatedBy(makeId("Fpl"), EntityType.FACE);'
    )


def test_occurrence_query_binds_a_face_of_one_instance_by_point() -> None:
    from solus_api.connectors.onshape_design_queries import occurrence_query

    query = occurrence_query(("Iab/c",), "CENTROID", (25.0, 15.0, 5.0))
    assert query == {
        "btType": "BTMInferenceQueryWithOccurrence-1083",
        "inferenceType": "CENTROID",
        "path": ["Iab/c"],
        "queryString": (
            "query=qContainsPoint(qEverything(EntityType.FACE), vector(25, 15, 5) * millimeter);"
        ),
    }


def test_occurrence_query_refuses_unsafe_paths_and_inference_types() -> None:
    from solus_api.connectors.onshape_design_queries import occurrence_query

    with pytest.raises(ValueError):
        occurrence_query(('I"x',), "CENTROID", (0.0, 0.0, 0.0))
    with pytest.raises(ValueError):
        occurrence_query((), "EVIL", (0.0, 0.0, 0.0))  # type: ignore[arg-type]
