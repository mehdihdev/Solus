"""A part's largest planar faces, in mm, from one body-details read (SOLUSDEV-330).

SOL needs an observed planar face (body id + face id) for `create_circle_sketch`.
Without this it paged `inspect_assembly_geometry` circles ten at a time and spent
whole turns. One bounded read of the Part Studio's body details answers it.
Vendor values are untrusted: non-finite or malformed geometry is skipped.
"""

import math
from typing import Annotated, Any, Final

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from solus_api.connectors.contracts import ConnectorError
from solus_api.connectors.onshape import ONSHAPE_ID_RE, OnshapeConnector
from solus_api.connectors.onshape_cut import FEATURE_ID_RE
from solus_api.connectors.onshape_ops import OnshapeOperation, _element_read

Identity = Annotated[str, Field(pattern=ONSHAPE_ID_RE.pattern, min_length=1)]
_MM_PER_M: Final = 1000.0
_NAME_MAX: Final = 120


class FaceArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    document_id: Identity
    element_id: Identity
    workspace_id: Identity | None = None
    part_id: Identity | None = None
    #: Case-insensitive substring of the part's name.
    part_name: Annotated[str, Field(min_length=1, max_length=_NAME_MAX)] | None = None
    min_area_mm2: Annotated[float, Field(ge=0)] = 0.0
    limit: Annotated[int, Field(ge=1, le=25)] = 8

    @model_validator(mode="after")
    def _at_most_one_selector(self) -> "FaceArgs":
        # Neither is a survey of every part (SOLUSDEV-330 live run: SOL's first move).
        if self.part_id is not None and self.part_name is not None:
            raise ValueError("give at most one of part_id or part_name")
        return self


def _finite(value: Any, scale: float = 1.0) -> float | None:
    """A JSON number (never a bool) that stays finite after scaling, else None.
    A vendor int too large for a float, or one that overflows once converted to
    mm, is malformed geometry and is skipped (code review M1)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        scaled = float(value) * scale
    except OverflowError:
        return None
    return scaled if math.isfinite(scaled) else None


def _vector(value: Any, scale: float = 1.0) -> list[float] | None:
    if not isinstance(value, dict):
        return None
    out = [_finite(value.get(axis), scale) for axis in "xyz"]
    if any(v is None for v in out):
        return None
    return [round(v, 4) for v in out if v is not None]


def _planar(face: Any) -> dict[str, Any] | None:
    # Only deterministic Onshape ids pass: they go straight into create_circle_sketch,
    # and anything else is vendor text, not an id (security review L1).
    if not isinstance(face, dict) or not _deterministic(face.get("id")):
        return None
    surface = face.get("surface")
    if not isinstance(surface, dict) or str(surface.get("type", "")).upper() != "PLANE":
        return None
    area = _finite(face.get("area"), _MM_PER_M**2)
    origin = _vector(surface.get("origin"), _MM_PER_M)
    normal = _vector(surface.get("normal"))
    if area is None or area <= 0 or origin is None or normal is None:
        return None
    raw_box = face.get("box")
    box: dict[str, Any] = raw_box if isinstance(raw_box, dict) else {}
    low = _vector(box.get("minCorner"), _MM_PER_M)
    high = _vector(box.get("maxCorner"), _MM_PER_M)
    return {
        "face_id": face["id"],
        "area_mm2": round(area, 3),
        "origin_mm": origin,
        "normal": normal,
        **({"box_mm": {"min": low, "max": high}} if low and high else {}),
    }


def _deterministic(value: Any) -> bool:
    return isinstance(value, str) and FEATURE_ID_RE.fullmatch(value) is not None


def _name(body: dict[str, Any]) -> str:
    properties = body.get("properties")
    raw = properties.get("name") if isinstance(properties, dict) else None
    text = raw if isinstance(raw, str) else ""
    return "".join(ch for ch in text if ch.isprintable())[:_NAME_MAX]


async def find_planar_faces(
    connector: OnshapeConnector, client: httpx.AsyncClient, raw: dict[str, Any]
) -> dict[str, Any]:
    try:
        args = FaceArgs.model_validate({k: v for k, v in raw.items() if k != "_documents"})
    except ValidationError:
        raise ConnectorError("config_invalid", "Invalid planar-face lookup arguments") from None
    body = await _element_read(
        connector,
        client,
        args.model_dump(exclude_none=True),
        kind="partstudios",
        suffix="/bodydetails",
        what="body details",
        params={"includeGeometricData": "true"},
    )
    bodies = body.get("bodies") if isinstance(body, dict) else None
    if not isinstance(bodies, list):
        raise ConnectorError("api_error", "Onshape returned malformed body details")
    needle = (args.part_name or "").casefold()
    parts = []
    for item in bodies:
        if not isinstance(item, dict) or not _deterministic(item.get("id")):
            continue
        name = _name(item)
        if args.part_id is not None and item["id"] != args.part_id:
            continue
        if args.part_name is not None and needle not in name.casefold():
            continue
        raw_faces = item.get("faces")
        listed = raw_faces if isinstance(raw_faces, list) else []
        faces = [f for f in map(_planar, listed) if f is not None]
        kept = sorted(
            (f for f in faces if f["area_mm2"] >= args.min_area_mm2),
            key=lambda f: f["area_mm2"],
            reverse=True,
        )
        parts.append(
            {
                "part_id": item["id"],
                "name": name,
                "planar_faces_total": len(faces),
                "faces": kept[: args.limit],
            }
        )
    parts.sort(
        key=lambda part: part["faces"][0]["area_mm2"] if part["faces"] else 0.0, reverse=True
    )
    return {"parts": parts[: args.limit]}


FACE_OPERATIONS = (
    OnshapeOperation(
        name="onshape.find_planar_faces",
        description=(
            "List a part's largest flat faces in one read: face_id, area (mm^2), "
            "origin (mm), unit normal and bounding box (mm), largest first. Select the "
            "part by part_id or by a case-insensitive part_name fragment. Use it to pick "
            "the body_id/face_id for create_circle_sketch instead of paging assembly "
            "circles. Omit both selectors to survey every part. Coordinates are Part "
            "Studio coordinates, not assembly ones."
        ),
        params=FaceArgs.model_json_schema(),
        returns={"type": "object"},
        run=find_planar_faces,
        tags=("onshape", "read", "geometry"),
    ),
)
