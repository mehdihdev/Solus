"""The DesignPlan schema as build_design's `plan` input, with every `$ref` inlined.

The API refuses a tool schema that carries a `$ref` (it would explode at validation time) and
caps a schema at 64 KB, so the fork advertises the inlined form of `ops/plan_schema.json`, the
one source of truth. Without it SOL saw `plan: object` and invented a format (SOLUSDEV-331).
"""

from __future__ import annotations

import copy
import functools
import json
from pathlib import Path
from typing import Any, Final

from solus_contracts import design

_SCHEMA_PATH: Final = Path(design.__file__).resolve().parent / "plan_schema.json"
_DROPPED_KEYS: Final = ("$schema", "$id", "$defs")
_MAX_DEPTH: Final = 32


def _inline(node: Any, defs: dict[str, Any], depth: int = 0) -> Any:
    if depth > _MAX_DEPTH:
        raise ValueError("plan schema nests too deeply to inline")
    if isinstance(node, list):
        return [_inline(item, defs, depth + 1) for item in node]
    if not isinstance(node, dict):
        return node
    out = {k: _inline(v, defs, depth + 1) for k, v in node.items() if k != "$ref"}
    if "$ref" in node:
        target = _inline(defs[str(node["$ref"]).rsplit("/", 1)[-1]], defs, depth + 1)
        out = {**target, **out}
    return out


@functools.cache
def _inlined() -> dict[str, Any]:
    raw = json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))
    defs = raw.get("$defs", {})
    schema = _inline({k: v for k, v in raw.items() if k not in _DROPPED_KEYS}, defs)
    if not isinstance(schema, dict):
        raise ValueError("plan schema is not an object")
    return schema


def inline_plan_schema() -> dict[str, Any]:
    """A fresh copy of the inlined DesignPlan schema."""
    return copy.deepcopy(_inlined())
