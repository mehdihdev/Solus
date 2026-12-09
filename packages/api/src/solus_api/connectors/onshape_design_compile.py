"""Compile a validated CAD `DesignPlan` into ordered Onshape steps (ADR-047.3-5,
docs/api/onshape-design.md sections 3, 5 and 6).

Pure: plan + local preview + target in, `CompiledPlan` out; no Onshape call. Each step is one POST
whose JSON body is built just before it is posted, from the ids earlier steps produced.

Decisions recorded here (see the report to the orchestrator for what is unverified live):
- A hole is not Onshape's `hole` feature (its schema is unverified): it is a circle sketch on the
  hole's plane plus an extrude REMOVE (blind or through-all); a counterbore adds a concentric
  larger circle sketch and a second REMOVE of the counterbore depth.
- Selectors become point-containment queries from the preview's anchors (`onshape_design_queries`).
- A face support compiles to the default plane parallel to it (plus one shared offset plane);
  geometry is carried across with a rigid map. A plane at zero offset is not posted.
- `taper_deg` and a symmetric through-all pocket are refused (`unsupported_taper`,
  `unsupported_direction`) rather than built differently from the preview.
- Pad "normal" runs along the sketch frame's normal, pocket "into" against it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any, Final

from solus_contracts.design.models import (
    Body,
    Chamfer,
    Circle,
    DesignPlan,
    Fillet,
    Hole,
    Insert,
    Mate,
    Op,
    Pad,
    PlaneRef,
    PlanValidationError,
    Pocket,
    Sketch,
)

from solus_api.connectors.onshape import ONSHAPE_ID_RE, element_base_path
from solus_api.connectors.onshape_design_assembly import insert_step, mate_steps
from solus_api.connectors.onshape_design_features import (
    chamfer_feature,
    envelope,
    extrude_feature,
    fillet_feature,
    plane_feature,
    sketch_feature,
)
from solus_api.connectors.onshape_design_queries import (
    BodyRef,
    default_plane_query,
    entity_query,
    plain_number,
    plane_query,
    scope_query,
)
from solus_api.connectors.onshape_design_sketch import (
    PLANE_FRAMES,
    PlaneFrame,
    PlaneMap,
    SketchSite,
    local_anchor,
    local_frame,
    opposite_direction,
    plane_for_normal,
    plane_offset,
    project,
    sketch_entities,
)
from solus_api.connectors.onshape_design_steps import CompiledPlan, DesignTarget, Ids, Step
from solus_api.design.types import LocalBuild

Vec3 = tuple[float, float, float]
_PLANE_EPSILON: Final = 1e-9


@dataclass(frozen=True)
class _Body:
    name: str
    ref: BodyRef | None  # None until a NEW extrude creates the body


@dataclass(frozen=True)
class _Sketched:
    site: SketchSite
    key: str
    body_id: str


class _Compiler:
    def __init__(
        self, plan: DesignPlan, local: LocalBuild, target: DesignTarget, parts: Mapping[str, str]
    ) -> None:
        self.plan, self.local, self.target, self.parts = plan, local, target, parts
        self.steps: list[Step] = []
        self.bodies: dict[str, _Body] = {}
        self.sketches: dict[str, _Sketched] = {}
        self.existing: dict[str, str] = {}
        self.inserted: set[str] = set()
        self.plane_keys: set[str] = set()
        self.features_path = (
            element_base_path(
                "partstudios", target.document_id, target.workspace_id, target.element_id
            )
            + "/features"
        )
        self.handlers: dict[str, Callable[[int, Any], None]] = {
            "body": self._body,
            "sketch": self._sketch,
            "pad": self._pad,
            "pocket": self._pocket,
            "hole": self._hole,
            "fillet": self._fillet,
            "chamfer": self._chamfer,
            "insert": self._insert,
            "mate": self._mate,
        }

    def run(self) -> CompiledPlan:
        for index, op in enumerate(self.plan.ops):
            handler = self.handlers.get(op.OP)
            if handler is None:
                raise PlanValidationError(f"$.ops[{index}].op", "unsupported_op")
            handler(index, op)
        created: dict[str, str] = {}
        creators: dict[str, str] = {}
        for body_id, body in self.bodies.items():
            if body.ref is not None and body.ref.created_by is not None:
                created[body_id] = body.name
                creators[body_id] = body.ref.created_by
        return CompiledPlan(
            steps=tuple(self.steps),
            target=self.target,
            new_bodies=created,
            existing_parts=dict(self.existing),
            creators=creators,
        )

    # -- steps
    def _add(
        self, key: str, op_id: str, op: str, kind: str, build: Callable[[Ids], dict[str, Any]]
    ) -> None:
        self.steps.append(
            Step(
                key=key,
                op_id=op_id,
                op=op,
                kind=kind,  # type: ignore[arg-type]
                surface="partstudio",
                path=self.features_path,
                build=build,
            )
        )

    def _plane_step(self, op_id: str, op: str, plane: PlaneFrame, offset: float) -> str | None:
        """The shared offset plane for (plane, offset), posted on first use; None at zero."""
        if abs(offset) < _PLANE_EPSILON:
            return None
        text = plain_number(offset)
        key = f"plane.{plane.name}.{text}"
        if key not in self.plane_keys:
            self.plane_keys.add(key)
            name = f"Plane {plane.name} {text} mm"
            base = default_plane_query(plane.name)
            self._add(
                key,
                op_id,
                op,
                "plane",
                lambda ids: envelope(ids, plane_feature(name, base, offset)),
            )
        return key

    def _sketch_step(
        self,
        key: str,
        op_id: str,
        op: str,
        name: str,
        site: SketchSite,
        entities: list[dict[str, Any]],
    ) -> None:
        def build(ids: Ids) -> dict[str, Any]:
            plane = (
                plane_query(site.plane_key, ids)
                if site.plane_key
                else default_plane_query(site.plane.name)
            )
            return envelope(ids, sketch_feature(name, plane, entities))

        self._add(key, op_id, op, "sketch", build)

    def _extrude_step(
        self,
        key: str,
        op_id: str,
        op: str,
        name: str,
        sketch_key: str,
        ref: BodyRef | None,
        shape: tuple[str, str, float | None, bool],
    ) -> None:
        operation, bound, depth, opposite = shape

        def build(ids: Ids) -> dict[str, Any]:
            feature = extrude_feature(
                name,
                operation=operation,
                bound=bound,
                depth_mm=depth,
                opposite=opposite,
                sketch_feature_id=ids.feature(sketch_key),
                scope=scope_query(ref, ids) if ref is not None else None,
            )
            return envelope(ids, feature)

        self._add(key, op_id, op, "extrude", build)

    # -- ops
    def _body(self, index: int, op: Body) -> None:
        if not op.existing:
            self.bodies[op.id] = _Body(op.name, None)
            return
        part_id = self.parts.get(op.name)
        if part_id is None:
            raise PlanValidationError(f"$.ops[{index}].name", "object_not_found")
        self.bodies[op.id] = _Body(op.name, BodyRef(part_id=part_id))
        self.existing[op.id] = part_id

    def _plane_site(self, op: Sketch) -> SketchSite:
        assert isinstance(op.support, PlaneRef)
        plane = PLANE_FRAMES[op.support.plane]
        key = self._plane_step(op.id, "sketch", plane, op.support.offset_mm)
        return SketchSite(plane, key, PlaneMap.identity(), plane.n)

    def _face_site(self, index: int, op: Sketch) -> SketchSite:
        frame = local_frame(self.local, op.id)
        plane = plane_for_normal(frame.n, f"$.ops[{index}].support")
        key = self._plane_step(op.id, "sketch", plane, plane_offset(plane, frame.origin))
        return SketchSite(plane, key, PlaneMap.from_frame(frame, plane), frame.n)

    def _sketch(self, index: int, op: Sketch) -> None:
        site = (
            self._plane_site(op) if isinstance(op.support, PlaneRef) else self._face_site(index, op)
        )
        entities = sketch_entities(op.geometry, site.mapping)
        name = f"{self.bodies[op.body].name} sketch"
        self._sketch_step(op.id, op.id, "sketch", name, site, entities)
        self.sketches[op.id] = _Sketched(site, op.id, op.body)

    def _pad(self, index: int, op: Pad) -> None:
        if op.taper_deg:
            raise PlanValidationError(f"$.ops[{index}].taper_deg", "unsupported_taper")
        sketched = self.sketches[op.sketch]
        body = self.bodies[sketched.body_id]
        symmetric = op.direction == "symmetric"
        opposite = (
            False
            if symmetric
            else opposite_direction(sketched.site, forward=op.direction == "normal")
        )
        new = body.ref is None
        key = f"{op.id}.ex"
        shape = (
            "NEW" if new else "ADD",
            "SYMMETRIC" if symmetric else "BLIND",
            op.length_mm,
            opposite,
        )
        name = body.name if new else f"{body.name} pad"
        self._extrude_step(key, op.id, "pad", name, sketched.key, body.ref, shape)
        if new:
            self.bodies[sketched.body_id] = replace(body, ref=BodyRef(created_by=key))

    def _require_built(self, body: _Body, path: str) -> BodyRef:
        if body.ref is None:
            raise PlanValidationError(path, "bad_value")
        return body.ref

    def _pocket(self, index: int, op: Pocket) -> None:
        sketched = self.sketches[op.sketch]
        symmetric = op.direction == "symmetric"
        if symmetric and op.through_all:
            raise PlanValidationError(f"$.ops[{index}].direction", "unsupported_direction")
        body = self.bodies[sketched.body_id]
        ref = self._require_built(body, f"$.ops[{index}].sketch")
        bound = "THROUGH_ALL" if op.through_all else ("SYMMETRIC" if symmetric else "BLIND")
        depth = None if op.through_all else op.depth_mm
        opposite = False if symmetric else opposite_direction(sketched.site, forward=False)
        shape = ("REMOVE", bound, depth, opposite)
        self._extrude_step(
            f"{op.id}.ex", op.id, "pocket", f"{body.name} pocket", sketched.key, ref, shape
        )

    def _hole(self, index: int, op: Hole) -> None:
        frame = local_frame(self.local, op.id)
        plane = plane_for_normal(frame.n, f"$.ops[{index}].face")
        key = self._plane_step(op.id, "hole", plane, plane_offset(plane, frame.origin))
        site = SketchSite(plane, key, PlaneMap.identity(), frame.n)
        body = self.bodies[op.body]
        ref = self._require_built(body, f"$.ops[{index}].body")
        centres = [project(p, plane) for p in op.positions]
        bound, depth = ("THROUGH_ALL", None) if op.through_all else ("BLIND", op.depth_mm)
        cuts = [("", op.diameter_mm, bound, depth)]
        if op.counterbore is not None:
            cuts.append(("cb", op.counterbore.diameter_mm, "BLIND", op.counterbore.depth_mm))
        opposite = opposite_direction(site, forward=False)
        for tag, diameter, end, deep in cuts:
            circles = [Circle(id="c", center=c, radius=diameter / 2) for c in centres]
            sketch_key = f"{op.id}.{tag}sk"
            self._sketch_step(
                sketch_key,
                op.id,
                "hole",
                f"{body.name} hole sketch",
                site,
                sketch_entities(circles, PlaneMap.identity()),
            )
            self._extrude_step(
                f"{op.id}.{tag}ex",
                op.id,
                "hole",
                f"{body.name} hole",
                sketch_key,
                ref,
                ("REMOVE", end, deep, opposite),
            )

    def _edge_queries(
        self, index: int, op: Fillet | Chamfer
    ) -> Callable[[Ids], list[dict[str, Any]]]:
        ref = self._require_built(self.bodies[op.body], f"$.ops[{index}].body")
        points = [
            local_anchor(self.local, f"$.ops[{index}].edges[{j}]").point
            for j in range(len(op.edges))
        ]
        return lambda ids: [entity_query(ref, "EDGE", point, ids) for point in points]

    def _fillet(self, index: int, op: Fillet) -> None:
        queries, name = self._edge_queries(index, op), f"{self.bodies[op.body].name} fillet"
        self._add(
            op.id,
            op.id,
            "fillet",
            "fillet",
            lambda ids: envelope(ids, fillet_feature(name, queries(ids), op.radius_mm)),
        )

    def _chamfer(self, index: int, op: Chamfer) -> None:
        queries, name = self._edge_queries(index, op), f"{self.bodies[op.body].name} chamfer"
        self._add(
            op.id,
            op.id,
            "chamfer",
            "chamfer",
            lambda ids: envelope(ids, chamfer_feature(name, queries(ids), op.size_mm)),
        )

    def _insert(self, index: int, op: Insert) -> None:
        ref = self._require_built(self.bodies[op.body], f"$.ops[{index}].body")
        body_id = op.body

        def part_for(ids: Ids) -> str:
            return ref.part_id if ref.part_id is not None else ids.part(body_id)

        self.steps.append(insert_step(index, op, self.target, part_for))
        self.inserted.add(op.id)

    def _mate(self, index: int, op: Mate) -> None:
        self.steps.extend(mate_steps(index, op, self.local, self.target, self.inserted))


def _check_target(target: DesignTarget, parts: Mapping[str, str]) -> None:
    identities = [target.document_id, target.workspace_id, target.element_id]
    identities += [target.assembly_id] if target.assembly_id is not None else []
    if not all(ONSHAPE_ID_RE.fullmatch(i) for i in identities):
        raise ValueError("the design target must name Onshape ids")
    if not all(ONSHAPE_ID_RE.fullmatch(p) for p in parts.values()):
        raise ValueError("parts must map names to Onshape part ids")


def compile_plan(
    plan: DesignPlan, local: LocalBuild, target: DesignTarget, parts: Mapping[str, str]
) -> CompiledPlan:
    """Compile `plan` (validated, every op supported by Onshape) for `target`. `parts` maps an
    existing part's name to its Onshape part id (the parts list)."""
    _check_target(target, parts)
    ops: tuple[Op, ...] = plan.ops
    if any(op.OP in ("insert", "mate") for op in ops) and target.assembly_id is None:
        raise PlanValidationError("$.assembly_id", "missing_field")
    return _Compiler(plan, local, target, parts).run()
