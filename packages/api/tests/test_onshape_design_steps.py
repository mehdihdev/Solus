"""Compiled-plan data types: immutable ids and the doc section 6 call estimate."""

from __future__ import annotations

from typing import Any

import pytest
from solus_api.connectors.onshape_design_steps import (
    CompiledPlan,
    DesignTarget,
    Ids,
    MissingIdError,
    Step,
)

TARGET = DesignTarget(document_id="d" * 24, workspace_id="w" * 24, element_id="e" * 24)


def _step(kind: str, key: str) -> Step:
    def build(_ids: Ids) -> dict[str, Any]:
        return {}

    return Step(key=key, op_id=key, op="x", kind=kind, surface="partstudio", path="/p", build=build)  # type: ignore[arg-type]


def _plan(*kinds: str) -> CompiledPlan:
    steps = tuple(_step(kind, f"s{i}") for i, kind in enumerate(kinds))
    return CompiledPlan(steps=steps, target=TARGET)


def test_ids_are_replaced_not_mutated() -> None:
    first = Ids(microversion="m1")
    second = first.with_feature("a", "F1").with_parts({"body": "JHD"}).with_instance("ins", "I1")
    assert first.features == {} and first.parts == {} and first.instances == {}
    assert second.feature("a") == "F1"
    assert second.part("body") == "JHD"
    assert second.instance("ins") == "I1"


def test_ids_microversion_update_merges_versions() -> None:
    ids = Ids(microversion="m1").with_microversion("m2", {"libraryVersion": 7})
    again = ids.with_microversion("m3", {"serializationVersion": "1.1"})
    assert again.microversion == "m3"
    assert dict(again.versions) == {"libraryVersion": 7, "serializationVersion": "1.1"}


def test_unknown_id_raises_missing_id_error() -> None:
    with pytest.raises(MissingIdError):
        Ids(microversion="m").feature("nope")


def test_ids_mappings_are_read_only() -> None:
    ids = Ids(microversion="m").with_feature("a", "F1")
    with pytest.raises(TypeError):
        ids.features["b"] = "F2"  # type: ignore[index]


def test_estimate_of_a_part_studio_only_plan() -> None:
    # 1 microversion + 1 plane + (sketch, extrude) + 2 final reads
    assert _plan("plane", "sketch", "extrude").call_estimate == 1 + 1 + 2 + 2


def test_estimate_of_an_empty_plan_is_the_three_fixed_reads() -> None:
    assert _plan().call_estimate == 3


def test_estimate_counts_moves_twice_and_instance_reads() -> None:
    plan = _plan("sketch", "extrude", "instance", "instance", "move", "mate")
    features = 5  # sketch, extrude, 2 instances, mate
    moves = 1
    instance_reads = 2 + 1
    assert plan.call_estimate == 1 + features + 2 + 2 * moves + instance_reads
