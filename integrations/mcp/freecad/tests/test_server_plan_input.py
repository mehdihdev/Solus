"""SOLUSDEV-331 live finding: build_design advertised `plan` as a bare object, so SOL invented a
plan format and every dry run failed. The tool now advertises the DesignPlan schema itself, with
every `$ref` inlined (the API rejects a `$ref`-bearing tool schema) and under its 64 KB cap."""

import json

from jsonschema import Draft202012Validator

from ..solus.server.plan_input import inline_plan_schema
from ..solus.server.writes import write_tools
from .plan_samples import all_golden_plans, camera_mount_plan


def _has_ref(node: object) -> bool:
    if isinstance(node, dict):
        return "$ref" in node or any(_has_ref(v) for v in node.values())
    if isinstance(node, list):
        return any(_has_ref(v) for v in node)
    return False


def _build_plan_schema() -> dict[str, object]:
    (build,) = [t for t in write_tools() if t.name == "build_design"]
    plan: dict[str, object] = build.input_schema()["properties"]["plan"]
    return plan


def test_build_design_advertises_the_full_plan_schema_without_refs() -> None:
    plan = _build_plan_schema()

    assert not _has_ref(plan)
    assert "$defs" not in plan and "$schema" not in plan and "$id" not in plan
    assert len(json.dumps(plan)) < 64_000
    assert plan["type"] == "object" and "ops" in plan["properties"]  # type: ignore[operator]


def test_the_advertised_schema_accepts_every_golden_plan() -> None:
    validator = Draft202012Validator(_build_plan_schema())

    for plan in [camera_mount_plan(), *(p for _, p in all_golden_plans())]:
        assert not list(validator.iter_errors(plan))


def test_the_advertised_schema_refuses_an_invented_plan() -> None:
    invented = {"bodies": [{"features": [{"id": "wrist_flange"}]}], "checks": []}

    assert list(Draft202012Validator(_build_plan_schema()).iter_errors(invented))


def test_inlining_is_cached_and_returns_independent_copies() -> None:
    first, second = inline_plan_schema(), inline_plan_schema()

    assert first == second and first is not second
