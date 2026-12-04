"""`onshape.add_feature`: almost any Part Studio feature, typed by the LIVE spec (SOLUSDEV-330).

Every value is validated against the feature spec of THIS document. Plain values
(quantity, enum, boolean, string) are posted in the shapes the live-verified cut,
new-body and sketch writes use. A geometry parameter takes a reference: face and
edge selectors resolved against live body details (deterministic ids are never
model arguments, and an ambiguous selector is refused), parts by id or unique name,
a sketch's regions, a default plane, or a list of existing feature ids.

The preview shows every resolved value and the source microversion. The write
re-resolves everything, must match the approved rows exactly, posts once with skew
rejected, and reads back. A feature that does not regenerate is REPORTED, never
deleted: SOL fixes it with update_feature or removes it with suppress_feature.
"""

import hashlib
import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Annotated, Any, Final

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from solus_api.connectors.contracts import ConnectorError
from solus_api.connectors.onshape import ONSHAPE_ID_RE, OnshapeConnector, element_base_path
from solus_api.connectors.onshape_confirmation import require_matching_preview, stable_spec
from solus_api.connectors.onshape_cut import FEATURE_ID_RE, Identity, _features, _healthy
from solus_api.connectors.onshape_ops import (
    OnshapeOperation,
    _parameter_specs_by_id,
    _read_messages,
    workspace_for,
)
from solus_api.connectors.onshape_refs import _Candidate, _candidates, _narrow, _selector
from solus_api.connectors.onshape_sketch import _microversion

ParameterId = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,63}$")]

#: Onshape's default planes are not bodies, so no selector finds them.
#: NOT YET LIVE-VERIFIED: the orchestrator confirms these ids on a real Part Studio.
DEFAULT_PLANES: Final[dict[str, str]] = {"Top": "JDC", "Front": "JCC", "Right": "JEC"}

_LENGTH_UNITS: Final = frozenset({"mm", "cm", "m", "in", "ft"})
_ANGLE_UNITS: Final = frozenset({"deg", "rad"})
#: A number and an optional allowlisted unit. No exponent, operator or variable,
#: so nothing but a literal ever reaches Onshape's expression evaluator.
_QUANTITY_RE: Final = re.compile(
    r"(-?(?:\d{1,9}(?:\.\d{1,9})?|\.\d{1,9}))(?: ?(mm|cm|m|in|ft|deg|rad))?"
)
_INTEGER_RE: Final = re.compile(r"-?\d{1,9}")
_SELECTOR_KEYS: Final = frozenset(
    {"entity", "surface", "geometry", "body", "largest", "smallest", "nearest_to", "nearest_to_mm"}
)
_TYPE_NAME_RE: Final = re.compile(r"[A-Za-z_]{1,40}")
_REFERENCE_KINDS: Final = ("faces", "edges", "parts", "sketch_regions", "plane")
_MAX_PICKS: Final = 25
_STRING_CAP: Final = 256
_STATUS_CAP: Final = 200
_NAME_SHOWN: Final = 80
_ROW_CAP: Final = 400
_MAX_ROWS: Final = 200
_PART_NAME_CAP: Final = 120
#: dict -> reference -> list -> selector -> point: the deepest legitimate value.
_MAX_DEPTH: Final = 5

#: Feature types that delete or replace bodies or faces. Their whole effect is the
#: removal, which a parameter card cannot convey safely, so add_feature never
#: creates them; the person does that in Onshape.
DESTRUCTIVE_FEATURE_TYPES: Final = frozenset(
    {"deleteBodies", "deleteFace", "deletePart", "replaceFace"}
)
#: Enum values whose boolean removes material from existing bodies.
#: Standard features whose whole job is to change the parts they are applied to.
_MODIFYING_TYPES: Final = frozenset({"chamfer", "draft", "fillet", "shell", "splitPart"})
#: Enum values that merge the new geometry into existing parts in some way.
_MERGING: Final = frozenset({"ADD", "REMOVE", "SUBTRACT", "INTERSECT", "UNION"})
#: Bounds checked before any I/O: each body-scoped selector costs a body-details read.
_MAX_TOTAL_PICKS: Final = 50
_MAX_BODIES: Final = 8
_REMOVING: Final[dict[str, str]] = {
    "REMOVE": "REMOVES material from",
    "SUBTRACT": "REMOVES material from",
    "INTERSECT": "INTERSECT: keeps only the overlap, REMOVING the rest of",
}


class AddFeatureArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    document_id: Identity
    workspace_id: Identity | None = None
    element_id: Identity
    feature_type: Annotated[
        str,
        Field(
            pattern=r"^[A-Za-z][A-Za-z0-9_]{0,63}$",
            description="featureType from onshape.get_feature_specs.",
        ),
    ]
    name: Annotated[str, Field(min_length=1, max_length=120, description="New feature's name.")]
    parameters: Annotated[
        dict[ParameterId, Any],
        Field(
            max_length=40,
            description="parameterId -> value, typed by the feature's spec. Omitted = default.",
        ),
    ] = {}


def _bad(parameter_id: str, why: str) -> ConnectorError:
    return ConnectorError("config_invalid", f"parameter '{parameter_id}' {why}")


def _clean(value: Any, cap: int = _NAME_SHOWN) -> str:
    """Vendor text for a card or a result: printable and bounded, whatever it holds."""
    text = "".join(ch if ch.isprintable() else " " for ch in str(value or ""))
    return " ".join(text.split())[:cap]


def _too_deep(value: Any, limit: int) -> bool:
    """Iterative, with an early cutoff: a hostile nesting can never recurse."""
    stack = [(value, 0)]
    while stack:
        item, depth = stack.pop()
        if isinstance(item, dict | list):
            if depth >= limit:
                return True
            children = item.values() if isinstance(item, dict) else item
            stack.extend((child, depth + 1) for child in children)
    return False


def _budget(parameters: dict[str, Any]) -> None:
    """Bound picks and body-details reads before anything is fetched."""
    picks = 0
    bodies: set[str] = set()
    for value in parameters.values():
        lists = value.values() if isinstance(value, dict) else [value]
        for items in lists:
            if not isinstance(items, list):
                continue
            picks += len(items)
            bodies.update(
                item["body"]
                for item in items
                if isinstance(item, dict) and isinstance(item.get("body"), str)
            )
    if picks > _MAX_TOTAL_PICKS:
        raise ConnectorError(
            "config_invalid", f"add_feature takes at most {_MAX_TOTAL_PICKS} picks in all"
        )
    if len(bodies) > _MAX_BODIES:
        raise ConnectorError(
            "config_invalid", f"selectors may name at most {_MAX_BODIES} different bodies"
        )


def _mm(value: float) -> str:
    return f"{round(value * 1000, 6):g}"


def _unverified() -> ConnectorError:
    return ConnectorError(
        "mutation_unverified",
        "The feature may have been added, but the result could not be verified. "
        "Inspect the Onshape feature tree before retrying.",
    )


# ------------------------------------------------------------ plain values


def _quantity(spec: dict[str, Any], pid: str, value: Any) -> tuple[dict[str, Any], list[str]]:
    if not isinstance(value, str):
        raise _bad(pid, "is a quantity: pass a string such as '10 mm', '30 deg' or '4'")
    kind = spec.get("quantityType")
    match = _QUANTITY_RE.fullmatch(value.strip())
    unit = match.group(2) if match else None
    valid = {
        "LENGTH": unit in _LENGTH_UNITS,
        "ANGLE": unit in _ANGLE_UNITS,
        "REAL": match is not None and unit is None,
        "INTEGER": _INTEGER_RE.fullmatch(value.strip()) is not None,
    }
    if kind not in valid:
        raise _bad(pid, f"has quantity type {_clean(kind, 40)!r}, which add_feature cannot set")
    if match is None or not valid[kind]:
        hint = {"LENGTH": "'10 mm'", "ANGLE": "'30 deg'", "REAL": "'2.5'", "INTEGER": "'4'"}[kind]
        raise _bad(pid, f"must be a {kind.lower()} literal such as {hint}")
    expression = value.strip()
    payload = {"btType": "BTMParameterQuantity-147", "parameterId": pid, "expression": expression}
    return payload, [expression]


def _enum(spec: dict[str, Any], pid: str, value: Any) -> tuple[dict[str, Any], list[str]]:
    options, enum_name = spec.get("options"), spec.get("enumName")
    namespace = spec.get("namespace", "")
    if (
        not isinstance(options, list)
        or not all(isinstance(option, str) for option in options)
        or not isinstance(enum_name, str)
        or not isinstance(namespace, str)
    ):
        raise ConnectorError("api_error", f"Onshape returned a malformed enum spec for '{pid}'")
    if not isinstance(value, str) or value not in options:
        shown = ", ".join(_clean(option, 40) for option in options[:20])
        raise _bad(pid, f"must be one of: {shown}")
    payload = {
        "btType": "BTMParameterEnum-145",
        "parameterId": pid,
        "enumName": enum_name,
        "namespace": namespace,
        "value": value,
    }
    return payload, [value]


def _boolean(_spec: dict[str, Any], pid: str, value: Any) -> tuple[dict[str, Any], list[str]]:
    if not isinstance(value, bool):
        raise _bad(pid, "must be true or false")
    payload = {"btType": "BTMParameterBoolean-144", "parameterId": pid, "value": value}
    return payload, [str(value).lower()]


def _string(_spec: dict[str, Any], pid: str, value: Any) -> tuple[dict[str, Any], list[str]]:
    if not isinstance(value, str) or len(value) > _STRING_CAP or not value.isprintable():
        raise _bad(pid, f"must be printable text of at most {_STRING_CAP} characters")
    return {"btType": "BTMParameterString-149", "parameterId": pid, "value": value}, [repr(value)]


# ------------------------------------------------------------ the live model


@dataclass
class _Model:
    """One observation of the Part Studio that every reference resolves against."""

    connector: OnshapeConnector
    client: httpx.AsyncClient
    args: AddFeatureArgs
    workspace: str
    base: str
    tree: dict[str, Any]
    features: dict[str, dict[str, Any]]
    parts: list[dict[str, Any]]
    bodies: dict[str, Any] = field(default_factory=dict)

    @property
    def parts_path(self) -> str:
        return element_base_path(
            "parts", self.args.document_id, self.workspace, self.args.element_id
        )

    async def bodies_for(self, body: str | None) -> Any:
        """Body details, studio-wide or for one part, at the tree's microversion."""
        key = body or ""
        if key not in self.bodies:
            if body:
                read = await self.connector.get_json(
                    self.client, f"{self.parts_path}/partid/{body}/bodydetails", what="body details"
                )
            else:
                read = await self.connector.get_json(
                    self.client,
                    f"{self.base}/bodydetails",
                    what="body details",
                    params={"includeGeometricData": "true"},
                )
            if not isinstance(read, dict):
                raise ConnectorError("api_error", "Onshape returned malformed body details")
            seen = _microversion(read)
            if seen is None:
                raise ConnectorError(
                    "api_error", "Onshape's body details do not say which model state they show"
                )
            if seen != self.tree["sourceMicroversion"]:
                raise ConnectorError(
                    "stale_state", "The model changed while it was being read; preview again."
                )
            self.bodies[key] = read.get("bodies")
        return self.bodies[key]


# ------------------------------------------------------------ references


def _query(entity_id: str) -> dict[str, Any]:
    return {"btType": "BTMIndividualQuery-138", "deterministicIds": [entity_id]}


def _selector_for(pid: str, raw: Any, kind: str) -> dict[str, Any]:
    if not isinstance(raw, dict) or set(raw) - _SELECTOR_KEYS:
        raise _bad(
            pid,
            "takes selector objects (entity, surface, geometry, body, largest, smallest, "
            "nearest_to in m or nearest_to_mm) — never an id",
        )
    selector = {"entity": kind, **raw}
    if selector["entity"] != kind:
        raise _bad(pid, f"lists {kind}s, so its selectors cannot name a {selector['entity']}")
    for key in ("surface", "geometry"):
        if key in selector and (
            not isinstance(selector[key], str) or not _TYPE_NAME_RE.fullmatch(selector[key])
        ):
            raise _bad(pid, f"has an invalid selector {key}")
    if "body" in selector and (
        not isinstance(selector["body"], str) or not ONSHAPE_ID_RE.fullmatch(selector["body"])
    ):
        raise _bad(pid, "has an invalid selector body id")
    for key in ("largest", "smallest"):
        if key in selector and not isinstance(selector[key], bool):
            raise _bad(pid, f"selector {key} must be true or false")
    return _selector({"selector": _located(pid, selector)})


def _located(pid: str, selector: dict[str, Any]) -> dict[str, Any]:
    """`nearest_to` (m, the selector machinery's unit) or `nearest_to_mm`, as metres."""
    if "nearest_to" in selector and "nearest_to_mm" in selector:
        raise _bad(pid, "selector takes nearest_to or nearest_to_mm, not both")
    located = dict(selector)
    for key, scale in (("nearest_to", 1.0), ("nearest_to_mm", 0.001)):
        if key not in located:
            continue
        point = located.pop(key)
        if (
            not isinstance(point, list)
            or len(point) != 3
            or any(
                isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v)
                for v in point
            )
        ):
            raise _bad(pid, f"selector {key} must be [x, y, z]")
        located["nearest_to"] = [float(v) * scale for v in point]
    return located


async def _entities(model: _Model, pid: str, raw: Any, kind: str) -> list[tuple[str, str]]:
    if not isinstance(raw, list) or not raw or len(raw) > _MAX_PICKS:
        raise _bad(pid, f"needs a list of 1 to {_MAX_PICKS} selectors")
    picked: list[tuple[str, str]] = []
    for item in raw:
        selector = _selector_for(pid, item, kind)
        found = _narrow(
            _candidates(await model.bodies_for(selector.get("body")), selector), selector
        )
        if not found:
            raise ConnectorError("not_found", f"no {kind} matches a selector for '{pid}'")
        if len(found) > 1:
            listed = "; ".join(_clean(c.describe(), 120) for c in found[:8])
            raise _bad(
                pid,
                f"has a selector matching {len(found)} {kind}s — narrow it (nearest_to, "
                f"largest, surface or body). Candidates: {listed}",
            )
        picked.append((found[0].entity_id, _described(found[0])))
    return picked


def _described(candidate: _Candidate) -> str:
    if not ONSHAPE_ID_RE.fullmatch(candidate.entity_id):
        raise ConnectorError("api_error", "Onshape returned a malformed geometry id")
    parts = [f"{candidate.kind}: {_clean(candidate.geometry_type, 40)}"]
    if candidate.size is not None:
        if candidate.kind == "face":
            parts.append(f"{round(candidate.size * 1e6, 6):g} mm²")
        else:
            parts.append(f"{_mm(candidate.size)} mm")
    if candidate.origin is not None:
        parts.append("at (" + ", ".join(_mm(v) for v in candidate.origin) + ") mm")
    return ", ".join(parts) + f", id {candidate.entity_id}"


def _parts(model: _Model, pid: str, raw: Any) -> list[tuple[str, str]]:
    if not isinstance(raw, list) or not raw or len(raw) > _MAX_PICKS:
        raise _bad(pid, f"needs a list of 1 to {_MAX_PICKS} part ids or {{'name': ...}}")
    picked: list[tuple[str, str]] = []
    for item in raw:
        if isinstance(item, str) and ONSHAPE_ID_RE.fullmatch(item):
            found = [part for part in model.parts if part["partId"] == item]
        elif (
            isinstance(item, dict)
            and set(item) == {"name"}
            and isinstance(item["name"], str)
            and 0 < len(item["name"]) <= _PART_NAME_CAP
        ):
            found = [part for part in model.parts if part.get("name") == item["name"]]
        else:
            raise _bad(pid, "takes part ids or {'name': ...} objects")
        if not found:
            raise ConnectorError("not_found", f"no part matches an entry of '{pid}'")
        if len(found) > 1:
            raise _bad(pid, "names a part that more than one part shares — use its part id")
        part = found[0]
        name = _clean(part.get("name"), _ROW_CAP)
        picked.append((part["partId"], f"part: {name} / {part['partId']}"))
    return picked


def _sketch_regions(model: _Model, pid: str, raw: Any) -> tuple[list[dict[str, Any]], list[str]]:
    if not isinstance(raw, str) or not FEATURE_ID_RE.fullmatch(raw):
        raise _bad(pid, "sketch_regions takes one sketch feature id")
    sketch = model.features.get(raw)
    if sketch is None:
        raise ConnectorError("not_found", f"no feature '{raw}' in this part studio")
    if sketch.get("featureType") != "newSketch" or not _healthy(model.tree, sketch):
        raise _bad(pid, f"sketch_regions needs a healthy sketch, and '{raw}' is not one")
    # filterInnerLoops: a region inside another loop (a bolt or lens hole in a plate) is
    # left out, as Onshape does when the sketch itself is picked — so it stays a hole.
    query = {
        "btType": "BTMIndividualSketchRegionQuery-140",
        "featureId": raw,
        "filterInnerLoops": True,
    }
    name = _clean(sketch.get("name"), _ROW_CAP)
    return [query], [f"regions of sketch {name} / {raw} (inner loops stay open as holes)"]


async def _reference(
    model: _Model, spec: dict[str, Any], pid: str, value: Any
) -> tuple[dict[str, Any], list[str]]:
    if not isinstance(value, dict) or len(value) != 1 or next(iter(value)) not in _REFERENCE_KINDS:
        raise _bad(pid, f"points at geometry: pass exactly one of {', '.join(_REFERENCE_KINDS)}")
    kind, raw = next(iter(value.items()))
    if kind == "sketch_regions":
        queries, shown = _sketch_regions(model, pid, raw)
    else:
        if kind == "plane":
            if raw not in DEFAULT_PLANES:
                raise _bad(pid, "plane must be Top, Front or Right")
            picked = [
                (DEFAULT_PLANES[raw], f"plane: {raw} (default plane, id {DEFAULT_PLANES[raw]})")
            ]
        elif kind == "parts":
            picked = _parts(model, pid, raw)
        else:
            picked = await _entities(model, pid, raw, kind[:-1])
        ids = [entity for entity, _ in picked]
        if len(set(ids)) != len(ids):
            raise _bad(pid, "picks the same entity more than once")
        queries, shown = [_query(entity) for entity in ids], [text for _, text in picked]
    limit = spec.get("maxNumberOfPicks")
    if isinstance(limit, int) and not isinstance(limit, bool) and 0 < limit < len(queries):
        raise _bad(pid, f"accepts at most {limit} pick(s)")
    payload = {"btType": "BTMParameterQueryList-148", "parameterId": pid, "queries": queries}
    return payload, shown


def _feature_list(
    model: _Model, spec: dict[str, Any], pid: str, value: Any
) -> tuple[dict[str, Any], list[str]]:
    template = spec.get("defaultValue")
    lists = (
        [k for k, v in template.items() if isinstance(v, list)]
        if isinstance(template, dict)
        else []
    )
    others = set(template or {}) - {"btType", "parameterId", "nodeId", *lists}
    if len(lists) != 1 or others or not isinstance((template or {}).get("btType"), str):
        raise _bad(pid, "has a feature-list shape this document does not make unambiguous")
    if (
        not isinstance(value, list)
        or not value
        or len(value) > _MAX_PICKS
        or not all(isinstance(v, str) and FEATURE_ID_RE.fullmatch(v) for v in value)
        or len(set(value)) != len(value)
    ):
        raise _bad(pid, f"takes a list of 1 to {_MAX_PICKS} distinct feature ids")
    missing = [v for v in value if v not in model.features]
    if missing:
        raise ConnectorError("not_found", f"'{pid}' names features not in this part studio")
    assert isinstance(template, dict)
    payload = {"btType": template["btType"], "parameterId": pid, lists[0]: list(value)}
    shown = [f"{_clean(model.features[v].get('name'), _ROW_CAP)} / {v}" for v in value]
    return payload, shown


_PLAIN: Final[dict[str, Callable[[dict[str, Any], str, Any], tuple[dict[str, Any], list[str]]]]] = {
    "BTParameterSpecQuantity": _quantity,
    "BTParameterSpecEnum": _enum,
    "BTParameterSpecBoolean": _boolean,
    "BTParameterSpecString": _string,
}


async def _value(
    model: _Model, spec: dict[str, Any], pid: str, value: Any
) -> tuple[dict[str, Any], list[str]]:
    kind = str(spec.get("btType", "")).split("-")[0]
    if kind in _PLAIN:
        return _PLAIN[kind](spec, pid, value)
    if kind == "BTParameterSpecQuery":
        return await _reference(model, spec, pid, value)
    if kind == "BTParameterSpecFeatureList":
        return _feature_list(model, spec, pid, value)
    raise _bad(pid, f"is a {_clean(kind, 60) or 'untyped'} parameter, which add_feature cannot set")


# ------------------------------------------------------------ the card


def _standard_spec(specs: Any, feature_type: str) -> dict[str, Any]:
    """The ONE standard-library spec for this type; custom features are refused."""
    if feature_type in DESTRUCTIVE_FEATURE_TYPES:
        raise ConnectorError(
            "config_invalid",
            f"'{feature_type}' deletes or replaces geometry; add_feature never creates it",
        )
    rows = _read_messages(specs.get("featureSpecs") if isinstance(specs, dict) else None)
    matches = [row for row in rows if row.get("featureType") == feature_type]
    if not matches:
        raise ConnectorError(
            "config_invalid",
            f"this part studio has no feature type '{feature_type}' — "
            "call onshape.get_feature_specs to see what it accepts",
        )
    if len(matches) != 1:
        raise ConnectorError("api_error", f"Onshape returned several '{feature_type}' specs")
    # A missing namespace is read as the standard library; any other value is a
    # custom (FeatureScript) feature whose behaviour the card cannot describe.
    if matches[0].get("namespace", "") != "":
        raise ConnectorError(
            "config_invalid",
            f"'{feature_type}' is a custom feature; add_feature adds only "
            "Onshape's standard features",
        )
    return matches[0]


def _default(spec: dict[str, Any]) -> Any:
    template = spec.get("defaultValue")
    return template.get("value") if isinstance(template, dict) else None


def _default_text(spec: dict[str, Any]) -> str:
    """The spec's default, human-readable, read from the spec itself."""
    template = spec.get("defaultValue")
    if isinstance(template, dict):
        expression = template.get("expression")
        if isinstance(expression, str):
            return expression
        value = template.get("value")
        if isinstance(value, bool):
            return str(value).lower()
        if isinstance(value, str) and "String" in str(template.get("btType")):
            return repr(value)
        if isinstance(value, str | int | float):
            return str(value)
        collection = _collection_default(template)
        if collection is not None:
            return collection
    for bound in spec.get("ranges") or []:
        if isinstance(bound, dict) and isinstance(bound.get("defaultValue"), int | float):
            return f"{bound['defaultValue']:g} {bound.get('units', '')}".strip()
    return "Onshape's default (not stated in the spec)"


def _collection_default(template: dict[str, Any]) -> str | None:
    """A query or feature-list default, or None when the template is neither."""
    if isinstance(template.get("queries"), list):
        queries = template["queries"]
        if not queries:
            return "no selection"
        return "preset selection: " + "; ".join(_preset(q) for q in queries)
    lists = [v for v in template.values() if isinstance(v, list)]
    if len(lists) == 1:
        return "none" if not lists[0] else ", ".join(str(v) for v in lists[0])
    return None


def _preset(query: Any) -> str:
    """One default query, as precisely as the spec states it."""
    if not isinstance(query, dict):
        return "an unstated selection"
    ids = query.get("deterministicIds")
    if isinstance(ids, list) and ids and all(isinstance(i, str) for i in ids):
        return "ids " + ", ".join(ids)
    if isinstance(query.get("featureId"), str):
        return f"regions of feature {query['featureId']}"
    if isinstance(query.get("queryString"), str):
        return f"query {query['queryString']}"
    return "an unstated selection"


@dataclass
class _Card:
    """Every parameter the feature will use, one row per value or pick."""

    rows: list[tuple[str, str]] = field(default_factory=list)
    scope: list[str] = field(default_factory=list)
    removing: list[tuple[str, str]] = field(default_factory=list)
    merging: list[str] = field(default_factory=list)
    targets: list[str] = field(default_factory=list)
    values: dict[str, Any] = field(default_factory=dict)

    def add(
        self,
        pid: str,
        spec: dict[str, Any],
        shown: list[str],
        *,
        effective: Any,
        reference: str | None = None,
    ) -> None:
        self.values[pid] = effective
        if "Enum" in str(spec.get("btType")) and effective in _MERGING:
            self.merging.append(f"{effective} ({pid})")
        if reference in ("faces", "edges", "parts") and "scope" not in pid.lower():
            self.targets.append(f"{pid} targets existing {reference} ({len(shown)})")
        if len(shown) == 1:
            self.rows.append((f"Parameter {pid}", shown[0]))
        else:
            total = len(shown)
            self.rows.extend(
                (f"Parameter {pid} · pick {i} of {total}", text) for i, text in enumerate(shown, 1)
            )
        if "Enum" in str(spec.get("btType")) and effective in _REMOVING:
            self.removing.append((_REMOVING[effective], f"{pid} = {effective}"))
        if "scope" in pid.lower():
            summary = shown[0] if len(shown) == 1 else f"{len(shown)} picks listed below"
            self.scope.append(f"{pid} = {summary}")

    def _scope(self) -> str:
        picked = [s for s in self.scope if "no selection" not in s and "(default)" not in s]
        chosen = [s for s in picked if not s.lower().startswith("defaultscope")]
        if chosen:
            return "; ".join(chosen)
        if self.values.get("defaultScope") is True:
            return "all parts it touches (defaultScope = true)"
        return "the parts in its scope (" + ("; ".join(self.scope) or "not stated") + ")"

    def modifies(self, feature_type: str) -> list[tuple[str, str]]:
        """Every way this feature changes parts that already exist."""
        reasons: list[str] = []
        if feature_type in _MODIFYING_TYPES:
            reasons.append(f"{feature_type} changes the existing parts it is applied to")
        reasons.extend(self.targets)
        reasons.extend(f"{merge} into {self._scope()}" for merge in self.merging)
        if feature_type == "booleanBodies":
            keep = self.values.get("keepTools")
            reasons.append(
                "tool bodies are kept (keepTools = true)"
                if keep is True
                else "CONSUMES its tool bodies (keepTools = false)"
                if keep is False
                else "may CONSUME its tool bodies (keepTools not stated)"
            )
        if feature_type == "transform" and self.values.get("makeCopy") is not True:
            reasons.append("MOVES existing bodies (makeCopy is not true)")
        return [("Modifies existing parts", reason) for reason in reasons]

    def destructive(self) -> list[tuple[str, str]]:
        if not self.removing:
            return []
        scope = "; ".join(self.scope) or "the bodies Onshape's default scope picks"
        return [("Destructive", f"{verb} {scope} ({why})") for verb, why in self.removing]


# ------------------------------------------------------------ the plan


def _validated(raw: dict[str, Any]) -> AddFeatureArgs:
    try:
        # The in-process wrapper adds its authorized document menu after schema
        # validation. No other unknown field is accepted.
        args = AddFeatureArgs.model_validate({k: v for k, v in raw.items() if k != "_documents"})
    except ValidationError:
        raise ConnectorError(
            "config_invalid",
            "Invalid add_feature arguments: document_id, element_id, feature_type, name and "
            "a parameters object keyed by parameter id are required",
        ) from None
    if not args.name.strip() or not args.name.isprintable():
        raise ConnectorError("config_invalid", "The feature name must be printable and nonempty")
    for pid, value in args.parameters.items():
        if _too_deep(value, _MAX_DEPTH - 1):
            raise _bad(pid, "is nested too deeply")
    _budget(args.parameters)
    return args


async def _observe(
    connector: OnshapeConnector, client: httpx.AsyncClient, args: AddFeatureArgs
) -> _Model:
    workspace = await workspace_for(connector, client, args.model_dump(exclude_none=True))
    base = element_base_path("partstudios", args.document_id, workspace, args.element_id)
    tree = await connector.get_json(client, f"{base}/features", what="feature tree")
    features = _features(tree)
    if (
        not isinstance(tree.get("sourceMicroversion"), str)
        or not ONSHAPE_ID_RE.fullmatch(tree["sourceMicroversion"])
        or not isinstance(tree.get("serializationVersion"), str)
        or type(tree.get("libraryVersion")) is not int
    ):
        raise ConnectorError("api_error", "Onshape did not return a complete feature-tree version")
    parts = await connector.get_json(
        client,
        element_base_path("parts", args.document_id, workspace, args.element_id),
        what="part listing",
    )
    if not isinstance(parts, list) or any(
        not isinstance(part, dict) or not isinstance(part.get("partId"), str) for part in parts
    ):
        raise ConnectorError("api_error", "Onshape returned malformed part identities")
    return _Model(
        connector,
        client,
        args,
        workspace,
        base,
        tree,
        {feature["featureId"]: feature for feature in features},
        parts,
    )


@dataclass(frozen=True)
class _Plan:
    model: _Model
    parameters: list[dict[str, Any]]
    rows: list[dict[str, Any]]

    @classmethod
    async def build(
        cls, connector: OnshapeConnector, client: httpx.AsyncClient, raw: dict[str, Any]
    ) -> "_Plan":
        args = _validated(raw)
        model = await _observe(connector, client, args)
        microversion = model.tree["sourceMicroversion"]
        specs = await connector.immutable_feature_specs(
            client,
            document_id=args.document_id,
            element_id=args.element_id,
            microversion_id=microversion,
            collection="partstudios",
        )
        known = _parameter_specs_by_id(_standard_spec(specs, args.feature_type))
        for pid in args.parameters:
            if not isinstance(known.get(pid), dict):
                raise ConnectorError(
                    "config_invalid",
                    f"'{args.feature_type}' has no parameter '{pid}' — "
                    "call onshape.get_feature_specs",
                )
        parameters: list[dict[str, Any]] = []
        card = _Card()
        for pid, spec in known.items():
            if pid in args.parameters:
                payload, shown = await _value(model, spec, pid, args.parameters[pid])
                parameters.append(payload)
                supplied = args.parameters[pid]
                kind = next(iter(supplied)) if isinstance(supplied, dict) and supplied else None
                card.add(pid, spec, shown, effective=payload.get("value"), reference=kind)
            else:
                card.add(pid, spec, [f"{_default_text(spec)} (default)"], effective=_default(spec))
        digest = hashlib.sha256(
            json.dumps(
                {
                    "type": args.feature_type,
                    # Verbatim: the card collapses whitespace, the hash must not.
                    "name": args.name,
                    "parameters": stable_spec(parameters),
                },
                sort_keys=True,
                allow_nan=False,
            ).encode()
        ).hexdigest()
        values = [
            ("New feature", f"{args.name} ({args.feature_type})"),
            ("Feature type", args.feature_type),
            ("Name", args.name),
            ("Part Studio", f"{args.document_id} / {model.workspace} / {args.element_id}"),
            ("Source microversion", microversion),
            ("Payload fingerprint", ":".join(digest[i : i + 16] for i in range(0, 64, 16))),
            *card.destructive(),
            *card.modifies(args.feature_type),
            *card.rows,
        ]
        rows: list[dict[str, Any]] = [
            {"label": label, "before": None, "after": _clean(value, 10**6)}
            for label, value in values
        ]
        if len(rows) > _MAX_ROWS or any(len(row["after"]) > _ROW_CAP for row in rows):
            # Nothing a person approves is truncated: a card that cannot show
            # everything in full is refused instead.
            raise ConnectorError("api_error", "This feature's preview cannot be shown in full")
        return cls(model, parameters, rows)

    def payload(self) -> dict[str, Any]:
        tree, args = self.model.tree, self.model.args
        return {
            **{
                k: tree[k] for k in ("sourceMicroversion", "serializationVersion", "libraryVersion")
            },
            "rejectMicroversionSkew": True,
            "feature": {
                "btType": "BTMFeature-134",
                "featureType": args.feature_type,
                "namespace": "",
                "name": args.name,
                "suppressed": False,
                "parameters": self.parameters,
            },
        }


def _status(tree: dict[str, Any], feature: dict[str, Any]) -> str:
    states = tree.get("featureStates")
    state = states.get(feature["featureId"]) if isinstance(states, dict) else None
    if isinstance(state, dict) and isinstance(state.get("message"), dict):
        state = state["message"]
    if not isinstance(state, dict):
        return "no feature state reported"
    words = [_clean(state.get("featureStatus"), _STATUS_CAP) or "UNKNOWN"]
    if state.get("inactive"):
        words.append("inactive")
    if feature.get("suppressed"):
        words.append("suppressed")
    return _clean(" ".join(words), _STATUS_CAP)


async def _posted(plan: _Plan) -> tuple[str, dict[str, Any]]:
    """POST once; any doubt after the request is sent is unverified and never replayed."""
    model = plan.model
    posted = False
    try:
        result = await model.connector.post_json(
            model.client, f"{model.base}/features", plan.payload(), what="feature creation"
        )
        posted = True
        feature = result.get("feature") if isinstance(result, dict) else None
        identity = feature.get("featureId") if isinstance(feature, dict) else None
        if (
            not isinstance(result, dict)
            or not isinstance(identity, str)
            or not FEATURE_ID_RE.fullmatch(identity)
            or identity in model.features
            or result.get("error")
            or result.get("errors")
            or result.get("microversionSkew")
            or result.get("success") is False
        ):
            raise _unverified()
        after = await model.connector.get_json(
            model.client, f"{model.base}/features", what="created feature readback"
        )
        matching = [f for f in _features(after) if f["featureId"] == identity]
        if (
            len(matching) != 1
            or matching[0].get("name") != model.args.name
            or matching[0].get("featureType") != model.args.feature_type
        ):
            raise _unverified()
    except ConnectorError as error:
        # A 401/403 means Onshape refused the request outright: nothing was applied.
        if not posted and error.code == "invalid_credentials":
            raise
        raise _unverified() from error
    except (httpx.HTTPError, ValueError, TypeError, KeyError) as error:
        raise _unverified() from error
    return identity, after


async def add_feature(
    connector: OnshapeConnector, client: httpx.AsyncClient, args: dict[str, Any]
) -> dict[str, Any]:
    plan = await _Plan.build(connector, client, args)
    require_matching_preview(plan.rows)
    identity, after = await _posted(plan)
    model = plan.model
    feature = next(f for f in _features(after) if f["featureId"] == identity)
    summary = {
        "feature_id": identity,
        "name": model.args.name,
        "feature_type": model.args.feature_type,
    }
    if not _healthy(after, feature):
        return {**summary, "healthy": False, "status": _status(after, feature)}
    before = {part["partId"] for part in model.parts}
    try:
        parts = await connector.get_json(client, model.parts_path, what="new part identities")
        created = sorted(
            part["partId"]
            for part in parts
            if isinstance(part, dict)
            and isinstance(part.get("partId"), str)
            and part["partId"] not in before
        )
    except (ConnectorError, httpx.HTTPError, TypeError):
        raise _unverified() from None
    return {**summary, "healthy": True, "new_part_ids": created}


async def preview_add_feature(
    connector: OnshapeConnector, client: httpx.AsyncClient, args: dict[str, Any]
) -> list[dict[str, Any]]:
    return (await _Plan.build(connector, client, args)).rows


ADD_FEATURE_OPERATIONS: Final[tuple[OnshapeOperation, ...]] = (
    OnshapeOperation(
        name="onshape.add_feature",
        description=(
            "Add one Part Studio feature (cube, extrude, revolve, fillet, chamfer, hole, shell, "
            "patterns, mirror, booleanBodies, thicken...). Call onshape.get_feature_specs first: "
            "feature_type and parameter ids come from THIS document; omitted parameters keep "
            "Onshape defaults. Values: quantity = string literal with unit ('10 mm', '30 deg') "
            "or bare number for counts ('4'); enum = one of the spec's options; boolean; short "
            "string. Geometry parameters take exactly one of {faces: [selector]}, {edges: "
            "[selector]}, {parts: [partId or {name}]}, {sketch_regions: sketchFeatureId}, "
            "{plane: 'Top'|'Front'|'Right'}; feature-list parameters take [featureId]. A "
            "selector ({largest, smallest, surface, body, nearest_to_mm [x,y,z]}) must match "
            "exactly one entity: choose it with onshape.find_planar_faces or "
            "onshape.get_body_details, never pass face or edge ids. To extrude or revolve, "
            "sketch first with onshape.create_sketch, then pass sketch_regions. Preview and "
            "approval required. Returns healthy:false with Onshape's status when the feature "
            "fails to regenerate: fix it with onshape.update_feature or remove it with "
            "onshape.suppress_feature, do not add it again. Healthy results list new_part_ids."
        ),
        params=AddFeatureArgs.model_json_schema(),
        returns={"type": "object"},
        run=add_feature,
        preview=preview_add_feature,
        requires_confirmation=True,
        tags=("write", "geometry"),
    ),
)

__all__ = ["ADD_FEATURE_OPERATIONS", "DEFAULT_PLANES"]
