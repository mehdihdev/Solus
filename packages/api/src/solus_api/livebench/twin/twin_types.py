"""The twin's frozen wire shapes, words and bounds (SOLUSDEV-330 P8, spec 1.2 to 1.6).

Matrices are 16 floats, row-major, translation in metres. Names reaching these models are
already `agent.cards.single_line`-ed by their builder; the bounds here are the last check.
The joint-zero key and its bounds are not here (`twin_bindings.py` holds them).
"""

from typing import Final, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, field_validator, model_validator

from solus_api.connectors.contracts import FrozenModel

# ------------------------------------------------------------------------- bounds (1.2)
TWIN_MAX_ROOTS: Final = 8
TWIN_MAX_PARTS: Final = 64
TWIN_MAX_BODIES: Final = 128
TWIN_MAX_TRIANGLES: Final = 50_000
TWIN_WALK_MAX_NODES: Final = 512
TWIN_WALK_MAX_DEPTH: Final = 16
TWIN_MAX_MATES: Final = 256
TWIN_MAX_GROUPS: Final = 64
TWIN_NAME_MAX_CHARS: Final = 160
TWIN_KEY_MAX_CHARS: Final = 2048
TWIN_ID_PATTERN: Final = r"^[A-Za-z0-9]{1,64}$"
MESH_REQUEST_MAX: Final = 128
MESH_QUEUE_MAX: Final = 512
MESH_QUEUED_PER_TEAM: Final = 64
MESH_QUEUED_STALE_SECONDS: Final = 600
MESH_JOBS_AT_ONCE: Final = 1
MESH_JOB_ATTEMPTS: Final = 1
MESH_ELEMENT_MAX_KEYS: Final = 128
PIN_MAX_BYTES: Final = 576 * 1024  # the ASCII worst case measures 529,976 bytes (amendment A1)
PIN_PUTS_PER_RUN: Final = 16
CAD_NODES_MAX: Final = 64
CAD_NODES_QUERY_MAX: Final = 120
LIVE_FRESH_SECONDS: Final = 10

_CHANNEL_MAX_CHARS: Final = 128

# -------------------------------------------------------------------------- words (1.3)
TwinRootKind = Literal["cad", "auto", "scene_model"]
MeshStatus = Literal["queued", "ready", "refused"]
TwinReason = Literal[
    "no_stored_geometry",
    "too_large",
    "too_detailed",
    "unreadable",
    "preparing",
    "connection_revoked",
    "no_geometry_here",
    "over_twin_cap",
    "not_in_workspace",
    "no_size",
]
JointKind = Literal["revolute", "prismatic"]
BindingStatus = Literal["bound", "not_moved"]
BindingReason = Literal[
    "no_joint_frame",
    "two_joints",
    "no_position_channel",
    "two_position_channels",
    "shared_joint",
    "two_cad_links",
    "zero_out_of_range",
]
ZeroState = Literal["not_confirmed", "set", "out_of_range"]
CadLinkState = Literal["live", "broken"]
CadLinkReason = Literal["removed_from_cad", "link_retracted"]

Vec3 = list[float]
_NAME = Field(max_length=TWIN_NAME_MAX_CHARS)


# ---------------------------------------------------------------------- the read (1.4)
class TwinRootOut(FrozenModel):
    id: UUID
    name: str = _NAME
    kind: TwinRootKind
    robot_id: UUID | None = None
    scene_model_id: UUID | None = None

    @model_validator(mode="after")
    def _scene_model_named_exactly_for_its_kind(self) -> Self:
        if (self.kind == "scene_model") != (self.scene_model_id is not None):
            raise ValueError("scene_model_id is set exactly when kind is scene_model")
        return self


class TwinMeshRef(FrozenModel):
    mesh_id: UUID
    key: str = Field(min_length=1, max_length=TWIN_KEY_MAX_CHARS)
    status: MeshStatus
    triangles: int | None = Field(default=None, ge=0, le=TWIN_MAX_TRIANGLES)


class TwinBody(FrozenModel):
    cad_node_id: UUID
    name: str = _NAME
    root_id: UUID
    group_id: UUID | None = None
    parent_body: UUID | None = None
    joint_id: UUID | None = None
    matrix: list[float] = Field(min_length=16, max_length=16)
    bbox_min_m: Vec3 | None = Field(default=None, min_length=3, max_length=3)
    bbox_max_m: Vec3 | None = Field(default=None, min_length=3, max_length=3)
    mesh: TwinMeshRef | None = None
    reason: TwinReason | None = None
    linked_part_id: UUID | None = None


class TwinJoint(FrozenModel):
    id: UUID
    kind: JointKind
    parent_body: UUID
    child_body: UUID
    axis: Vec3 = Field(min_length=3, max_length=3)
    origin_m: Vec3 = Field(min_length=3, max_length=3)
    from_mate_order: bool


class TwinGroup(FrozenModel):
    id: UUID
    name: str = _NAME


class TwinBinding(FrozenModel):
    part_id: UUID
    cad_node_id: UUID
    joint_id: UUID | None = None
    channel: str | None = Field(default=None, max_length=_CHANNEL_MAX_CHARS)
    zero: float = 0.0
    direction: Literal[1, -1] = 1  # the part's `twin_direction`: position x direction, then + zero
    zero_state: ZeroState = "not_confirmed"
    lower: float | None = None
    upper: float | None = None
    status: BindingStatus
    reason: BindingReason | None = None

    @field_validator("direction", mode="before")
    @classmethod
    def _direction_is_no_bool(cls, value: object) -> object:
        if isinstance(value, bool):  # `True == 1`: a literal match would let a bool through
            raise ValueError("direction is the number 1 or -1")
        return value

    @model_validator(mode="after")
    def _reason_matches_status(self) -> Self:
        if self.status == "not_moved" and self.reason is None:
            raise ValueError("a not_moved binding carries its reason")
        if self.status == "bound" and self.reason not in (None, "zero_out_of_range"):
            raise ValueError("a bound binding carries only zero_out_of_range")
        return self


class CadLinkOut(FrozenModel):
    state: CadLinkState
    cad_node_id: UUID
    name: str = _NAME
    reason: CadLinkReason | None = None
    broken_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def _reason_exactly_when_broken(self) -> Self:
        if (self.state == "broken") != (self.reason is not None):
            raise ValueError("a link carries a reason exactly when it is broken")
        return self


class TwinOut(FrozenModel):
    roots: list[TwinRootOut] = Field(default_factory=list, max_length=TWIN_MAX_ROOTS)
    bodies: list[TwinBody] = Field(default_factory=list, max_length=TWIN_MAX_BODIES)
    joints: list[TwinJoint] = Field(default_factory=list, max_length=TWIN_MAX_BODIES)
    groups: list[TwinGroup] = Field(default_factory=list, max_length=TWIN_MAX_GROUPS)
    bindings: list[TwinBinding] = Field(default_factory=list, max_length=TWIN_MAX_PARTS)
    links: list[CadLinkOut] = Field(default_factory=list, max_length=TWIN_MAX_PARTS)
    synced_at: AwareDatetime | None = None
    cut: int = Field(default=0, ge=0)
    pinned: bool = False


# -------------------------------------------------------------- the add menu's rows (1.5)
class CadNodeRow(FrozenModel):
    id: UUID
    name: str = _NAME
    kind: Literal["assembly", "part"]
    source_name: str = _NAME


class CadNodesOut(FrozenModel):
    nodes: list[CadNodeRow] = Field(default_factory=list, max_length=CAD_NODES_MAX)
    more: bool = False


# --------------------------------------------------------- mesh requests, the pin (1.6)
class MeshRequestIn(FrozenModel):
    cad_node_ids: list[UUID] = Field(min_length=1, max_length=MESH_REQUEST_MAX)


class MeshRequestOut(FrozenModel):
    queued: int = Field(ge=0)
    ready: int = Field(ge=0)
    refused: int = Field(ge=0)


class TwinPinIn(FrozenModel):
    roots: list[UUID] = Field(default_factory=list, max_length=TWIN_MAX_ROOTS)
    parts: list[UUID] = Field(default_factory=list, max_length=TWIN_MAX_PARTS)
