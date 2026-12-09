"""SOLUSDEV-331 ADR-047.7/8: each CAD design tool declares the ops it supports, and a plan with
any other op is `invalid_plan` `unsupported_op` before anything runs."""

import pytest
from solus_contracts.design import capabilities, models
from solus_contracts.design.validate import PlanValidationError, parse_plan

from .plan_samples import camera_mount_plan
from .test_assembly import _plan as assembly_plan


def test_every_op_is_supported_by_some_tool_and_the_vocabulary_is_closed() -> None:
    union = set().union(*capabilities.SUPPORTED_OPS.values())

    assert union == set(models.OP_NAMES)
    assert set(capabilities.SUPPORTED_OPS) == {"freecad", "onshape"}


def test_freecad_takes_every_part_op_but_no_assembly_op() -> None:
    plan = parse_plan(camera_mount_plan())

    capabilities.check_supported(plan, "freecad")
    with pytest.raises(PlanValidationError) as err:
        capabilities.check_supported(parse_plan(assembly_plan()), "freecad")
    assert (err.value.issues[0].path, err.value.issues[0].code) == ("$.ops[3].op", "unsupported_op")


@pytest.mark.parametrize("op_name", ["import_step", "place", "save"])
def test_onshape_refuses_the_ops_it_has_no_equivalent_for(op_name: str) -> None:
    plan = parse_plan(camera_mount_plan())  # ends with a `save`
    index = (
        next(i for i, op in enumerate(plan.ops) if op.OP == op_name) if op_name == "save" else None
    )

    if index is not None:
        with pytest.raises(PlanValidationError) as err:
            capabilities.check_supported(plan, "onshape")
        assert err.value.issues[0].path == f"$.ops[{index}].op"
    assert op_name not in capabilities.SUPPORTED_OPS["onshape"]


def test_onshape_takes_the_assembly_plan() -> None:
    capabilities.check_supported(parse_plan(assembly_plan()), "onshape")


def test_an_unknown_tool_supports_nothing() -> None:
    with pytest.raises(PlanValidationError) as err:
        capabilities.check_supported(parse_plan(assembly_plan()), "solidworks")
    assert err.value.issues[0].code == "unsupported_op"
