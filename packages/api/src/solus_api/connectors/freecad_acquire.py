"""The FreeCAD live acquirer and renderer binding (SOLUSDEV-331 T7a).

`freecad.export_document` is not KiCad's `export_netlist`: it takes `{document, format}` (the name
of the document OPEN in FreeCAD, never a path) and returns a binary `.FCStd` (or a bare
`Document.xml`) as the call's one artifact, whose envelope carries `document`, `format`, `path`,
`size_bytes` and `sha256` beside `artifact_ref`. `FreecadExportAcquirer` keeps everything the
shared `BridgeExportAcquirer` guarantees (scope triple, timeout, anti-forgery artifact
consumption, decline-never-raise) and changes only the arguments and the decoding: a zip becomes
base64 text, which is what `FreecadConnector` accepts in `config["export"]`.

`freecad_document_name` is the one place a source's config becomes a FreeCAD document name, shared
by the acquirer and the renderer. A name FreeCAD would not accept (it must match `DocName`,
`^[A-Za-z][A-Za-z0-9_]{0,63}$`) is no name: the caller declines rather than guess.

`RenderingFreecadConnector` declares `Capability.RENDER` with `freecad.get_view` as the drawing
tool (`agent/vision/renderers.py` reads those declarations; it never matches a provider name).
"""

from __future__ import annotations

import base64
import re
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, ClassVar, Final, Self

from pydantic import ValidationError

from solus_api.agent.tools.shapes import ArtifactRef, ToolResult
from solus_api.connectors.contracts import Capability, SyncContext
from solus_api.connectors.freecad import FreecadConnector
from solus_api.connectors.freecad_document import MAX_FCSTD_BYTES
from solus_api.connectors.mcp_acquire import PROJECT_PATH_CONFIG_KEY, BridgeExportAcquirer

DOCUMENT_CONFIG_KEY: Final = "document"
DOC_NAME: Final = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
_ZIP_MAGIC: Final = b"PK\x03\x04"
_NOT_NAME_CHARS: Final = re.compile(r"[^A-Za-z0-9_]")
_PATH_SEPARATORS: Final = re.compile(r"[\\/]")
_FILE_SUFFIX: Final = re.compile(r"\.fcstd$", re.IGNORECASE)

#: `get_view` cameras, by the face a question names (`ViewSpec.side`); anything else is iso.
_CAMERAS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "front": "front",
        "back": "back",
        "left": "left",
        "right": "right",
        "top": "top",
        "bottom": "bottom",
    }
)
VIEW_TOOL: Final = "freecad.get_view"
EXPORT_TOOL: Final = "freecad.export_document"


def freecad_document_name(config: Mapping[str, Any]) -> str | None:
    """The FreeCAD document a source drives: an explicit `document`, else the file name of its
    `project_path` (FreeCAD names a document after its file), else None."""
    explicit = config.get(DOCUMENT_CONFIG_KEY)
    if explicit is not None:
        return explicit if isinstance(explicit, str) and DOC_NAME.fullmatch(explicit) else None
    path = config.get(PROJECT_PATH_CONFIG_KEY)
    if not isinstance(path, str):
        return None
    stem = _FILE_SUFFIX.sub("", _PATH_SEPARATORS.split(path)[-1])
    name = _NOT_NAME_CHARS.sub("_", stem)
    return name if DOC_NAME.fullmatch(name) else None


def view_arguments(document: str, view_kind: str, side: str | None) -> dict[str, Any]:
    """`get_view`'s arguments: the named camera for a face, isometric for everything else."""
    camera = _CAMERAS.get(side or "") if view_kind == "face" else None
    return {"document": document, "view": camera or "isometric"}


class FreecadExportAcquirer(BridgeExportAcquirer):
    """`BridgeExportAcquirer` speaking `freecad.export_document`'s protocol."""

    @classmethod
    def rebind(cls, acquirer: BridgeExportAcquirer) -> Self:
        """`acquirer`'s scope with the FreeCAD protocol (the registry factory's plain acquirer)."""
        return acquirer._rebound(cls)  # noqa: SLF001 - the sibling class owns this seam

    def _arguments(self, ctx: SyncContext) -> dict[str, Any] | None:
        document = freecad_document_name(ctx.config)
        if document is None:
            self._decline("no usable FreeCAD document name configured")
            return None
        # No `path`: the file comes back as the call's artifact, never written to the workspace.
        return {"document": document, "format": "fcstd"}

    async def _extract_export(self, result: ToolResult) -> str | None:
        value = result.value
        if not isinstance(value, dict) or value.get("artifact_path") is not None:
            self._decline("tool result value has an unexpected shape")
            return None
        try:
            ref = ArtifactRef.model_validate(value.get("artifact_ref"))
        except ValidationError:
            self._decline("tool result carries no usable artifact reference")
            return None
        return await self._consume_artifact_ref(ref, tool_call_id=result.call_id)

    def _decode(self, data: bytes) -> str | None:
        if data.startswith(_ZIP_MAGIC):
            if len(data) > MAX_FCSTD_BYTES:
                self._decline("artifact exceeds the FCStd size bound")
                return None
            return base64.b64encode(data).decode("ascii")
        if data.lstrip().startswith(b"<"):
            return super()._decode(data)
        self._decline("artifact is neither an FCStd archive nor Document.xml")
        return None


class RenderingFreecadConnector(FreecadConnector):
    """`FreecadConnector` that SOL's `render_view` may draw through the user's own FreeCAD."""

    capabilities: ClassVar[frozenset[Capability]] = frozenset(
        {*FreecadConnector.capabilities, Capability.RENDER}
    )
    #: Every look at a FreeCAD document is the same companion tool; the camera comes from the
    #: view (`view_arguments`). Each name is flagged `returns_image` in the fork's allowlist.
    render_tools: ClassVar[Mapping[str, str]] = MappingProxyType(
        {kind: VIEW_TOOL for kind in ("sheet", "iso", "bounds", "face")}
    )

    @staticmethod
    def render_arguments(
        config: Mapping[str, Any], view_kind: str, side: str | None
    ) -> dict[str, Any] | None:
        """The companion call that draws this view of this source, or None (no document name)."""
        document = freecad_document_name(config)
        return None if document is None else view_arguments(document, view_kind, side)
