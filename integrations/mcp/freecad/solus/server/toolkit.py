"""The shape every tool shares: a spec with a JSON schema, a `parse` step and a `run` step.

The framework calls `parse(args)`, then `args.finish()` (unknown fields refused), and only then
`run`, so no tool can act on arguments it did not fully validate.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from mcp import types

from .arguments import DOC_NAME, MAX_NAME, Args
from .client import AddonClient
from .confinement import Workspace

Parsed = dict[str, Any]


@dataclass(frozen=True)
class ToolContext:
    client: AddonClient
    workspace: Workspace


@dataclass(frozen=True)
class ToolOutput:
    """A JSON object result plus extra content blocks (the image of `get_view`)."""

    structured: dict[str, Any]
    extra: tuple[types.ImageContent, ...] = ()


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    properties: dict[str, Any]
    required: tuple[str, ...]
    parse: Callable[[Args], Parsed]
    run: Callable[[ToolContext, Parsed], ToolOutput]
    schema_extra: dict[str, Any] = field(default_factory=dict)

    def input_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": self.properties,
            "required": list(self.required),
            "additionalProperties": False,
            **self.schema_extra,
        }

    def to_tool(self) -> types.Tool:
        return types.Tool(
            name=self.name, description=self.description, inputSchema=self.input_schema()
        )


DOC_SCHEMA: dict[str, Any] = {"type": "string", "pattern": DOC_NAME.pattern}
NAME_SCHEMA: dict[str, Any] = {"type": "string", "minLength": 1, "maxLength": MAX_NAME}
FINGERPRINT_SCHEMA: dict[str, Any] = {
    "type": "string",
    "description": "Four 16-hex chunks joined by ':' (from list_documents or inspect_document).",
}
PATH_SCHEMA: dict[str, Any] = {
    "type": "string",
    "maxLength": 512,
    "description": "Workspace-relative path, no leading slash, no '..'.",
}


def names_schema(low: int, high: int, *, unique: bool = False) -> dict[str, Any]:
    return {
        "type": "array",
        "items": NAME_SCHEMA,
        "minItems": low,
        "maxItems": high,
        "uniqueItems": unique,
    }


def integer_schema(low: int, high: int, default: int) -> dict[str, Any]:
    return {"type": "integer", "minimum": low, "maximum": high, "default": default}


def no_arguments(_args: Args) -> Parsed:
    return {}
