"""Metrics of the local preview: the FreeCAD dry-run shape (Onshape plan 4.5)."""

from __future__ import annotations

import pytest
from occ_fixtures import box
from solus_api.design import occ_metrics
from solus_api.design.occ_state import BuildState, Instance
from solus_contracts.design import models as m


def _state(parts: list[tuple[str, object]], *ops: m.Op) -> BuildState:
    plan = m.DesignPlan(
        schema_version=1, title="t", document="d", ops=ops or (m.Body(id="b", name="Mount"),)
    )
    return BuildState.create(plan, parts, [])


def _with_body(state: BuildState, shape: object, name: str = "Mount") -> BuildState:
    state.names["b"] = name
    state.tips["b"] = shape
    return state


def test_bbox_volume_and_bodies() -> None:
    state = _with_body(
        _state([("Ref", box((0, 0, 0), (10, 10, 10)))]), box((20, 0, 0), (5, 5, 5)), "Mount"
    )

    result = occ_metrics.metrics(state)

    assert result["bbox_mm"]["min"] == pytest.approx([0, 0, 0])
    assert result["bbox_mm"]["max"] == pytest.approx([25, 10, 10])
    assert result["bbox_mm"]["size"] == pytest.approx([25, 10, 10])
    assert result["volume_mm3"] == pytest.approx(1125.0)
    assert result["bodies"] == [
        {
            "id": "b",
            "name": "Mount",
            "volume_mm3": pytest.approx(125.0),
            "bbox_mm": {"min": pytest.approx([20, 0, 0]), "max": pytest.approx([25, 5, 5])},
        }
    ]
    assert result["interference"] == {"count": 0, "pairs": []}


def test_a_body_without_geometry_is_zero_and_an_edited_part_is_not_double_counted() -> None:
    empty = occ_metrics.metrics(_state([]))
    state = _state(
        [("Ref", box((0, 0, 0), (10, 10, 10)))], m.Body(id="b", name="Ref", existing=True)
    )
    state.edited["b"] = "Ref"
    state.tips["b"] = box((0, 0, 0), (10, 10, 5))
    state.names["b"] = "Ref"

    edited = occ_metrics.metrics(state)

    assert empty["bbox_mm"] == {"min": [0.0] * 3, "max": [0.0] * 3, "size": [0.0] * 3}
    assert empty["bodies"][0]["volume_mm3"] == 0.0
    assert edited["volume_mm3"] == pytest.approx(500.0)


def test_interference_lists_overlapping_pairs_only() -> None:
    state = _with_body(
        _state([("Ref", box((0, 0, 0), (10, 10, 10)))]), box((5, 5, 5), (10, 10, 10))
    )

    pairs = occ_metrics.metrics(state)["interference"]

    assert pairs["count"] == 1
    assert pairs["pairs"][0]["a"] == "Ref"
    assert pairs["pairs"][0]["b"] == "Mount"
    assert pairs["pairs"][0]["volume_mm3"] == pytest.approx(125.0)


def test_touching_faces_are_not_interference() -> None:
    state = _with_body(
        _state([("Ref", box((0, 0, 0), (10, 10, 10)))]), box((10, 0, 0), (5, 10, 10))
    )

    assert occ_metrics.metrics(state)["interference"]["count"] == 0


def test_interference_pairs_are_capped_but_counted() -> None:
    parts = [(f"P{i}", box((0, 0, 0), (5, 5, 5))) for i in range(8)]

    interference = occ_metrics.metrics(_state(parts))["interference"]

    assert interference["count"] == 28
    assert len(interference["pairs"]) == occ_metrics.MAX_PAIRS_LISTED == 20


def test_with_inserted_instances_the_assembly_is_the_scene() -> None:
    state = _with_body(_state([("Ref", box((0, 0, 0), (10, 10, 10)))]), box((0, 0, 0), (5, 5, 5)))
    state.instances["i1"] = Instance(body="b", name="Mount", shape=box((100, 0, 0), (5, 5, 5)))
    state.assembly["Frame"] = [box((100, 0, -2), (50, 50, 2))]

    result = occ_metrics.metrics(state)

    assert result["bbox_mm"]["min"] == pytest.approx([100, 0, -2])
    assert result["volume_mm3"] == pytest.approx(125.0 + 5000.0)
    assert result["interference"]["count"] == 0


@pytest.mark.parametrize(("cap", "value"), [("MAX_COMMON_CHECKS", 3), ("MAX_BOX_TESTS", 5)])
def test_interference_work_is_bounded_and_says_so(
    monkeypatch: pytest.MonkeyPatch, cap: str, value: int
) -> None:
    """An untrusted export of thousands of solids must not cost millions of booleans."""
    monkeypatch.setattr(occ_metrics, cap, value)
    parts = [(f"P{i}", box((0, 0, 0), (5, 5, 5))) for i in range(8)]

    interference = occ_metrics.metrics(_state(parts))["interference"]

    assert interference["truncated"] is True
    assert interference["count"] <= value


def test_a_complete_check_is_not_marked_truncated() -> None:
    parts = [(f"P{i}", box((0, 0, 0), (5, 5, 5))) for i in range(3)]

    assert "truncated" not in occ_metrics.metrics(_state(parts))["interference"]
