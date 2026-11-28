"""A part's twin binding, derived from its link (SOLUSDEV-330 P8, spec 1.9). Pure.

Graph facts in, one `TwinBinding` out: no database, no connector, no unit. The service gathers
the part's position channels (every channel whose last dotted segment is `position`, so that
two can be told from none), its own limits, its live links and the generated joint naming it.
The desktop converts the limits and places a position by each point's unit; a derived binding
never reaches the scene's stored bindings or any finding.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal
from uuid import UUID

from solus_api.livebench.twin.twin_types import (
    BindingReason,
    JointKind,
    TwinBinding,
    TwinJoint,
    ZeroState,
)

# The two calibration keys that place a linked part's joint (docs/schemas/hardware-config.md,
# "Joint zero"). Display only: they never change a limit, an envelope or a finding.
TWIN_ZERO_KEY: Final = "twin_zero"
TWIN_DIRECTION_KEY: Final = "twin_direction"
TWIN_ZERO_MAX_DEG: Final = 360.0  # a revolute joint's zero, either way
TWIN_ZERO_MAX_MM: Final = 10_000.0  # a prismatic joint's zero, either way


def zero_of(calibration_values: Mapping[str, object] | None) -> float | None:
    """The part's `twin_zero` as a finite float, or None: no calibration, no key, a bool, a
    string or any non-number, NaN, infinity and an integer too large for a float all read as
    absent (never an error: a twin reads whatever the calibration holds)."""
    raw = calibration_values.get(TWIN_ZERO_KEY) if calibration_values is not None else None
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None
    try:
        value = float(raw)
    except OverflowError:
        return None
    return value if math.isfinite(value) else None


def direction_of(calibration_values: Mapping[str, object] | None) -> Literal[1, -1]:
    """The part's `twin_direction`: exactly 1 or -1 (1.0 and -1.0 included); an unset key, a bool
    and any other value read 1."""
    raw = calibration_values.get(TWIN_DIRECTION_KEY) if calibration_values is not None else None
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return 1
    return -1 if raw == -1 else 1


@dataclass(frozen=True, slots=True)
class BindingPart:
    """What a binding reads of one bench part, gathered by the service."""

    part_id: UUID
    position_channels: tuple[str, ...]  # every `*.position` channel name; two read as two
    lower: float | None  # the part's own limits: config, then definition
    upper: float | None
    zero: float | None  # the part's `twin_zero`; None when unset or unreadable
    links: int  # live CAD links of the part
    direction: Literal[1, -1] = 1  # the part's `twin_direction`

    @classmethod
    def from_calibration(
        cls,
        part_id: UUID,
        position_channels: tuple[str, ...],
        lower: float | None,
        upper: float | None,
        calibration_values: Mapping[str, object] | None,
        links: int,
    ) -> "BindingPart":
        """A part whose zero and direction are read from its calibration values (or None)."""
        return cls(
            part_id,
            position_channels,
            lower,
            upper,
            zero_of(calibration_values),
            links,
            direction_of(calibration_values),
        )


@dataclass(frozen=True, slots=True)
class BindingJointFacts:
    """A generated `joint` entity naming the part as its actuator or the node as its child."""

    joint_id: UUID
    kind: JointKind
    axis: tuple[float, float, float]
    origin_m: tuple[float, float, float]
    lower: float
    upper: float


def derive_binding(
    part: BindingPart,
    node_id: UUID,
    joints: Sequence[TwinJoint],
    generated: BindingJointFacts | None,
    shared: frozenset[UUID],
) -> TwinBinding:
    """The binding of `part` onto CAD node `node_id`, by 1.9's rules in order: one link, one
    joint (the generated one wins, else the one moving mate whose child is the node), a joint no
    other part derives onto, one position channel, then the zero and the part's own limits."""
    if part.links > 1:
        return _tb_not_moved(part, node_id, None, "two_cad_links")
    joint = _tb_joint(node_id, joints, generated)
    if not isinstance(joint, UUID):
        return _tb_not_moved(part, node_id, None, joint)
    if joint in shared:
        return _tb_not_moved(part, node_id, joint, "shared_joint")
    channels = part.position_channels
    if len(channels) != 1:
        reason: BindingReason = "two_position_channels" if channels else "no_position_channel"
        return _tb_not_moved(part, node_id, joint, reason)
    kind = generated.kind if generated is not None else _tb_kind(joint, joints)
    zero, zero_state = _tb_zero(part.zero, kind)
    return TwinBinding(
        part_id=part.part_id,
        cad_node_id=node_id,
        joint_id=joint,
        channel=channels[0],
        zero=zero,
        direction=part.direction,
        zero_state=zero_state,
        reason="zero_out_of_range" if zero_state == "out_of_range" else None,
        lower=part.lower,
        upper=part.upper,
        status="bound",
    )


def _tb_joint(
    node_id: UUID, joints: Sequence[TwinJoint], generated: BindingJointFacts | None
) -> UUID | BindingReason:
    """The joint that moves the node, or why there is none (rule 2). A mate tree gives a node
    at most one parent, so a middle link of an arm is the child of exactly one mate."""
    if generated is not None:
        return generated.joint_id
    as_child = [joint.id for joint in joints if joint.child_body == node_id]
    if not as_child:
        return "no_joint_frame"
    return as_child[0] if len(as_child) == 1 else "two_joints"


def _tb_kind(joint_id: UUID, joints: Sequence[TwinJoint]) -> JointKind:
    """The kind of the mate-tree joint `joint_id` (the generated joint's kind is its own)."""
    return next((joint.kind for joint in joints if joint.id == joint_id), "revolute")


def _tb_zero(zero: float | None, kind: JointKind) -> tuple[float, ZeroState]:
    """Rule 5: no zero is `0.0`, not confirmed; a finite zero within the joint's bound (degrees
    revolute, millimetres prismatic, either way) is that value, set; any other is `0.0`, out of
    range."""
    if zero is None:
        return 0.0, "not_confirmed"
    bound = TWIN_ZERO_MAX_MM if kind == "prismatic" else TWIN_ZERO_MAX_DEG
    if math.isfinite(zero) and abs(zero) <= bound:
        return float(zero), "set"
    return 0.0, "out_of_range"


def _tb_not_moved(
    part: BindingPart, node_id: UUID, joint_id: UUID | None, reason: BindingReason
) -> TwinBinding:
    """A binding that moves nothing, with its reason, the joint where one was found, and the
    part's own limits."""
    return TwinBinding(
        part_id=part.part_id,
        cad_node_id=node_id,
        joint_id=joint_id,
        lower=part.lower,
        upper=part.upper,
        status="not_moved",
        reason=reason,
    )
