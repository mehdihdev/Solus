"""How a new part fits the existing part it sits on (SOLUSDEV-332 user finding on the SO-101).

Interference alone missed two real mistakes: a plate flush on the wrist whose screw holes met
solid material, and a plate that covered the wrist's own M3 holes without a hole of its own over
them. Here, for each face where a new body sits flush on an existing part (a `Contact`):

- each fastener hole of the body that opens on that face is `aligned` (it lines up with a hole of
  the part), or `blocked` (just past the face along its axis there is solid material);
- each hole of the part that opens on that face is `used` (a body hole lines up with it),
  `covered` (the body sits over it with no hole there) or `free` (beside the body).

Warnings: `enters_part:<body>` (the new body is partly inside an existing part),
`hole_blocked:<body>` and `not_fastened:<body>` (covers the part's holes and uses none) stop a
build (`blocking`); `no_fastener_holes:<body>` (the part offers holes beside it, none used) and
`not_touching:<body>` (sits on no existing part) are told to SOL only. Interference between
parts that already exist is not the new body's misfit and never stops a build.

Pure geometry on plain tuples (stdlib only), so it is unit-tested without FreeCAD; the kernel
finds the contacts and holes and answers point-in-solid questions. Ported unchanged to the API's
local OpenCascade preview (`solus_api.design.occ_fit`).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

Vec = tuple[float, float, float]
InsidePart = Callable[[str, Vec], bool]
InsideBody = Callable[[Vec], bool]

#: How far from the contact face a hole may end and still open on it (mm).
ON_FACE_MM = 0.05
#: How far past the face the material is probed (mm): beyond a chamfer, inside any real wall.
PROBE_MM = 0.3
#: Two holes line up when their axes are this close (mm): a printed M3 clearance has ~0.2 mm play.
ALIGNED_MM = 0.3
_PARALLEL = 0.999
MAX_CONTACTS_LISTED = 6
MAX_HOLES_LISTED = 12
#: A build refuses these: the part cannot be screwed on as designed.
BLOCKING_PREFIXES = ("enters_part:", "hole_blocked:", "not_fastened:")
_DECIMALS = 3


@dataclass(frozen=True)
class Contact:
    """A face of the new body that sits flush on `part`: `normal` is the body's outward normal
    there (pointing into the part), `point` any point of that face's plane."""

    part: str
    point: Vec
    normal: Vec
    area_mm2: float


def blocking(warnings: Sequence[str]) -> list[str]:
    """The warnings a build refuses: the new body's misfits."""
    return [w for w in warnings if w.startswith(BLOCKING_PREFIXES)]


def _sub(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _add(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _scale(a: Sequence[float], k: float) -> Vec:
    return (a[0] * k, a[1] * k, a[2] * k)


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _unit(a: Sequence[float]) -> Vec:
    length = math.sqrt(_dot(a, a))
    return _scale(a, 1.0 / length) if length > 0 else (0.0, 0.0, 0.0)


def _mm(values: Sequence[float]) -> list[float]:
    return [round(float(v), _DECIMALS) + 0.0 for v in values]


def _opening(hole: Mapping[str, Any], contact: Contact) -> Vec | None:
    """Where `hole`'s axis meets the contact face, when the hole opens on that face."""
    axis = _unit(hole["axis"])
    normal = _unit(contact.normal)
    if abs(_dot(axis, normal)) < _PARALLEL:
        return None
    center = hole["center_mm"]
    half = float(hole["depth_mm"]) / 2.0
    ends = (_add(center, _scale(axis, half)), _add(center, _scale(axis, -half)))
    if min(abs(_dot(_sub(end, contact.point), normal)) for end in ends) > ON_FACE_MM:
        return None
    along = _dot(_sub(contact.point, center), normal) / _dot(axis, normal)
    return _add(center, _scale(axis, along))


def _apart(a: Vec, b: Vec, normal: Vec) -> float:
    """Distance between two points on the contact face, across it."""
    offset = _sub(a, b)
    across = _sub(offset, _scale(normal, _dot(offset, normal)))
    return math.sqrt(_dot(across, across))


def _entry(hole: Mapping[str, Any], at: Vec, status: str) -> dict[str, Any]:
    return {
        "center_mm": _mm(at),
        "diameter_mm": hole["diameter_mm"],
        "fits": hole.get("fits"),
        "status": status,
    }


def _judge_contact(
    contact: Contact,
    body_holes: Sequence[Mapping[str, Any]],
    part_holes: Sequence[Mapping[str, Any]],
    inside_part: InsidePart,
    inside_body: InsideBody,
) -> dict[str, Any]:
    normal = _unit(contact.normal)
    theirs = [(h, at) for h in part_holes if (at := _opening(h, contact)) is not None]
    ours = [(h, at) for h in body_holes if (at := _opening(h, contact)) is not None]
    holes = []
    for hole, at in ours:
        matched = any(_apart(at, other, normal) <= ALIGNED_MM for _h, other in theirs)
        blocked = not matched and inside_part(contact.part, _add(at, _scale(normal, PROBE_MM)))
        holes.append(_entry(hole, at, "aligned" if matched else "blocked" if blocked else "open"))
    part_entries = []
    for hole, at in theirs:
        if any(_apart(at, other, normal) <= ALIGNED_MM for _h, other in ours):
            status = "used"
        elif inside_body(_add(at, _scale(normal, -PROBE_MM))):
            status = "covered"
        else:
            status = "free"
        part_entries.append(_entry(hole, at, status))
    part_entries.sort(key=lambda e: (e["status"] != "covered", e["center_mm"]))
    return {
        "part": contact.part,
        "normal": _mm(normal),
        "area_mm2": round(float(contact.area_mm2), _DECIMALS),
        "holes": holes[:MAX_HOLES_LISTED],
        "part_holes": part_entries[:MAX_HOLES_LISTED],
        "_statuses": ({h["status"] for h in holes}, {h["status"] for h in part_entries}),
    }


def _warnings(
    body: str, judged: Sequence[dict[str, Any]], entered: Sequence[str], has_parts: bool
) -> list[str]:
    if entered:
        return [f"enters_part:{body}"]
    if not judged:
        return [f"not_touching:{body}"] if has_parts else []
    ours = set().union(*(j["_statuses"][0] for j in judged))
    theirs = set().union(*(j["_statuses"][1] for j in judged))
    found = []
    if "blocked" in ours:
        found.append(f"hole_blocked:{body}")
    if "aligned" not in ours and "covered" in theirs:
        found.append(f"not_fastened:{body}")
    elif "aligned" not in ours and "blocked" not in ours and "free" in theirs:
        found.append(f"no_fastener_holes:{body}")
    return found


def assess(
    body: str,
    contacts: Sequence[Contact],
    body_holes: Sequence[Mapping[str, Any]],
    part_holes: Mapping[str, Sequence[Mapping[str, Any]]],
    inside_part: InsidePart,
    inside_body: InsideBody,
    *,
    has_parts: bool,
    entered: Sequence[str] = (),
) -> dict[str, Any]:
    """`{body, enters, contacts: [...], warnings: [...]}` for one new body (`body` is its plan op
    id); `entered` names the existing parts it is partly inside."""
    judged = [
        _judge_contact(c, body_holes, part_holes.get(c.part, ()), inside_part, inside_body)
        for c in contacts
    ]
    warnings = _warnings(body, judged, entered, has_parts)
    listed = [{k: v for k, v in j.items() if k != "_statuses"} for j in judged]
    return {
        "body": body,
        "enters": list(entered[:MAX_CONTACTS_LISTED]),
        "contacts": listed[:MAX_CONTACTS_LISTED],
        "warnings": warnings,
    }
