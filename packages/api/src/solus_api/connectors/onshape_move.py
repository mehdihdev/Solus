"""Move one top-level assembly part instance (SOLUSDEV-330), Solus-built pose only.

Two modes. `snap` places the instance so its own mate connector sits face to face on
another occurrence's connector: same origin, Z axes opposed, X axes aligned — exactly the
pose `create_fastened_mate` accepts. With the target connector's world frame T, the flip
F = diag(1, -1, -1) and the source connector's frame L in its own part, the new pose is
P' = T·F·L⁻¹. `relative` turns the instance about a world axis through its own origin,
then translates it by millimetres. The model never supplies a matrix.

Matrices are Onshape's occurrence transforms: 16 numbers, row-major 4x4, metres, the
translation at indices 3, 7 and 11 (the layout every read here already measures).
The write is guarded like the other assembly writes: a live pre-write read bound to the
approved card, one POST, and a readback that must show exactly the computed pose.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Annotated, Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from solus_api.connectors.contracts import ConnectorError
from solus_api.connectors.onshape import ONSHAPE_ID_RE, OnshapeConnector, element_base_path
from solus_api.connectors.onshape_circle_geometry import _poses, _rigid, _vector
from solus_api.connectors.onshape_confirmation import require_matching_preview
from solus_api.connectors.onshape_cut import Identity
from solus_api.connectors.onshape_ops import OnshapeOperation, workspace_for

_TOKEN = Annotated[str, Field(pattern=r"^[A-Za-z0-9_+/-]{1,128}$")]
_MM = Annotated[float, Field(ge=-5000, le=5000)]
#: Readback agreement, as strict as the fastened-mate coincidence check that follows.
_TOLERANCE = 1e-8
#: The smallest move the readback can tell from none (1 µm, a millionth of a degree).
_MIN_MM, _MIN_DEG = 1e-3, 1e-6
_FLIP = [1.0, 0, 0, 0, 0, -1, 0, 0, 0, 0, -1, 0, 0, 0, 0, 1]
_AXES = {"x": (1.0, 0.0, 0.0), "y": (0.0, 1.0, 0.0), "z": (0.0, 0.0, 1.0)}
_RELATIVE_FIELDS = ("translate_mm", "rotate_deg", "rotate_axis")
_SNAP_FIELDS = ("source_connector_id", "target_connector_id")


class MoveArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    document_id: Identity
    element_id: Identity
    workspace_id: Identity | None = None
    instance_id: _TOKEN
    mode: Literal["snap", "relative", "align"]
    source_connector_id: _TOKEN | None = None
    reference_instance_id: _TOKEN | None = None
    target_connector_id: _TOKEN | None = None
    translate_mm: Annotated[list[_MM], Field(min_length=3, max_length=3)] = [0.0, 0.0, 0.0]
    rotate_deg: Annotated[float, Field(ge=-360, le=360)] = 0.0
    rotate_axis: Literal["x", "y", "z"] = "z"

    @model_validator(mode="after")
    def _one_mode(self) -> MoveArgs:
        given = self.model_fields_set
        if self.mode == "align":
            if (
                any(f in given for f in (*_RELATIVE_FIELDS, *_SNAP_FIELDS))
                or not self.reference_instance_id
                or self.reference_instance_id == self.instance_id
            ):
                raise ValueError("align takes one other instance's id only")
            return self
        if "reference_instance_id" in given:
            raise ValueError("only align takes a reference instance")
        if self.mode == "snap":
            if any(f in given for f in _RELATIVE_FIELDS) or not all(
                getattr(self, f) for f in _SNAP_FIELDS
            ):
                raise ValueError("snap takes the two connector ids only")
        elif any(f in given for f in _SNAP_FIELDS) or (
            max(abs(v) for v in self.translate_mm) < _MIN_MM
            and min(self.rotate_deg % 360, -self.rotate_deg % 360) < _MIN_DEG
        ):
            raise ValueError("a relative move takes a visible translation or rotation")
        return self


def _invalid(message: str) -> ConnectorError:
    return ConnectorError("config_invalid", message)


def _unverified(mated: bool) -> ConnectorError:
    hint = " A mate on it may have held it in place." if mated else ""
    return ConnectorError(
        "mutation_unverified",
        f"The move could not be verified.{hint} Read the assembly before trying again.",
    )


def _mul(a: list[float], b: list[float]) -> list[float]:
    return [sum(a[r * 4 + k] * b[k * 4 + c] for k in range(4)) for r in range(4) for c in range(4)]


def _inverse(m: list[float]) -> list[float]:
    """A rigid transform's inverse: Rᵀ and −Rᵀt."""
    rt = [m[c * 4 + r] for r in range(3) for c in range(3)]
    t = [m[3], m[7], m[11]]
    back = [-sum(rt[r * 3 + k] * t[k] for k in range(3)) for r in range(3)]
    return [*rt[0:3], back[0], *rt[3:6], back[1], *rt[6:9], back[2], 0, 0, 0, 1]


def _local(feature: dict[str, Any]) -> list[float]:
    """A connector's frame in its own part, as a rigid 4x4."""
    data = feature.get("featureData")
    cs = data.get("mateConnectorCS") if isinstance(data, dict) else None
    if not isinstance(cs, dict):
        raise ConnectorError("api_error", "Onshape returned a connector without its frame")
    origin = _vector(cs.get("origin"))
    axes = [_vector(cs.get(key)) for key in ("xAxis", "yAxis", "zAxis")]
    rows = [[*(axis[i] for axis in axes), origin[i]] for i in range(3)]
    return _rigid([*rows[0], *rows[1], *rows[2], 0, 0, 0, 1])


def _connector(root: dict[str, Any], identity: str) -> dict[str, Any]:
    features = root.get("features")
    rows = features if isinstance(features, list) else []
    matches = [f for f in rows if isinstance(f, dict) and f.get("id") == identity]
    if (
        len(matches) != 1
        or matches[0].get("featureType") != "mateConnector"
        or matches[0].get("suppressed") is not False
    ):
        raise _invalid(f"No usable mate connector {identity} in this assembly")
    return matches[0]


def _owner(feature: dict[str, Any]) -> tuple[str, ...]:
    data = feature.get("featureData")
    path = data.get("occurrence") if isinstance(data, dict) else None
    if not isinstance(path, list) or not path or not all(isinstance(p, str) for p in path):
        raise ConnectorError("api_error", "Onshape returned a connector without its occurrence")
    return tuple(path)


def snap_pose(root: dict[str, Any], path: tuple[str, ...], source: str, target: str) -> list[float]:
    """The pose that puts `source` (on `path`) face to face on `target` (elsewhere)."""
    source_feature, target_feature = _connector(root, source), _connector(root, target)
    if _owner(source_feature) != path:
        raise _invalid("The source connector must be on the instance being moved")
    target_path = _owner(target_feature)
    if target_path[: len(path)] == path:
        raise _invalid("The target connector must be on a different occurrence")
    poses = _poses(root)
    if target_path not in poses:
        raise ConnectorError("api_error", "Onshape returned a connector on no occurrence")
    world = _mul(poses[target_path], _local(target_feature))
    return _rigid(_mul(_mul(world, _FLIP), _inverse(_local(source_feature))))


def aligned_pose(
    root: dict[str, Any],
    instance_id: str,
    reference_id: str,
    poses: dict[tuple[str, ...], Any],
) -> list[float]:
    """The pose of `reference_id`, for a part modelled in the SAME Part Studio: both parts
    then keep the relative placement they were designed with."""
    rows = {r["id"]: r for r in root["instances"] if isinstance(r, dict) and "id" in r}
    reference, moved = rows.get(reference_id), rows.get(instance_id)
    if reference is None or (reference_id,) not in poses:
        raise _invalid("Name a top-level instance of this assembly as the reference")
    if reference.get("type") != "Part" or reference.get("suppressed") is True:
        raise _invalid("The reference must be an unsuppressed part instance")
    studio = ("documentId", "elementId")
    if moved is None or any(
        not isinstance(moved.get(k), str) or moved.get(k) != reference.get(k) for k in studio
    ):
        raise _invalid(
            "align needs both parts from the same Part Studio; this reference is from another"
        )
    return _rigid(list(poses[(reference_id,)]))


def rotation_about(
    pose: list[float], translate_mm: list[float], deg: float, axis: str
) -> list[float]:
    """Turn `pose` about a world axis through its own origin, then translate (mm)."""
    x, y, z = _AXES[axis]
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    k = 1 - c
    turn = [
        [c + x * x * k, x * y * k - z * s, x * z * k + y * s],
        [y * x * k + z * s, c + y * y * k, y * z * k - x * s],
        [z * x * k - y * s, z * y * k + x * s, c + z * z * k],
    ]
    rows = []
    for r in range(3):
        rotated = [sum(turn[r][k2] * pose[k2 * 4 + col] for k2 in range(3)) for col in range(3)]
        rows += [*rotated, pose[r * 4 + 3] + translate_mm[r] / 1000]
    return _rigid([*rows, 0, 0, 0, 1])


def _label(value: Any, fallback: str) -> str:
    text = "".join(ch if ch.isprintable() else " " for ch in str(value or "")).strip()
    return text[:120] or fallback


def _mm(pose: list[float]) -> list[float]:
    return [round(pose[i] * 1000, 3) + 0.0 for i in (3, 7, 11)]


def _shown(values: list[float]) -> str:
    return ", ".join(str(v) for v in values)


@dataclass(frozen=True)
class _Move:
    args: MoveArgs
    base: str
    root: dict[str, Any]
    path: tuple[str, ...]
    before: list[float]
    after: list[float]
    names: dict[str, str]
    mates: tuple[tuple[str, ...], int]

    @classmethod
    async def observe(
        cls, connector: OnshapeConnector, client: httpx.AsyncClient, raw: dict[str, Any]
    ) -> _Move:
        try:
            args = MoveArgs.model_validate({k: v for k, v in raw.items() if k != "_documents"})
        except ValidationError:
            raise _invalid("Invalid move arguments") from None
        workspace = await workspace_for(connector, client, args.model_dump(exclude_none=True))
        base = element_base_path("assemblies", args.document_id, workspace, args.element_id)
        body = await connector.get_json(
            client,
            base,
            what="root assembly",
            params={"includeMateFeatures": "true", "includeMateConnectors": "true"},
        )
        root = _root(body)
        path = (args.instance_id,)
        poses = _poses(root)
        names = _names(root)
        _movable(root, args.instance_id, poses)
        before = poses[path]
        if args.mode == "align":
            after = aligned_pose(root, args.instance_id, args.reference_instance_id or "", poses)
        elif args.mode == "snap":
            after = snap_pose(
                root, path, args.source_connector_id or "", args.target_connector_id or ""
            )
        else:
            after = rotation_about(before, args.translate_mm, args.rotate_deg, args.rotate_axis)
        return cls(args, base, root, path, before, after, names, _mates_on(root, path))

    def rows(self) -> list[dict[str, Any]]:
        a, micro = self.args, self.root["documentMicroversion"]
        if a.mode == "align":
            reference = a.reference_instance_id or ""
            how = (
                f"as designed: the pose of {self.names.get(reference, reference)}, a part from "
                "the same Part Studio, so it sits where it was modelled relative to that part"
            )
        elif a.mode == "snap":
            target = _owner(_connector(self.root, a.target_connector_id or ""))
            how = (
                f"face to face: connector {a.source_connector_id} onto connector "
                f"{a.target_connector_id} on {self.names.get(target[0], target[0])}"
            )
        else:
            how = (
                f"turn {float(a.rotate_deg)!r}° about world {a.rotate_axis.upper()} "
                "through its origin, "
                f"then move {_shown([float(v) for v in a.translate_mm])} mm"
            )
        names, more = self.mates
        mated = (
            "; ".join(f'"{name}"' for name in names)
            + (f" and {more} more" if more else "")
            + " (may hold it in place; Onshape can move it back)"
            if names
            else "none"
        )
        place = [{"label": "workspace", "before": None, "after": a.workspace_id}]
        return [
            {"label": "assembly", "before": None, "after": f"{a.document_id} / {a.element_id}"},
            *(place if a.workspace_id else []),
            {"label": "assembly microversion", "before": micro, "after": micro},
            {
                "label": "move instance",
                "before": None,
                "after": f"{self.names[a.instance_id]} ({a.instance_id})",
            },
            {"label": "how", "before": None, "after": how},
            {
                "label": "origin (mm)",
                "before": _shown(_mm(self.before)),
                "after": _shown(_mm(self.after)),
            },
            {
                "label": "orientation",
                "before": _shown([round(v, 4) + 0.0 for v in _rotation(self.before)]),
                "after": _shown([round(v, 4) + 0.0 for v in _rotation(self.after)]),
            },
            {"label": "mates on it", "before": None, "after": mated},
            {
                "label": "undo",
                "before": None,
                "after": "move it back to the 'before' origin and orientation shown above",
            },
        ]


def _rotation(pose: list[float]) -> list[float]:
    return [pose[r * 4 + c] for r in range(3) for c in range(3)]


def _root(body: Any) -> dict[str, Any]:
    root = body.get("rootAssembly") if isinstance(body, dict) else None
    if (
        not isinstance(root, dict)
        or not isinstance(root.get("documentMicroversion"), str)
        or not ONSHAPE_ID_RE.fullmatch(root["documentMicroversion"])
        or root.get("configuration") != "default"
        or not isinstance(root.get("instances"), list)
        or not isinstance(root.get("occurrences"), list)
    ):
        raise ConnectorError("api_error", "Onshape returned an invalid root assembly")
    return root


def _names(root: dict[str, Any]) -> dict[str, str]:
    return {
        row["id"]: _label(row.get("name"), row["id"])
        for row in root["instances"]
        if isinstance(row, dict) and isinstance(row.get("id"), str)
    }


def _movable(root: dict[str, Any], instance_id: str, poses: dict[tuple[str, ...], Any]) -> None:
    rows = [r for r in root["instances"] if isinstance(r, dict) and r.get("id") == instance_id]
    if len(rows) != 1 or (instance_id,) not in poses:
        raise _invalid("Name a top-level instance of this assembly")
    if rows[0].get("type") != "Part" or rows[0].get("suppressed") is True:
        raise _invalid("Only an unsuppressed part instance can be moved")
    occurrence = next(
        (o for o in root["occurrences"] if isinstance(o, dict) and o.get("path") == [instance_id]),
        None,
    )
    if occurrence is None:
        raise _invalid("Name a top-level instance of this assembly")
    if occurrence.get("fixed") is True:
        raise _invalid("This instance is fixed in place; unfix it in Onshape first")


def _mates_on(root: dict[str, Any], path: tuple[str, ...]) -> tuple[tuple[str, ...], int]:
    """Names of the mates that reference the instance (first ten) and how many more."""
    features = root.get("features")
    found = []
    for feature in features if isinstance(features, list) else []:
        data = feature.get("featureData") if isinstance(feature, dict) else None
        if not isinstance(data, dict) or feature.get("featureType") != "mate":
            continue
        entities = data.get("matedEntities")
        if isinstance(entities, list) and any(_on(entity, path) for entity in entities):
            found.append(_label(data.get("name"), str(feature.get("id"))).replace('"', "'"))
    return tuple(found[:10]), max(0, len(found) - 10)


def _on(entity: Any, path: tuple[str, ...]) -> bool:
    occurrence = entity.get("matedOccurrence") if isinstance(entity, dict) else None
    return (
        isinstance(occurrence, list)
        and all(isinstance(item, str) for item in occurrence)
        and tuple(occurrence[: len(path)]) == path
    )


def _agrees(actual: list[float], expected: list[float]) -> bool:
    return all(abs(a - b) <= _TOLERANCE for a, b in zip(actual, expected, strict=True))


async def preview_move(
    connector: OnshapeConnector, client: httpx.AsyncClient, args: dict[str, Any]
) -> list[dict[str, Any]]:
    return (await _Move.observe(connector, client, args)).rows()


async def move_instance(
    connector: OnshapeConnector, client: httpx.AsyncClient, args: dict[str, Any]
) -> dict[str, Any]:
    move = await _Move.observe(connector, client, args)
    require_matching_preview(move.rows())
    try:
        await connector.post_json(
            client,
            f"{move.base}/occurrencetransforms",
            {
                "occurrences": [{"path": list(move.path)}],
                "transform": move.after,
                "isRelative": False,
            },
            what="instance move",
            allow_empty=True,
        )
    except ConnectorError as exc:
        # A refused credential can safely refresh; other POST failures may have moved it.
        if exc.code == "invalid_credentials":
            raise
        raise _unverified(bool(move.mates[0])) from exc
    try:
        after = _poses(_root(await connector.get_json(client, move.base, what="root assembly")))
    except ConnectorError as exc:
        # In particular a 401 AFTER the move must not make the caller rerun the write.
        raise _unverified(bool(move.mates[0])) from exc
    before = _poses(move.root)
    others = [p for p in before if p != move.path]
    if (
        after.keys() != before.keys()
        or not _agrees(after[move.path], move.after)
        or any(not _agrees(after[p], before[p]) for p in others)
    ):
        raise _unverified(bool(move.mates[0]))
    return {
        "instance_id": move.args.instance_id,
        "origin_mm_before": _mm(move.before),
        "origin_mm_after": _mm(after[move.path]),
    }


_ID = {"type": "string", "description": "Opaque Onshape id from a fresh assembly read."}
MOVE_OPERATIONS = (
    OnshapeOperation(
        name="onshape.move_instance",
        description=(
            "Move one top-level part instance in an assembly. mode=snap puts the instance's "
            "own mate connector (source_connector_id) face to face on another occurrence's "
            "connector (target_connector_id) — the pose onshape.create_fastened_mate then "
            "accepts, so to attach an inserted part: create a connector on each, snap, then "
            "fasten. mode=relative turns it rotate_deg about a world axis through its origin, "
            "then moves it translate_mm. mode=align gives it the pose of reference_instance_id, "
            "which must be an instance of the very part it was modelled on (the part whose face "
            "it was sketched on) from the same Part Studio: an imported studio keeps each part "
            "in its own local frame, so any other part puts it in the wrong place. Insert it "
            "into the assembly where that part is a top-level instance. Solus computes the "
            "pose; the readback must match it. "
            "Requires approval."
        ),
        params={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "document_id": {"type": "string"},
                "workspace_id": {"type": "string"},
                "element_id": {"type": "string", "description": "The assembly element id."},
                "instance_id": {**_ID, "description": "Top-level instance id to move."},
                "mode": {"type": "string", "enum": ["snap", "relative", "align"]},
                "reference_instance_id": {
                    **_ID,
                    "description": (
                        "align: an instance of the part it was sketched on and modelled against."
                    ),
                },
                "source_connector_id": {**_ID, "description": "snap: connector on the instance."},
                "target_connector_id": {**_ID, "description": "snap: connector to sit on."},
                "translate_mm": {
                    "type": "array",
                    "items": {"type": "number", "minimum": -5000, "maximum": 5000},
                    "minItems": 3,
                    "maxItems": 3,
                    "description": "relative: world X, Y, Z in millimetres.",
                },
                "rotate_deg": {"type": "number", "minimum": -360, "maximum": 360},
                "rotate_axis": {"type": "string", "enum": ["x", "y", "z"]},
            },
            "required": ["document_id", "element_id", "instance_id", "mode"],
        },
        returns={"type": "object"},
        run=move_instance,
        requires_confirmation=True,
        preview=preview_move,
        tags=("write", "geometry"),
    ),
)
