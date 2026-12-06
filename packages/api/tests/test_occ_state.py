"""The mutable bookkeeping of one local build (SOLUSDEV-331 T3)."""

from __future__ import annotations

import pytest
from occ_fixtures import box
from solus_api.design import occ_state as st
from solus_api.design.types import DesignOpFailedError
from solus_contracts.design import models as m


def _plan(*ops: m.Op) -> m.DesignPlan:
    return m.DesignPlan(schema_version=1, title="t", document="d", ops=tuple(ops))


def test_op_paths_follow_the_plan_order() -> None:
    plan = _plan(m.Body(id="a", name="A"), m.Body(id="b", name="B"))

    state = st.BuildState.create(plan, [], [])

    assert state.index == {"a": 0, "b": 1}
    assert state.path("b", ".face") == "$.ops[1].face"


def test_solid_of_a_body_with_no_pad_yet_is_a_failed_op() -> None:
    state = st.BuildState.create(_plan(m.Body(id="a", name="A")), [], [])

    with pytest.raises(DesignOpFailedError) as raised:
        state.solid(None, "a", op_id="x", op="hole")

    assert raised.value.reason == "invalid_shape"


def test_solid_by_op_id_returns_that_ops_result() -> None:
    state = st.BuildState.create(_plan(m.Body(id="a", name="A")), [], [])
    shape = box((0, 0, 0), (1, 1, 1))
    state.results["pad1"] = shape

    assert state.solid("pad1", "a", op_id="x", op="hole") is shape


def test_guard_maps_a_selector_error_to_an_op_failure_with_the_path() -> None:
    from solus_api.design.occ_select import SelectorError

    state = st.BuildState.create(_plan(m.Body(id="a", name="A")), [], [])

    with pytest.raises(DesignOpFailedError) as raised, state.guard("a", "body", ".face"):
        raise SelectorError("selector_no_match")

    assert raised.value.reason == "selector_no_match"
    assert raised.value.path == "$.ops[0].face"
    assert raised.value.to_details()["committed"] is False


def test_reference_parts_are_grouped_by_name() -> None:
    parts = [("Alpha", box((0, 0, 0), (1, 1, 1))), ("Alpha", box((5, 0, 0), (1, 1, 1)))]

    state = st.BuildState.create(_plan(m.Body(id="a", name="A")), parts, [])

    assert len(state.parts["Alpha"]) == 2
