"""Reading a stored STEP export into named, located solids (SOLUSDEV-331 T3, ADR-047.2)."""

from __future__ import annotations

import pytest
from occ_fixtures import assembly_step_of, box, step_of
from solus_api.design import occ_geom as g
from solus_api.design import occ_step


def test_part_studio_parts_are_keyed_by_name() -> None:
    text = step_of({"Alpha": box((0, 0, 0), (10, 10, 10)), "Beta": box((20, 0, 0), (5, 5, 5))})

    parts = occ_step.read_parts(text)

    assert [p.name for p in parts] == ["Alpha", "Beta"]
    assert g.volume(parts[0].shape) == pytest.approx(1000.0)
    assert g.bbox(parts[1].shape)[0] == pytest.approx((20, 0, 0), abs=1e-6)


def test_assembly_instances_carry_their_transform() -> None:
    text = assembly_step_of(
        [
            ("Frame", box((0, 0, 0), (50, 50, 10)), (100, 0, 0)),
            ("Lid", box((0, 0, 0), (20, 20, 5)), (0, 0, 30)),
        ]
    )

    parts = {p.name: p for p in occ_step.read_parts(text)}

    assert g.bbox(parts["Frame"].shape)[0] == pytest.approx((100, 0, 0), abs=1e-6)
    assert g.bbox(parts["Lid"].shape)[0] == pytest.approx((0, 0, 30), abs=1e-6)


def test_a_leaf_with_several_solids_yields_each_under_the_leaf_name() -> None:
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    compound = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(compound)
    builder.Add(compound, box((0, 0, 0), (1, 1, 1)))
    builder.Add(compound, box((5, 0, 0), (1, 1, 1)))

    parts = occ_step.read_parts(step_of({"Pair": compound}))

    assert [p.name for p in parts] == ["Pair", "Pair"]


@pytest.mark.parametrize("text", ["", "not a step file", "ISO-10303-21;\nHEADER;\nENDSEC;\n"])
def test_malformed_step_is_refused_with_a_clear_error(text: str) -> None:
    with pytest.raises(occ_step.StepError):
        occ_step.read_parts(text)


def test_oversized_text_is_refused_before_parsing() -> None:
    with pytest.raises(occ_step.StepError, match="too_large"):
        occ_step.read_parts("x" * (occ_step.MAX_STEP_BYTES + 1))


def test_too_many_solids_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(occ_step, "MAX_SOLIDS", 1)
    text = step_of({"A": box((0, 0, 0), (1, 1, 1)), "B": box((5, 0, 0), (1, 1, 1))})

    with pytest.raises(occ_step.StepError, match="too_many_solids"):
        occ_step.read_parts(text)


def test_over_deep_nesting_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(occ_step, "MAX_DEPTH", 0)
    text = assembly_step_of([("A", box((0, 0, 0), (1, 1, 1)), (0, 0, 0))])

    with pytest.raises(occ_step.StepError, match="too_deep"):
        occ_step.read_parts(text)


def test_too_many_assembly_nodes_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """A DAG export can reuse one sub-assembly at every level: nodes are bounded, not only
    solids (security review 2026-12-06)."""
    monkeypatch.setattr(occ_step, "MAX_VISITS", 1)
    text = assembly_step_of([("A", box((0, 0, 0), (1, 1, 1)), (0, 0, 0))])

    with pytest.raises(occ_step.StepError, match="too_many_nodes"):
        occ_step.read_parts(text)
