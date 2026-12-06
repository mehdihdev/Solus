"""Result metrics of the local preview, in the FreeCAD dry-run shape (docs/api/onshape-design.md
4.5): bounding box, volume, per-body figures, sketches and interference.

The scene is the Part Studio (plan bodies plus the reference parts they do not replace), or, when
the plan inserts instances, the assembly (instances under their final transforms plus the existing
assembly parts). Interference is the volume of the common of every pair of solids, with a
0.001 mm^3 floor so touching faces do not count."""

from __future__ import annotations

from typing import Any

from solus_contracts.design import models as m

from solus_api.design import occ_geom as g
from solus_api.design.occ_state import BuildState
from solus_api.design.types import Vec3

MAX_PAIRS_LISTED = 20
#: Work bounds on an untrusted export (2000 solids would be about two million pairs): at most this
#: many box tests and this many boolean commons; past either, interference is `truncated`.
MAX_BOX_TESTS = 200_000
MAX_COMMON_CHECKS = 256
INTERFERENCE_MIN_MM3 = 1.0e-3
_BOX_SLACK_MM = 1.0e-6
_DECIMALS = 6
_ZERO: Vec3 = (0.0, 0.0, 0.0)


def _round(values: Vec3) -> list[float]:
    return [round(float(v), _DECIMALS) + 0.0 for v in values]


def _scene(state: BuildState) -> list[tuple[str, Any]]:
    """`(name, solid)` for every solid the metrics cover."""
    if state.instances:
        solids = [(i.name, i.shape) for i in state.instances.values()]
        return [*solids, *((n, s) for n, shapes in state.assembly.items() for s in shapes)]
    replaced = set(state.edited.values())
    kept = [(n, s) for n, shapes in state.parts.items() if n not in replaced for s in shapes]
    bodies = [(name, state.tips[b]) for b, name in _bodies(state).items() if b in state.tips]
    return [*kept, *bodies]


def _bodies(state: BuildState) -> dict[str, str]:
    """Body op id -> display name, in plan order."""
    return {op.id: op.name for op in state.plan.ops if isinstance(op, m.Body)}


def _box(shapes: list[Any]) -> dict[str, list[float]]:
    if not shapes:
        return {"min": [0.0] * 3, "max": [0.0] * 3, "size": [0.0] * 3}
    boxes = [g.bbox(s) for s in shapes]
    low = tuple(min(b[0][i] for b in boxes) for i in range(3))
    high = tuple(max(b[1][i] for b in boxes) for i in range(3))
    size = tuple(h - lo for lo, h in zip(low, high, strict=True))
    return {"min": _round(low), "max": _round(high), "size": _round(size)}  # type: ignore[arg-type]


def _body_entry(state: BuildState, body_id: str, name: str) -> dict[str, Any]:
    shape = state.tips.get(body_id)
    low, high = g.bbox(shape) if shape is not None else (_ZERO, _ZERO)
    return {
        "id": body_id,
        "name": name,
        "volume_mm3": round(g.volume(shape), _DECIMALS) if shape is not None else 0.0,
        "bbox_mm": {"min": _round(low), "max": _round(high)},
    }


def _boxes_overlap(first: tuple[Vec3, Vec3], second: tuple[Vec3, Vec3]) -> bool:
    (alo, ahi), (blo, bhi) = first, second
    return all(
        alo[i] <= bhi[i] + _BOX_SLACK_MM and blo[i] <= ahi[i] + _BOX_SLACK_MM for i in range(3)
    )


def _interference(scene: list[tuple[str, Any]]) -> dict[str, Any]:
    pairs: list[dict[str, Any]] = []
    count = tests = commons = 0
    boxes = [g.bbox(shape) for _name, shape in scene]
    for index, (first, a) in enumerate(scene):
        for offset, (second, b) in enumerate(scene[index + 1 :], start=index + 1):
            tests += 1
            if tests > MAX_BOX_TESTS or commons >= MAX_COMMON_CHECKS:
                return {"count": count, "pairs": pairs, "truncated": True}
            if not _boxes_overlap(boxes[index], boxes[offset]):
                continue
            commons += 1
            volume = g.common_volume(a, b)
            if volume <= INTERFERENCE_MIN_MM3:
                continue
            count += 1
            if len(pairs) < MAX_PAIRS_LISTED:
                pairs.append({"a": first, "b": second, "volume_mm3": round(volume, _DECIMALS)})
    return {"count": count, "pairs": pairs}


def metrics(state: BuildState) -> dict[str, Any]:
    """bbox, volume, bodies, sketches (`dof: None`) and interference of the preview as built."""
    scene = _scene(state)
    return {
        "bbox_mm": _box([shape for _name, shape in scene]),
        "volume_mm3": round(sum(g.volume(shape) for _name, shape in scene), _DECIMALS),
        "bodies": [_body_entry(state, b, name) for b, name in _bodies(state).items()],
        "sketches": list(state.sketch_metrics),
        "interference": _interference(scene),
    }
