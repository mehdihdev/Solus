"""The Onshape design tools (SOLUSDEV-331, ADR-047, docs/api/onshape-design.md section 2).

`onshape.inspect_part_studio` reads the workspace microversion (one call), then the Part Studio's
STEP export at that microversion through the connector's export cache (no call on a hit, one
bracketed translation on a miss), and describes every part with the local OpenCascade engine:
volume, bounding box, recognised holes and hex recesses, and the largest planar faces. That is
what SOL reads before it writes a DesignPlan.

Part names come from the customer's CAD and are untrusted (CLAUDE.md section 7): single-line,
control and format characters dropped, bounded. Nothing here is logged but fixed codes.
"""

from __future__ import annotations

import asyncio
import json
import logging
import unicodedata
from typing import TYPE_CHECKING, Any, Final

import httpx

from solus_api.connectors.contracts import ConnectorError
from solus_api.connectors.onshape_ops import OnshapeOperation, validated_id

if TYPE_CHECKING:
    from solus_api.connectors.onshape import OnshapeConnector

logger = logging.getLogger(__name__)

PART_STUDIOS: Final = "partstudios"
ASSEMBLIES: Final = "assemblies"
MAX_INSPECT_CHARS: Final = 16_000
MAX_NAME_CHARS: Final = 64
_ID_PROPERTY: Final = {"type": "string", "minLength": 1, "maxLength": 64}

TARGET_PARAMS: Final[dict[str, Any]] = {
    "document_id": {**_ID_PROPERTY, "description": "Onshape document id (24 hex)."},
    "workspace_id": {**_ID_PROPERTY, "description": "Workspace id (24 hex)."},
    "element_id": {**_ID_PROPERTY, "description": "Part Studio element id (24 hex)."},
}


def clean_name(value: object) -> str:
    """An ingested part name as inert text: one line, no control/format characters, bounded."""
    text = "" if value is None else str(value)
    kept = "".join(
        " " if ch in "\n\r\t" else ch for ch in text if unicodedata.category(ch)[0] != "C"
    )
    return " ".join(kept.split())[:MAX_NAME_CHARS]


async def current_microversion(
    connector: OnshapeConnector, client: httpx.AsyncClient, document_id: str, workspace_id: str
) -> str:
    return await connector._current_microversion(client, document_id, workspace_id)


async def element_step(
    connector: OnshapeConnector,
    client: httpx.AsyncClient,
    ids: tuple[str, str, str],
    *,
    collection: str,
    microversion: str,
) -> str:
    """The element's STEP text at `microversion` ("" for an empty element)."""
    document_id, workspace_id, element_id = ids
    text = await connector.design_export(
        client,
        document_id=document_id,
        workspace_id=workspace_id,
        element_id=element_id,
        collection=collection,
        microversion=microversion,
    )
    return text or ""


def _describe(step_text: str) -> list[dict[str, Any]]:
    from solus_api.design.occ_inspect import inspect_parts
    from solus_api.design.occ_step import StepError

    if not step_text:
        return []
    try:
        parts = inspect_parts(step_text)
    except StepError as exc:
        logger.info("design export unreadable: %s", exc)
        raise ConnectorError(
            "export_unavailable", "The Part Studio export could not be read."
        ) from exc
    return [{**part, "name": clean_name(part.get("name"))} for part in parts]


def _bounded(microversion: str, parts: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {"microversion": microversion, "previewed_locally": True, "parts": []}
    for part in parts:
        candidate = {**out, "parts": [*out["parts"], part]}
        if len(json.dumps({**candidate, "truncated": True})) > MAX_INSPECT_CHARS:
            return {**out, "truncated": True}
        out = candidate
    return out


async def _inspect(
    connector: OnshapeConnector, client: httpx.AsyncClient, args: dict[str, Any]
) -> dict[str, Any]:
    ids = (
        validated_id(args, "document_id"),
        validated_id(args, "workspace_id"),
        validated_id(args, "element_id"),
    )
    microversion = await current_microversion(connector, client, ids[0], ids[1])
    step_text = await element_step(
        connector, client, ids, collection=PART_STUDIOS, microversion=microversion
    )
    parts = await asyncio.to_thread(_describe, step_text)
    return _bounded(microversion, parts)


INSPECT_PART_STUDIO: Final = OnshapeOperation(
    name="onshape.inspect_part_studio",
    description=(
        "Describe every part of one Part Studio from its STEP export, measured locally (no "
        "Onshape geometry calls): volume, bounding box, holes and hex recesses (diameter, axis, "
        "centre), and the largest planar faces (normal, a point on the face, area). Use it "
        "before writing a DesignPlan for onshape.build_design: face selectors take a normal and "
        "a point from here. Returns the current microversion."
    ),
    params={
        "type": "object",
        "properties": TARGET_PARAMS,
        "required": ["document_id", "workspace_id", "element_id"],
        "additionalProperties": False,
    },
    returns={"type": "object"},
    run=_inspect,
    tags=("read",),
)

DESIGN_OPERATIONS: Final = (INSPECT_PART_STUDIO,)

__all__ = [
    "DESIGN_OPERATIONS",
    "INSPECT_PART_STUDIO",
    "MAX_INSPECT_CHARS",
    "clean_name",
    "current_microversion",
    "element_step",
]
