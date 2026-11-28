"""SOLUSDEV-330 P8-04: bindings from links (spec 1.9). Pure, no database.

Each rule of 1.9 in order: two CAD links bind nothing; the generated joint wins; else the one
moving joint whose child is the node; a shared joint binds neither part; exactly one position
channel; a missing zero reads 0.0, not confirmed; the part's own limits are copied. The unit is
never read here (the desktop refuses a point in ticks or percent).
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from solus_api.livebench.twin.twin_bindings import (
    BindingJointFacts,
    BindingPart,
    derive_binding,
)
from solus_api.livebench.twin.twin_types import JointKind, TwinBinding, TwinJoint

_TTBD_NODE = uuid.uuid4()
_TTBD_PARENT = uuid.uuid4()
_TTBD_CHILD = uuid.uuid4()


def _ttbd_part(**overrides: Any) -> BindingPart:
    fields: dict[str, Any] = {
        "part_id": uuid.uuid4(),
        "position_channels": ("shoulder.position",),
        "lower": -90.0,
        "upper": 90.0,
        "zero": None,
        "links": 1,
    }
    return BindingPart(**{**fields, **overrides})


def _ttbd_joint(
    parent: uuid.UUID,
    child: uuid.UUID,
    *,
    kind: JointKind = "revolute",
    from_mate_order: bool = True,
) -> TwinJoint:
    return TwinJoint(
        id=uuid.uuid4(),
        kind=kind,
        parent_body=parent,
        child_body=child,
        axis=[0.0, 0.0, 1.0],
        origin_m=[0.0, 0.0, 0.1],
        from_mate_order=from_mate_order,
    )


def _ttbd_generated() -> BindingJointFacts:
    return BindingJointFacts(
        joint_id=uuid.uuid4(),
        kind="revolute",
        axis=(1.0, 0.0, 0.0),
        origin_m=(0.0, 0.0, 0.2),
        lower=-1.5,
        upper=1.5,
    )


def _ttbd_derive(
    part: BindingPart,
    joints: list[TwinJoint],
    *,
    generated: BindingJointFacts | None = None,
    shared: frozenset[uuid.UUID] = frozenset(),
) -> TwinBinding:
    return derive_binding(part, _TTBD_NODE, joints, generated, shared)


# ------------------------------------------------------------------ rule 1: two CAD links


def test_two_cad_links_bind_nothing() -> None:
    part = _ttbd_part(links=2)
    binding = _ttbd_derive(part, [_ttbd_joint(_TTBD_PARENT, _TTBD_NODE)])
    assert binding.status == "not_moved"
    assert binding.reason == "two_cad_links"
    assert binding.joint_id is None
    assert binding.channel is None
    assert binding.part_id == part.part_id
    assert binding.cad_node_id == _TTBD_NODE


def test_two_cad_links_win_over_a_generated_joint() -> None:
    binding = _ttbd_derive(_ttbd_part(links=3), [], generated=_ttbd_generated())
    assert (binding.status, binding.reason) == ("not_moved", "two_cad_links")


# ------------------------------------------------------------------ rule 2: the joint


def test_a_generated_joint_wins_over_a_derived_one() -> None:
    generated = _ttbd_generated()
    derived = _ttbd_joint(_TTBD_PARENT, _TTBD_NODE)
    binding = _ttbd_derive(_ttbd_part(), [derived], generated=generated)
    assert binding.status == "bound"
    assert binding.joint_id == generated.joint_id
    assert binding.reason is None


def test_a_generated_joint_wins_over_two_derived_ones_and_a_mate_with_another_child() -> None:
    generated = _ttbd_generated()
    joints = [
        _ttbd_joint(_TTBD_PARENT, _TTBD_NODE),
        _ttbd_joint(_TTBD_CHILD, _TTBD_NODE),
        _ttbd_joint(_TTBD_NODE, _TTBD_CHILD),
    ]
    binding = _ttbd_derive(_ttbd_part(), joints, generated=generated)
    assert (binding.status, binding.joint_id) == ("bound", generated.joint_id)


def test_a_generated_joint_binds_with_no_mate_at_all() -> None:
    generated = _ttbd_generated()
    binding = _ttbd_derive(_ttbd_part(), [], generated=generated)
    assert (binding.status, binding.joint_id) == ("bound", generated.joint_id)


@pytest.mark.parametrize("from_mate_order", [True, False])
def test_the_one_moving_joint_whose_child_is_the_node_binds(from_mate_order: bool) -> None:
    joint = _ttbd_joint(_TTBD_PARENT, _TTBD_NODE, from_mate_order=from_mate_order)
    other = _ttbd_joint(_TTBD_PARENT, _TTBD_CHILD)
    joints = [other, joint]
    binding = _ttbd_derive(_ttbd_part(), joints)
    assert binding.status == "bound"
    assert binding.joint_id == joint.id
    carried = {j.id: j for j in joints}[binding.joint_id]
    assert carried.from_mate_order is from_mate_order


def test_a_prismatic_joint_binds_as_a_revolute_one() -> None:
    joint = _ttbd_joint(_TTBD_PARENT, _TTBD_NODE, kind="prismatic")
    binding = _ttbd_derive(_ttbd_part(), [joint])
    assert (binding.status, binding.joint_id) == ("bound", joint.id)


def test_a_middle_link_binds_to_the_mate_where_it_is_the_child() -> None:
    as_child = _ttbd_joint(_TTBD_PARENT, _TTBD_NODE)
    as_parent = _ttbd_joint(_TTBD_NODE, _TTBD_CHILD)
    binding = _ttbd_derive(_ttbd_part(), [as_parent, as_child])
    assert (binding.status, binding.joint_id) == ("bound", as_child.id)


def test_no_mate_as_child_gives_no_joint_frame() -> None:
    joints = [_ttbd_joint(_TTBD_NODE, _TTBD_CHILD), _ttbd_joint(_TTBD_PARENT, _TTBD_CHILD)]
    binding = _ttbd_derive(_ttbd_part(), joints)
    assert (binding.status, binding.reason, binding.joint_id) == (
        "not_moved",
        "no_joint_frame",
        None,
    )


def test_no_joint_at_all_gives_no_joint_frame() -> None:
    binding = _ttbd_derive(_ttbd_part(), [])
    assert (binding.status, binding.reason) == ("not_moved", "no_joint_frame")


def test_two_mates_as_child_give_two_joints() -> None:
    joints = [_ttbd_joint(_TTBD_PARENT, _TTBD_NODE), _ttbd_joint(_TTBD_CHILD, _TTBD_NODE)]
    binding = _ttbd_derive(_ttbd_part(), joints)
    assert (binding.status, binding.reason, binding.joint_id) == ("not_moved", "two_joints", None)


# ------------------------------------------------------------------ rule 3: a shared joint


def test_two_parts_onto_one_joint_give_shared_joint_for_both() -> None:
    joint = _ttbd_joint(_TTBD_PARENT, _TTBD_NODE)
    shared = frozenset({joint.id})
    first = _ttbd_derive(_ttbd_part(), [joint], shared=shared)
    second = _ttbd_derive(_ttbd_part(), [joint], shared=shared)
    for binding in (first, second):
        assert (binding.status, binding.reason) == ("not_moved", "shared_joint")
        assert binding.joint_id == joint.id
        assert binding.channel is None
    assert first.part_id != second.part_id


def test_a_shared_generated_joint_gives_shared_joint() -> None:
    generated = _ttbd_generated()
    binding = _ttbd_derive(
        _ttbd_part(), [], generated=generated, shared=frozenset({generated.joint_id})
    )
    assert (binding.status, binding.reason) == ("not_moved", "shared_joint")


def test_another_shared_joint_does_not_stop_this_one() -> None:
    joint = _ttbd_joint(_TTBD_PARENT, _TTBD_NODE)
    binding = _ttbd_derive(_ttbd_part(), [joint], shared=frozenset({uuid.uuid4()}))
    assert binding.status == "bound"


# ------------------------------------------------------------------ rule 4: the channel


def test_no_position_channel_moves_nothing() -> None:
    joint = _ttbd_joint(_TTBD_PARENT, _TTBD_NODE)
    binding = _ttbd_derive(_ttbd_part(position_channels=()), [joint])
    assert (binding.status, binding.reason) == ("not_moved", "no_position_channel")
    assert binding.joint_id == joint.id
    assert binding.channel is None


def test_two_position_channels_move_nothing() -> None:
    joint = _ttbd_joint(_TTBD_PARENT, _TTBD_NODE)
    part = _ttbd_part(position_channels=("a.position", "b.position"))
    binding = _ttbd_derive(part, [joint])
    assert (binding.status, binding.reason) == ("not_moved", "two_position_channels")
    assert binding.channel is None


def test_the_one_position_channel_is_named() -> None:
    joint = _ttbd_joint(_TTBD_PARENT, _TTBD_NODE)
    binding = _ttbd_derive(_ttbd_part(position_channels=("elbow.position",)), [joint])
    assert (binding.status, binding.channel) == ("bound", "elbow.position")


# ------------------------------------------------------------------ rule 5: the zero


def test_no_zero_reads_zero_not_confirmed() -> None:
    binding = _ttbd_derive(_ttbd_part(zero=None), [_ttbd_joint(_TTBD_PARENT, _TTBD_NODE)])
    assert binding.status == "bound"
    assert binding.zero == 0.0
    assert binding.zero_state == "not_confirmed"
    assert binding.direction == 1
    assert binding.reason is None


# ------------------------------------------------------------------ rule 6: the limits


def test_the_parts_own_limits_are_copied() -> None:
    part = _ttbd_part(lower=-45.5, upper=120.0)
    generated = _ttbd_generated()  # its own limits (rad) are not the part's
    binding = _ttbd_derive(part, [], generated=generated)
    assert (binding.lower, binding.upper) == (-45.5, 120.0)


def test_no_limits_give_both_none() -> None:
    part = _ttbd_part(lower=None, upper=None)
    binding = _ttbd_derive(part, [_ttbd_joint(_TTBD_PARENT, _TTBD_NODE)])
    assert binding.status == "bound"
    assert (binding.lower, binding.upper) == (None, None)


def test_limits_are_copied_on_a_binding_that_moves_nothing() -> None:
    part = _ttbd_part(lower=-10.0, upper=10.0, position_channels=())
    binding = _ttbd_derive(part, [_ttbd_joint(_TTBD_PARENT, _TTBD_NODE)])
    assert (binding.status, binding.lower, binding.upper) == ("not_moved", -10.0, 10.0)


# ------------------------------------------------------------------ the unit is never read


@pytest.mark.parametrize("channel", ["wheel.ticks_raw.position", "gripper.percent.position"])
def test_a_channel_whose_points_carry_tick_or_percent_still_binds(channel: str) -> None:
    """The points of these channels would carry `tick` and `%`: the binding never reads a unit,
    so it binds; the desktop's unit table refuses those points."""
    binding = _ttbd_derive(
        _ttbd_part(position_channels=(channel,)), [_ttbd_joint(_TTBD_PARENT, _TTBD_NODE)]
    )
    assert (binding.status, binding.channel) == ("bound", channel)


def test_the_inputs_are_frozen() -> None:
    part = _ttbd_part()
    with pytest.raises(AttributeError):
        part.links = 2  # type: ignore[misc]
    generated = _ttbd_generated()
    with pytest.raises(AttributeError):
        generated.kind = "prismatic"  # type: ignore[misc]
