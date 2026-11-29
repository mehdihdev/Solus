"""onshape.check_clearance — does one assembled part clear its neighbours at this pose?

Each part's Part Studio bounding box is mapped through its instance's assembly pose,
and the resulting world-axis boxes are compared. A box around a posed box is never
smaller than the part, so a gap between boxes is a real gap ("clear", certain), while
intersecting boxes are only possible contact ("boxes_overlap", not proven).

Root part instances in the default configuration only (the same rule as
`inspect_assembly_geometry`). One assembly read plus one bounds read per distinct
part, at the revision the assembly pins — never a whole Part Studio's geometry.
"""

from __future__ import annotations

import math
import re
from itertools import product
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from solus_api.connectors.contracts import ConnectorError
from solus_api.connectors.onshape import ONSHAPE_ID_RE, OnshapeConnector
from solus_api.connectors.onshape_assembly_geometry import (
    _TOPOLOGY,
    InspectionArgs,
    Instance,
    _complete,
    _instances,
)
from solus_api.connectors.onshape_ops import OnshapeOperation, read_element, workspace_for

_MAX_AGAINST = 8
#: A part id must be path-safe to be bounded alone (Onshape ids may hold '+' and '/').
_PATH_SAFE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_INSTANCE = re.compile(_TOPOLOGY)
_METHOD = (
    "Axis-aligned bounding boxes of each part in assembly coordinates at the current pose. "
    "'clear' with gap_mm is certain; 'boxes_overlap' means the boxes intersect: possible "
    "contact, not proven. Motion is not swept."
)


class ClearanceArgs(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    document_id: str = Field(pattern=ONSHAPE_ID_RE.pattern)
    workspace_id: str | None = Field(default=None, pattern=ONSHAPE_ID_RE.pattern)
    element_id: str = Field(pattern=ONSHAPE_ID_RE.pattern, description="The assembly tab.")
    instance_id: str = Field(pattern=_TOPOLOGY, description="The part instance to check.")
    against: list[str] = Field(
        min_length=1,
        max_length=_MAX_AGAINST,
        description="Root part instance ids to check it against.",
    )

    @model_validator(mode="after")
    def distinct(self) -> ClearanceArgs:
        if any(not _INSTANCE.fullmatch(identity) for identity in self.against):
            raise ValueError("Instance ids must be Onshape instance ids")
        if len(set(self.against)) != len(self.against) or self.instance_id in self.against:
            raise ValueError("Each instance is compared once, never with itself")
        return self


def _metres(value: Any) -> float:
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ConnectorError("api_error", "Onshape returned invalid part bounds")
    return float(value)


def _bounds(body: Any) -> tuple[list[float], list[float]]:
    """A Part Studio bounding box in metres, validated field by field."""
    if not isinstance(body, dict):
        raise ConnectorError("api_error", "Onshape returned invalid part bounds")
    low = [_metres(body.get(f"low{axis}")) for axis in "XYZ"]
    high = [_metres(body.get(f"high{axis}")) for axis in "XYZ"]
    if any(lo > hi for lo, hi in zip(low, high, strict=True)):
        raise ConnectorError("api_error", "Onshape returned invalid part bounds")
    return low, high


def _posed_box(
    box: tuple[list[float], list[float]], transform: list[float]
) -> tuple[list[float], list[float]]:
    """The world-axis box (mm) around the eight posed corners of a Part Studio box (m)."""
    corners = [
        [
            sum(transform[row * 4 + col] * point[col] for col in range(3)) + transform[row * 4 + 3]
            for row in range(3)
        ]
        for point in product(*zip(*box, strict=True))
    ]
    return (
        [min(c[i] for c in corners) * 1000 for i in range(3)],
        [max(c[i] for c in corners) * 1000 for i in range(3)],
    )


def _compare(
    a: tuple[list[float], list[float]], b: tuple[list[float], list[float]]
) -> dict[str, Any]:
    gaps = [max(b[0][i] - a[1][i], a[0][i] - b[1][i], 0.0) for i in range(3)]
    if any(gap > 0 for gap in gaps):
        return {
            "verdict": "clear",
            "gap_mm": round(math.sqrt(sum(g * g for g in gaps)), 2),
            "overlap_mm": None,
        }
    overlap = [round(min(a[1][i], b[1][i]) - max(a[0][i], b[0][i]), 2) for i in range(3)]
    return {"verdict": "boxes_overlap", "gap_mm": None, "overlap_mm": overlap}


def _shown(box: tuple[list[float], list[float]]) -> dict[str, list[float]]:
    return {"min": [round(v, 2) for v in box[0]], "max": [round(v, 2) for v in box[1]]}


async def _part_box(
    connector: OnshapeConnector, client: httpx.AsyncClient, instance: Instance
) -> tuple[list[float], list[float]]:
    if not _PATH_SAFE.fullmatch(instance.body):
        raise ConnectorError("config_invalid", "This part's id cannot be bounded on its own")
    path = (
        f"/api/v6/parts/d/{instance.document}/m/{instance.revision}"
        f"/e/{instance.element}/partid/{instance.body}/boundingboxes"
    )
    return _bounds(await connector.get_json(client, path, what="part bounds"))


async def check_clearance(
    connector: OnshapeConnector, client: httpx.AsyncClient, raw: dict[str, Any]
) -> dict[str, Any]:
    try:
        args = ClearanceArgs.model_validate({k: v for k, v in raw.items() if k != "_documents"})
    except ValidationError:
        raise ConnectorError("config_invalid", "Invalid clearance arguments") from None
    workspace = await workspace_for(connector, client, args.model_dump(exclude_none=True))
    payload = await read_element(
        connector,
        client,
        kind="assemblies",
        document_id=args.document_id,
        workspace_id=workspace,
        element_id=args.element_id,
        what="assembly clearance",
    )
    root = _complete(_complete(payload).get("rootAssembly"))
    wanted = [args.instance_id, *args.against]
    selection = InspectionArgs(
        document_id=args.document_id, element_id=args.element_id, instance_ids=wanted
    )
    found, _coverage = _instances(root, selection, raw.get("_documents"))
    if len(found) != len(wanted):
        raise ConnectorError(
            "config_invalid",
            "Only unsuppressed root part instances in the default configuration can be compared",
        )
    by_id = {instance.identity: instance for instance in found}
    part_boxes: dict[tuple[str, str, str, str], tuple[list[float], list[float]]] = {}
    for instance in found:
        key = (*instance.donor, instance.body)
        if key not in part_boxes:
            part_boxes[key] = await _part_box(connector, client, instance)

    def posed(identity: str) -> tuple[list[float], list[float]]:
        instance = by_id[identity]
        return _posed_box(part_boxes[(*instance.donor, instance.body)], instance.transform)

    subject = posed(args.instance_id)
    results = [
        {
            "instance_id": identity,
            "name": by_id[identity].occurrence_name,
            "box": _shown(posed(identity)),
            **_compare(subject, posed(identity)),
        }
        for identity in args.against
    ]
    return {
        "units": "mm",
        "method": _METHOD,
        "subject": {
            "instance_id": args.instance_id,
            "name": by_id[args.instance_id].occurrence_name,
            "box": _shown(subject),
        },
        "results": results,
        "clear_of_all": all(r["verdict"] == "clear" for r in results),
    }


CLEARANCE_OPERATIONS = (
    OnshapeOperation(
        name="onshape.check_clearance",
        description=(
            "Check whether one part instance in a tracked assembly clears up to 8 others at "
            "the assembly's current pose, from each part's bounding box in assembly "
            "coordinates (mm). 'clear' + gap_mm is certain; 'boxes_overlap' is possible "
            "contact, not proven. Root part instances only; motion is not swept. Read only."
        ),
        params=ClearanceArgs.model_json_schema(),
        returns={"type": "object"},
        run=check_clearance,
        tags=("read", "geometry"),
    ),
)
