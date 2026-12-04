"""Sketch any 2D profile on a default plane or an observed planar face (SOLUSDEV-330).

The circle payload, face binding and readback follow `onshape.create_circle_sketch`,
which is live-proven. Line segments, arcs and the default-plane ids are NOT yet.
"""

import hashlib
import json
import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any, Literal, Self

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from solus_api.connectors.contracts import ConnectorError
from solus_api.connectors.onshape import ONSHAPE_ID_RE, OnshapeConnector, element_base_path
from solus_api.connectors.onshape_add_feature import DEFAULT_PLANES, _selector_for
from solus_api.connectors.onshape_confirmation import (
    require_matching_preview,
    stable_geometry,
    stable_spec,
)
from solus_api.connectors.onshape_cut import FEATURE_ID_RE, Identity, _features, _healthy
from solus_api.connectors.onshape_ops import OnshapeOperation, workspace_for
from solus_api.connectors.onshape_refs import _candidates, _narrow
from solus_api.connectors.onshape_sketch import (
    _invalid,
    _microversion,
    _point,
    _spec,
    _unique,
    _unverified,
    _verify_parameters,
)

#: One nanometre: anything shorter has no direction to sketch along.
MIN_LENGTH_MM = 1e-6
SEGMENT = "BTMSketchCurveSegment-155"
CIRCLE = "BTCurveGeometryCircle-115"

Coordinate = Annotated[float, Field(ge=-5000, le=5000)]
Point2 = Annotated[list[Coordinate], Field(min_length=2, max_length=2)]
Radius = Annotated[float, Field(gt=0, le=5000)]
Side = Annotated[float, Field(gt=0, le=10000)]
Degrees = Annotated[float, Field(ge=-720, le=720)]
Metres = tuple[float, float]
IdSource = Callable[[], str]


class _SketchInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


def _span_mm(a: list[float], b: list[float]) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


class SketchLine(_SketchInput):
    type: Literal["line"]
    start: Point2
    end: Point2

    @model_validator(mode="after")
    def _has_length(self) -> Self:
        if _span_mm(self.start, self.end) < MIN_LENGTH_MM:
            raise ValueError("A line needs nonzero length")
        return self


class SketchCircle(_SketchInput):
    type: Literal["circle"]
    center: Point2
    radius: Radius


class SketchArc(_SketchInput):
    type: Literal["arc"]
    center: Point2
    radius: Radius
    start_deg: Degrees
    end_deg: Degrees

    @model_validator(mode="after")
    def _has_sweep(self) -> Self:
        if not 0 < self.end_deg - self.start_deg < 360:
            raise ValueError("An arc sweeps counterclockwise, more than 0 and under 360 degrees")
        return self


class SketchRectangle(_SketchInput):
    type: Literal["rectangle"]
    corner: Point2 | None = None
    center: Point2 | None = None
    width: Side
    height: Side

    @model_validator(mode="after")
    def _has_one_anchor(self) -> Self:
        if (self.corner is None) == (self.center is None):
            raise ValueError("A rectangle takes exactly one of corner or center")
        return self

    def anchor(self) -> tuple[float, float]:
        """The lower-left corner in mm."""
        if self.corner is not None:
            return self.corner[0], self.corner[1]
        assert self.center is not None
        return self.center[0] - self.width / 2, self.center[1] - self.height / 2


class SketchPolygon(_SketchInput):
    type: Literal["polygon"]
    center: Point2
    radius: Radius
    sides: Annotated[int, Field(ge=3, le=64)]


class SketchSlot(_SketchInput):
    type: Literal["slot"]
    start: Point2
    end: Point2
    width: Radius

    @model_validator(mode="after")
    def _has_length(self) -> Self:
        if _span_mm(self.start, self.end) < MIN_LENGTH_MM:
            raise ValueError("A slot needs distinct start and end")
        return self


SketchEntity = Annotated[
    SketchLine | SketchCircle | SketchArc | SketchRectangle | SketchPolygon | SketchSlot,
    Field(discriminator="type"),
]


class SketchFace(_SketchInput):
    """A face DESCRIBED, never named by id (onshape_refs' house rule); resolved live."""

    surface: Annotated[str, Field(pattern=r"^[A-Za-z_]{1,40}$")] | None = None
    body: Identity | None = None
    largest: bool | None = None
    smallest: bool | None = None
    nearest_to: Annotated[list[float], Field(min_length=3, max_length=3)] | None = None
    nearest_to_mm: Annotated[list[float], Field(min_length=3, max_length=3)] | None = None

    def selector(self) -> dict[str, Any]:
        """The add_feature selector grammar, so both tools resolve faces alike."""
        return _selector_for("face", self.model_dump(exclude_none=True), "face")


class GeneralSketchArgs(_SketchInput):
    document_id: Identity
    workspace_id: Identity | None = None
    element_id: Identity
    name: Annotated[str, Field(min_length=1, max_length=120)]
    plane: Literal["Top", "Front", "Right"] | None = None
    face: SketchFace | None = None
    entities: Annotated[list[SketchEntity], Field(min_length=1, max_length=64)]

    @model_validator(mode="after")
    def _has_one_placement(self) -> Self:
        if (self.plane is None) == (self.face is None):
            raise ValueError("Give exactly one placement: plane or face")
        return self


# ---------------------------------------------------------------- payload geometry


def _segment_line(entity_id: str, a: Metres, b: Metres) -> dict[str, Any]:
    """A line from `a`; Onshape's line parameter is distance along dir, in metres."""
    length = math.hypot(b[0] - a[0], b[1] - a[1])
    return {
        "btType": SEGMENT,
        "isConstruction": False,
        "entityId": entity_id,
        "startParam": 0.0,
        "endParam": length,
        "geometry": {
            "btType": "BTCurveGeometryLine-117",
            "pntX": a[0],
            "pntY": a[1],
            "dirX": (b[0] - a[0]) / length,
            "dirY": (b[1] - a[1]) / length,
        },
    }


def _circle_geometry(center: Metres, radius: float, x_dir: Metres) -> dict[str, Any]:
    return {
        "btType": CIRCLE,
        "xCenter": center[0],
        "yCenter": center[1],
        "radius": radius,
        "xDir": x_dir[0],
        "yDir": x_dir[1],
        "clockwise": False,
    }


def _segment_arc(
    entity_id: str, center: Metres, radius: float, x_dir: Metres, start: float, end: float
) -> dict[str, Any]:
    """Counterclockwise from `start` to `end` radians, measured from `x_dir`."""
    return {
        "btType": SEGMENT,
        "isConstruction": False,
        "entityId": entity_id,
        "centerId": f"{entity_id}.center",
        "startParam": start,
        "endParam": end,
        "geometry": _circle_geometry(center, radius, x_dir),
    }


def _metres(point: list[float]) -> Metres:
    return (point[0] / 1000, point[1] / 1000)


def _closed_lines(ids: IdSource, corners_mm: list[tuple[float, float]]) -> list[dict[str, Any]]:
    """Closed lines; consecutive segments share the SAME vertex floats."""
    vertices = [(x / 1000, y / 1000) for x, y in corners_mm]
    return [
        _segment_line(ids(), vertices[i], vertices[(i + 1) % len(vertices)])
        for i in range(len(vertices))
    ]


def _slot_curves(ids: IdSource, slot: SketchSlot) -> list[dict[str, Any]]:
    s, e = _metres(slot.start), _metres(slot.end)
    length = math.hypot(e[0] - s[0], e[1] - s[1])
    d = ((e[0] - s[0]) / length, (e[1] - s[1]) / length)
    n = (-d[1], d[0])
    r = slot.width / 2 / 1000

    def offset(p: Metres, k: float) -> Metres:
        return (p[0] + k * r * n[0], p[1] + k * r * n[1])

    # Each cap sweeps pi counterclockwise from its xDir, so it bulges outward and
    # starts exactly where the previous line ends.
    return [
        _segment_line(ids(), offset(s, -1), offset(e, -1)),
        _segment_arc(ids(), e, r, (-n[0], -n[1]), 0.0, math.pi),
        _segment_line(ids(), offset(e, 1), offset(s, 1)),
        _segment_arc(ids(), s, r, n, 0.0, math.pi),
    ]


def _emit_curves(ids: IdSource, entity: SketchEntity) -> list[dict[str, Any]]:
    if isinstance(entity, SketchLine):
        return [_segment_line(ids(), _metres(entity.start), _metres(entity.end))]
    if isinstance(entity, SketchCircle):
        identity = ids()
        geometry = _circle_geometry(_metres(entity.center), entity.radius / 1000, (1, 0))
        return [
            {
                "btType": "BTMSketchCurve-4",
                "isConstruction": False,
                "entityId": identity,
                "centerId": f"{identity}.center",
                "geometry": geometry,
            }
        ]
    if isinstance(entity, SketchArc):
        start, end = math.radians(entity.start_deg), math.radians(entity.end_deg)
        centre, radius = _metres(entity.center), entity.radius / 1000
        return [_segment_arc(ids(), centre, radius, (1, 0), start, end)]
    if isinstance(entity, SketchRectangle):
        (x, y), w, h = entity.anchor(), entity.width, entity.height
        return _closed_lines(ids, [(x, y), (x + w, y), (x + w, y + h), (x, y + h)])
    if isinstance(entity, SketchPolygon):
        (cx, cy), r, step = entity.center, entity.radius, 2 * math.pi / entity.sides
        corners = [
            (cx + r * math.cos(k * step), cy + r * math.sin(k * step)) for k in range(entity.sides)
        ]
        return _closed_lines(ids, corners)
    return _slot_curves(ids, entity)


def _entities_for(args: GeneralSketchArgs) -> list[dict[str, Any]]:
    prefix = "solus-" + hashlib.sha256(args.name.encode()).hexdigest()[:10]
    counter = iter(range(1, 10_000))

    def ids() -> str:
        return f"{prefix}-e{next(counter)}"

    return [curve for entity in args.entities for curve in _emit_curves(ids, entity)]


def _n(value: float) -> str:
    """Twelve significant digits: exact for any input the bounds allow, no '63.0' noise."""
    return format(value, ".12g")


def _mm(v: list[float] | tuple[float, float]) -> str:
    return f"({_n(v[0])}, {_n(v[1])})"


def _describe_entity(entity: SketchEntity) -> str:
    if isinstance(entity, SketchLine):
        return f"line {_mm(entity.start)} to {_mm(entity.end)} mm"
    if isinstance(entity, SketchCircle):
        return f"circle centre {_mm(entity.center)} radius {_n(entity.radius)} mm"
    if isinstance(entity, SketchArc):
        return (
            f"arc centre {_mm(entity.center)} radius {_n(entity.radius)} mm, "
            f"{_n(entity.start_deg)} to {_n(entity.end_deg)} degrees counterclockwise"
        )
    if isinstance(entity, SketchRectangle):
        return (
            f"rectangle lower-left corner {_mm(entity.anchor())}, "
            f"{_n(entity.width)} x {_n(entity.height)} mm"
        )
    if isinstance(entity, SketchPolygon):
        centre, radius = _mm(entity.center), _n(entity.radius)
        return f"{entity.sides}-sided polygon centre {centre} radius {radius} mm"
    return f"slot {_mm(entity.start)} to {_mm(entity.end)}, width {_n(entity.width)} mm"


# ---------------------------------------------------------------- observation


def _valid_tree(tree: Any) -> dict[str, Any]:
    _features(tree)
    if (
        not isinstance(tree.get("sourceMicroversion"), str)
        or not ONSHAPE_ID_RE.fullmatch(tree["sourceMicroversion"])
        or not isinstance(tree.get("serializationVersion"), str)
        or not tree["serializationVersion"]
        or type(tree.get("libraryVersion")) is not int
    ):
        raise _invalid()
    return dict(tree)


@dataclass(frozen=True)
class _ResolvedFace:
    part_id: str
    face_id: str
    area_m2: float | None
    origin: list[float]
    normal: list[float]
    body: dict[str, Any]

    def describe(self) -> str:
        area = "unknown area" if self.area_m2 is None else f"{self.area_m2 * 1e6:g} mm²"
        return (
            f"Part {self.part_id}, planar face {self.face_id}, {area}, "
            f"origin {_mm3(self.origin)} mm, normal {_mm3(self.normal, 1)}"
        )


def _mm3(v: list[float], scale: float = 1000) -> str:
    return "(" + ", ".join(f"{round(x * scale, 9):g}" for x in v) + ")"


async def _bodies(
    connector: OnshapeConnector,
    client: httpx.AsyncClient,
    args: GeneralSketchArgs,
    workspace: str,
    selector: dict[str, Any],
    microversion: str,
) -> Any:
    """One part's body details when the selector names it, else the studio's."""
    if selector.get("body"):
        # A validated Onshape id, so safe in the path; one part is far cheaper.
        path = element_base_path("parts", args.document_id, workspace, args.element_id)
        geometry = await connector.get_json(
            client, f"{path}/partid/{selector['body']}/bodydetails", what="sketch planar face"
        )
    else:
        path = element_base_path("partstudios", args.document_id, workspace, args.element_id)
        geometry = await connector.get_json(
            client,
            f"{path}/bodydetails",
            what="sketch planar face",
            params={"includeGeometricData": "true"},
        )
    if (
        not isinstance(geometry, dict)
        or geometry.get("errorEnum", "NO_ERROR") != "NO_ERROR"
        or _microversion(geometry) != microversion
    ):
        raise _invalid()
    return geometry.get("bodies")


async def _planar_face(
    connector: OnshapeConnector,
    client: httpx.AsyncClient,
    args: GeneralSketchArgs,
    workspace: str,
    microversion: str,
) -> _ResolvedFace:
    """The selector must resolve, at the live microversion, to exactly one planar face."""
    assert args.face is not None
    selector = args.face.selector()
    bodies = await _bodies(connector, client, args, workspace, selector, microversion)
    found = _narrow(_candidates(bodies, selector), selector)
    if len(found) != 1:
        raise ConnectorError(
            "not_found" if not found else "config_invalid",
            f"The face selector matched {len(found)} faces; it must match exactly one "
            "(narrow it with surface, body, largest, smallest or nearest_to_mm).",
        )
    face_id = found[0].entity_id
    owners = [
        body
        for body in bodies
        if isinstance(body, dict)
        and isinstance(body.get("faces"), list)
        and any(isinstance(f, dict) and f.get("id") == face_id for f in body["faces"])
    ]
    if len(owners) != 1 or not isinstance(owners[0].get("id"), str):
        raise _invalid()
    body = owners[0]
    if not ONSHAPE_ID_RE.fullmatch(face_id) or not ONSHAPE_ID_RE.fullmatch(body["id"]):
        raise _invalid()
    face = _unique(body["faces"], face_id)
    surface = face.get("surface")
    if not isinstance(surface, dict) or str(surface.get("type")).upper() != "PLANE":
        raise ConnectorError("config_invalid", "The selected face is not planar")
    origin, normal = _point(surface.get("origin")), _point(surface.get("normal"))
    if not math.isclose(math.hypot(*normal), 1.0, rel_tol=1e-6, abs_tol=1e-6):
        raise _invalid()
    return _ResolvedFace(body["id"], face_id, found[0].size, origin, normal, body)


def _fingerprint(
    body: Any, spec: dict[str, Any], tree: dict[str, Any], entities: list[dict[str, Any]]
) -> str:
    try:
        canonical = json.dumps(
            {
                "body": stable_geometry(body),
                # The exact curves to be posted: the card binds what is approved.
                "entities": entities,
                "spec": stable_spec(spec),
                # Fresh serialization metadata is echoed on POST, but is not CAD identity.
                "tree": stable_spec({k: v for k, v in tree.items() if k != "serializationVersion"}),
            },
            sort_keys=True,
            allow_nan=False,
        )
    except (TypeError, ValueError):
        raise _invalid() from None
    digest = hashlib.sha256(canonical.encode()).hexdigest()
    return ":".join(digest[i : i + 16] for i in range(0, 64, 16))


@dataclass(frozen=True)
class _GeneralSketch:
    args: GeneralSketchArgs
    base: str
    workspace: str
    tree: dict[str, Any]
    #: The face the selector resolved to; None on a default plane.
    face: _ResolvedFace | None
    fingerprint: str

    @classmethod
    async def observe(
        cls, connector: OnshapeConnector, client: httpx.AsyncClient, raw: dict[str, Any]
    ) -> "_GeneralSketch":
        try:
            args = GeneralSketchArgs.model_validate(
                {k: v for k, v in raw.items() if k != "_documents"}
            )
        except ValidationError:
            raise ConnectorError("config_invalid", "Invalid sketch arguments") from None
        if not args.name.strip() or not args.name.isprintable():
            raise ConnectorError("config_invalid", "Sketch name must be printable and nonempty")
        if args.face is not None:
            args.face.selector()  # refuse a malformed selector before any I/O
        workspace = await workspace_for(connector, client, args.model_dump(exclude_none=True))
        base = element_base_path("partstudios", args.document_id, workspace, args.element_id)
        tree = _valid_tree(
            await connector.get_json(client, f"{base}/features", what="sketch feature tree")
        )
        face = None
        if args.face is not None:
            face = await _planar_face(
                connector, client, args, workspace, tree["sourceMicroversion"]
            )
        spec = _spec(
            await connector.immutable_feature_specs(
                client,
                document_id=args.document_id,
                element_id=args.element_id,
                microversion_id=tree["sourceMicroversion"],
                collection="partstudios",
            )
        )
        body = face.body if face else None
        fingerprint = _fingerprint(body, spec, tree, _entities_for(args))
        return cls(args, base, workspace, tree, face, fingerprint)

    def entities(self) -> list[dict[str, Any]]:
        return _entities_for(self.args)

    def target(self) -> str:
        if self.face is not None:
            return self.face.face_id
        assert self.args.plane is not None
        return DEFAULT_PLANES[self.args.plane]

    def feature(self) -> dict[str, Any]:
        query = {"btType": "BTMIndividualQuery-138", "deterministicIds": [self.target()]}
        return {
            "btType": "BTMSketch-151",
            "featureType": "newSketch",
            "name": self.args.name,
            "suppressed": False,
            "parameters": [
                {
                    "btType": "BTMParameterQueryList-148",
                    "parameterId": "sketchPlane",
                    "queries": [query],
                }
            ],
            "entities": self.entities(),
            "constraints": [],
        }

    def rows(self) -> list[dict[str, Any]]:
        args = self.args
        values = [
            ("Sketch", args.name),
            ("Part Studio", f"{args.document_id} / {self.workspace} / {args.element_id}"),
            ("Source microversion", self.tree["sourceMicroversion"]),
            ("Geometry and specification", self.fingerprint),
        ]
        if self.face is None:
            values.append(("Placement", f"Default plane {args.plane} ({self.target()})"))
        else:
            values.append(
                ("Placement face (its plane origin is the sketch origin)", self.face.describe())
            )
        count, curves = len(args.entities), len(self.entities())
        values.append(("Entities", f"{count} requested, {curves} sketch curves, sketch-local mm"))
        # Every entity gets its own row: nothing approved is hidden.
        values += [
            (f"Entity {i}", _describe_entity(entity))
            for i, entity in enumerate(args.entities, start=1)
        ]
        return [{"label": k, "before": None, "after": v} for k, v in values]

    def verify(self, body: Any, identity: str) -> list[str]:
        matches = [f for f in _features(body) if f["featureId"] == identity]
        if len(matches) != 1 or not _healthy(body, matches[0]):
            raise _unverified()
        actual, expected = matches[0], self.feature()
        _verify_parameters(actual, expected)
        if (
            actual.get("constraints") != []
            or actual.get("featureType") != "newSketch"
            or actual.get("name") != self.args.name
        ):
            raise _unverified()
        entities = actual.get("entities")
        if not isinstance(entities, list) or any(not isinstance(e, dict) for e in entities):
            raise _unverified()
        observed = {e.get("entityId"): e for e in entities}
        wanted = {e["entityId"]: e for e in expected["entities"]}
        if len(observed) != len(entities) or set(observed) != set(wanted):
            raise _unverified()
        if any(
            entity.get("btType") != wanted[key]["btType"]
            or entity.get("isConstruction", False) is not False
            for key, entity in observed.items()
        ):
            raise _unverified()
        return list(wanted)


# ---------------------------------------------------------------- operation


async def preview_general_sketch(
    connector: OnshapeConnector, client: httpx.AsyncClient, args: dict[str, Any]
) -> list[dict[str, Any]]:
    return (await _GeneralSketch.observe(connector, client, args)).rows()


def _accepted_identity(result: Any, old_ids: set[str]) -> str:
    feature = result.get("feature") if isinstance(result, dict) else None
    identity = feature.get("featureId") if isinstance(feature, dict) else None
    if (
        not isinstance(identity, str)
        or not FEATURE_ID_RE.fullmatch(identity)
        or identity in old_ids
        or result.get("error")
        or result.get("errors")
        or result.get("microversionSkew")
        or result.get("success") is False
    ):
        raise _unverified()
    return identity


async def create_sketch(
    connector: OnshapeConnector, client: httpx.AsyncClient, args: dict[str, Any]
) -> dict[str, Any]:
    sketch = await _GeneralSketch.observe(connector, client, args)
    require_matching_preview(sketch.rows())
    old_ids = {f["featureId"] for f in _features(sketch.tree)}
    payload = {
        **{
            k: sketch.tree[k]
            for k in ("sourceMicroversion", "serializationVersion", "libraryVersion")
        },
        "rejectMicroversionSkew": True,
        "feature": sketch.feature(),
    }
    # Past this POST every doubt is mutation_unverified: never replayed.
    try:
        result = await connector.post_json(
            client, f"{sketch.base}/features", payload, what="sketch"
        )
        identity = _accepted_identity(result, old_ids)
        after = await connector.get_json(
            client, f"{sketch.base}/features", what="sketch verification"
        )
        entity_ids = sketch.verify(after, identity)
    except (ConnectorError, httpx.HTTPError, ValueError, TypeError) as exc:
        raise _unverified() from exc
    return {
        "feature_id": identity,
        "name": sketch.args.name,
        "entity_ids": entity_ids,
        "regions_hint": (
            "Extrude or revolve this profile with onshape.add_feature "
            f'(feature_type extrude or revolve, entities {{"sketch_regions": "{identity}"}}).'
        ),
    }


GENERAL_SKETCH_OPERATIONS = (
    OnshapeOperation(
        name="onshape.create_sketch",
        description=(
            "Sketch a 2D profile (line, circle, arc, rectangle, polygon, slot) on the Top, "
            "Front or Right plane, or on one planar face. Coordinates are sketch-local mm; "
            "face is a selector (surface, body, largest, smallest, nearest_to_mm), never an "
            "id, and must match exactly one planar face; its plane origin is the sketch "
            "origin, shown in the preview. Then call onshape.add_feature with feature_type "
            'extrude or revolve and entities {"sketch_regions": <feature_id>}. '
            "Needs preview and approval."
        ),
        params=GeneralSketchArgs.model_json_schema(),
        returns={"type": "object"},
        run=create_sketch,
        preview=preview_general_sketch,
        requires_confirmation=True,
        tags=("write", "geometry"),
    ),
)
