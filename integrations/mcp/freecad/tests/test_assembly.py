"""SOLUSDEV-331 ADR-047.8: the `insert` and `mate` assembly ops of the DesignPlan contract
(docs/api/onshape-design.md section 3.1)."""

import copy
from typing import Any

import pytest
from solus_contracts.design import models
from solus_contracts.design.rows import render_plan_rows
from solus_contracts.design.validate import PlanValidationError, parse_plan

Plan = dict[str, Any]

_FACE_DOWN = {"normal": [0, 0, -1], "near": [20, 15, 0]}
_FACE_UP = {"normal": [0, 0, 1], "near": [10, 5, 12]}

_ASSEMBLY: Plan = {
    "schema_version": 1,
    "title": "Mount on the wrist",
    "document": "SO101",
    "ops": [
        {"id": "mount", "op": "body", "name": "Camera mount"},
        {
            "id": "base_sketch",
            "op": "sketch",
            "body": "mount",
            "support": {"plane": "XY"},
            "geometry": [{"type": "rect", "origin": [0, 0], "width": 40, "height": 30}],
        },
        {"id": "base", "op": "pad", "sketch": "base_sketch", "length_mm": 5},
        {"id": "mount_in", "op": "insert", "body": "mount", "label": "Mount instance"},
        {
            "id": "fix",
            "op": "mate",
            "kind": "fastened",
            "moving": {"instance": "mount_in", "face": _FACE_DOWN},
            "fixed": {"part": "Wrist_Roll", "face": _FACE_UP},
            "offset_mm": 1,
        },
    ],
}


def _plan() -> Plan:
    return copy.deepcopy(_ASSEMBLY)


def _issue(plan: Plan) -> tuple[str, str]:
    with pytest.raises(PlanValidationError) as err:
        parse_plan(plan)
    issue = err.value.issues[0]
    return issue.path, issue.code


def test_insert_and_mate_parse_into_frozen_ops() -> None:
    plan = parse_plan(_plan())

    insert, mate = plan.ops[3], plan.ops[4]
    assert isinstance(insert, models.Insert) and insert.body == "mount"
    assert isinstance(mate, models.Mate)
    assert mate.kind == "fastened" and mate.offset_mm == 1.0
    assert mate.moving == models.MateSide(
        instance="mount_in",
        part=None,
        face=models.FaceSelector(normal=(0.0, 0.0, -1.0), near=(20.0, 15.0, 0.0)),
    )
    assert mate.fixed.part == "Wrist_Roll" and mate.fixed.instance is None


def test_the_plan_round_trips_through_to_dict() -> None:
    plan = parse_plan(_plan())

    assert parse_plan(plan.to_dict()) == plan


@pytest.mark.parametrize("kind", models.MATE_KINDS)
def test_every_mate_kind_is_accepted(kind: str) -> None:
    plan = _plan()
    plan["ops"][4]["kind"] = kind

    assert parse_plan(plan).ops[4].kind == kind  # type: ignore[union-attr]


def test_an_unknown_mate_kind_is_refused() -> None:
    plan = _plan()
    plan["ops"][4]["kind"] = "glue"

    assert _issue(plan) == ("$.ops[4].kind", "bad_value")


def test_a_side_names_exactly_one_of_instance_or_part() -> None:
    both = _plan()
    both["ops"][4]["fixed"]["instance"] = "mount_in"
    neither = _plan()
    del neither["ops"][4]["fixed"]["part"]

    assert _issue(both) == ("$.ops[4].fixed", "conflicting_fields")
    assert _issue(neither) == ("$.ops[4].fixed", "missing_field")


def test_the_moving_side_must_be_an_instance_this_plan_inserted() -> None:
    plan = _plan()
    plan["ops"][4]["moving"] = {"part": "Wrist_Roll", "face": _FACE_DOWN}

    assert _issue(plan) == ("$.ops[4].moving.part", "unknown_field")


def test_mate_instances_must_name_an_earlier_insert() -> None:
    dangling = _plan()
    dangling["ops"][4]["moving"]["instance"] = "nope"
    wrong_kind = _plan()
    wrong_kind["ops"][4]["moving"]["instance"] = "base"

    assert _issue(dangling) == ("$.ops[4].moving.instance", "dangling_reference")
    assert _issue(wrong_kind) == ("$.ops[4].moving.instance", "wrong_reference_kind")


def test_an_insert_must_name_an_earlier_body() -> None:
    plan = _plan()
    plan["ops"][3]["body"] = "base_sketch"

    assert _issue(plan) == ("$.ops[3].body", "wrong_reference_kind")


def test_assembly_selectors_carry_no_of_because_they_are_in_the_assembly_frame() -> None:
    plan = _plan()
    plan["ops"][4]["fixed"]["face"]["of"] = "base"

    assert _issue(plan) == ("$.ops[4].fixed.face.of", "unknown_field")


def test_part_ops_after_an_assembly_op_are_refused() -> None:
    plan = _plan()
    plan["ops"].append(
        {
            "id": "late",
            "op": "fillet",
            "body": "mount",
            "edges": [{"near": [0, 0, 2]}],
            "radius_mm": 1,
        }
    )

    assert _issue(plan) == ("$.ops[5]", "assembly_op_order")


def test_a_mate_never_mates_an_instance_to_itself() -> None:
    plan = _plan()
    plan["ops"][4]["fixed"] = {"instance": "mount_in", "face": _FACE_UP}

    assert _issue(plan) == ("$.ops[4].fixed.instance", "bad_value")


@pytest.mark.parametrize("offset", [-2000.5, 2000.5])
def test_the_mate_gap_is_bounded(offset: float) -> None:
    plan = _plan()
    plan["ops"][4]["offset_mm"] = offset

    assert _issue(plan) == ("$.ops[4].offset_mm", "out_of_range")


def test_the_existing_part_name_is_inert_bounded_text() -> None:
    plan = _plan()
    plan["ops"][4]["fixed"]["part"] = "x" * (models.MAX_NAME + 1)

    assert _issue(plan) == ("$.ops[4].fixed.part", "string_too_long")


def test_rows_describe_the_insert_and_the_mate() -> None:
    texts = [row.text for row in render_plan_rows(parse_plan(_plan()), document_exists=True)]

    assert 'Insert "Camera mount" into the assembly' in " ".join(texts)
    mate_text = " ".join(texts[-2:])
    assert 'Fasten "Camera mount" face (normal 0 0 -1 near 20 15 0)' in mate_text
    assert 'to "Wrist_Roll" face (normal 0 0 1 near 10 5 12), gap 1 mm' in mate_text


@pytest.mark.parametrize(
    ("kind", "verb"),
    [
        ("revolute", "Hinge"),
        ("slider", "Slide"),
        ("cylindrical", "Cylindrical mate"),
        ("planar", "Planar mate"),
    ],
)
def test_each_mate_kind_has_its_own_verb(kind: str, verb: str) -> None:
    plan = _plan()
    plan["ops"][4]["kind"] = kind
    plan["ops"][4]["offset_mm"] = 0

    texts = " ".join(row.text for row in render_plan_rows(parse_plan(plan)))

    assert f'{verb} "Camera mount"' in texts
    assert "gap" not in texts
