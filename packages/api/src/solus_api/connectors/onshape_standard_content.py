"""Onshape Standard Content: a bounded catalog read and a confirmed re-insertion.

Documented (https://cad.onshape.com/api/openapi): `GET /standardcontent/list`
(BTStandardContentHierarchyItem: id = library document, standard, category, class,
component), `GET /standardcontent/d/{did}/parametervalues`
(BTStandardContentParameterDescriptor: parameterId, displayName, parameterValues),
`getAssemblyDefinition` instances (BTAssemblyInstanceInfo: isStandardContent,
documentId, documentVersion, elementId, partId, configuration), and `createInstance`
(BTAssemblyInstanceDefinitionParams: versionId, configuration, ...).

NOT documented: how a library document plus chosen parameter values resolve to the
version, element, part and encoded configuration a fresh insertion needs. So the
write only re-inserts a standard part already placed in the target assembly, using
the library ids Onshape itself reports for that instance. The model names the
component and the placed instance; it never supplies a vendor library id.
"""

import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Final

import httpx

from solus_api.connectors.contracts import ConnectorError
from solus_api.connectors.onshape import OnshapeConnector, element_base_path
from solus_api.connectors.onshape_authoring import _Insertion
from solus_api.connectors.onshape_confirmation import require_matching_preview
from solus_api.connectors.onshape_ops import OnshapeOperation, schema, validated_id, workspace_for

_CATALOG_PATH: Final = "/api/v6/standardcontent/list"
_CATALOG_MAX_BYTES: Final = 4_000_000
_VALUES_MAX_BYTES: Final = 2_000_000
_MAX_COMPONENTS: Final = 50
_MAX_PLACED: Final = 50
_MAX_PARAMETERS: Final = 20
_MAX_VALUES: Final = 200
_TEXT_LIMIT: Final = 80
_VALUE_LIMIT: Final = 40
_QUERY_LIMIT: Final = 64
_VENDOR_ID: Final = re.compile(r"[A-Za-z0-9]{1,40}")
_INSTANCE_ID: Final = re.compile(r"[A-Za-z0-9_+/-]{1,128}")
_STANDARD: Final = re.compile(r"[A-Za-z0-9 ._-]{1,32}")
#: Printable ASCII without quotes, angle brackets, backtick or backslash.
_CONFIGURATION: Final = re.compile(r"(?:(?![\"'<>`\\])[\x20-\x7e]){1,1024}")
_STRIPPED: Final = frozenset("<>`")


def _invalid(message: str) -> ConnectorError:
    return ConnectorError("config_invalid", message)


def _clean(value: Any, limit: int = _TEXT_LIMIT) -> str:
    """Untrusted vendor text as one bounded, visible line ('' when unusable)."""
    if not isinstance(value, str):
        return ""
    kept = []
    for ch in value[: limit * 8]:
        kind = unicodedata.category(ch)[0]
        if kind == "C" or ch in _STRIPPED:
            continue
        kept.append(" " if kind == "Z" else ch)
    return " ".join("".join(kept).split())[:limit]


def _arg_text(args: dict[str, Any], key: str, limit: int, *, required: bool) -> str:
    value = args.get(key)
    if value is None and not required:
        return ""
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise _invalid(f"{key} must be 1-{limit} characters")
    if _clean(value, limit) != value.strip():
        raise _invalid(f"{key} must be visible characters only")
    return value.strip()


def _standard(args: dict[str, Any]) -> str:
    value = args.get("standard")
    if value is None:
        return ""
    if not isinstance(value, str) or not _STANDARD.fullmatch(value):
        raise _invalid("standard must be a short standard name such as ISO or ANSI")
    return value


@dataclass(frozen=True)
class _Entry:
    document: str
    standard: str
    category: str
    kind: str
    component: str

    @classmethod
    def parse(cls, row: Any) -> "_Entry | None":
        if not isinstance(row, dict):
            return None
        document, component = row.get("id"), _clean(row.get("component"))
        if not isinstance(document, str) or not _VENDOR_ID.fullmatch(document) or not component:
            return None
        return cls(
            document,
            _clean(row.get("standard")),
            _clean(row.get("category")),
            _clean(row.get("class")),
            component,
        )

    def public(self) -> dict[str, str]:
        # The library document id stays server-side: the model never needs it.
        return {
            "standard": self.standard,
            "category": self.category,
            "class": self.kind,
            "component": self.component,
        }


async def _catalog(
    connector: OnshapeConnector, client: httpx.AsyncClient, standard: str
) -> list[_Entry]:
    body = await connector.get_json(
        client,
        _CATALOG_PATH,
        what="standard content list",
        params={"standard": standard} if standard else None,
        max_bytes=_CATALOG_MAX_BYTES,
    )
    if not isinstance(body, list):
        raise ConnectorError("api_error", "Onshape returned an invalid standard content list")
    return [entry for entry in map(_Entry.parse, body) if entry is not None]


def _resolve(catalog: list[_Entry], component: str, standard: str) -> _Entry:
    wanted = component.casefold()
    matches = [
        entry
        for entry in catalog
        if entry.component.casefold() == wanted
        and (not standard or entry.standard.casefold() == standard.casefold())
    ]
    if not matches:
        raise ConnectorError("not_found", "No Onshape standard content has that component name")
    if len(matches) > 1:
        raise _invalid("That component exists under several standards; name the standard too")
    return matches[0]


def _parameters(body: Any) -> list[dict[str, Any]]:
    if not isinstance(body, list):
        raise ConnectorError("api_error", "Onshape returned invalid standard content parameters")
    rows = []
    for item in body:
        values = item.get("parameterValues") if isinstance(item, dict) else None
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("parameterId"), str)
            or not isinstance(values, list)
            or not all(isinstance(value, str) for value in values)
        ):
            raise ConnectorError(
                "api_error", "Onshape returned invalid standard content parameters"
            )
        rows.append(
            {
                "parameter_id": _clean(item["parameterId"]),
                "name": _clean(item.get("displayName")),
                "values": [_clean(value, _VALUE_LIMIT) for value in values[:_MAX_VALUES]],
            }
        )
    return rows[:_MAX_PARAMETERS]


def _target(args: dict[str, Any], workspace: str) -> str:
    return element_base_path("assemblies", args["document_id"], workspace, args["element_id"])


async def _read_assembly(
    connector: OnshapeConnector, client: httpx.AsyncClient, target: str
) -> dict[str, Any]:
    # Reuses insert_part's validated read; only the target path matters to it.
    return await _Insertion(target, "", "", "", "").assembly(connector, client)


def _placed(root: dict[str, Any], catalog: list[_Entry]) -> list[dict[str, str]]:
    names = {entry.document: entry.component for entry in catalog}
    return [
        {
            "instance_id": row["id"],
            "name": _clean(row.get("name")),
            "component": names[row["documentId"]],
        }
        for row in root["instances"]
        if row.get("isStandardContent") is True and row.get("documentId") in names
    ][:_MAX_PLACED]


def _find_target(args: dict[str, Any]) -> bool:
    if args.get("document_id") is None and args.get("element_id") is None:
        return False
    if args.get("document_id") is None or args.get("element_id") is None:
        raise _invalid("document_id and element_id name the assembly together")
    validated_id(args, "document_id")
    validated_id(args, "element_id")
    validated_id(args, "workspace_id", required=False)
    return True


async def find_standard_part(
    connector: OnshapeConnector, client: httpx.AsyncClient, args: dict[str, Any]
) -> dict[str, Any]:
    standard = _standard(args)
    query = _arg_text(args, "query", _QUERY_LIMIT, required=False).casefold()
    component = _arg_text(args, "component", _TEXT_LIMIT, required=False)
    in_assembly = _find_target(args)
    catalog = await _catalog(connector, client, standard)
    hits = [entry for entry in catalog if query in " ".join(entry.public().values()).casefold()]
    result: dict[str, Any] = {
        "components": [entry.public() for entry in hits[:_MAX_COMPONENTS]],
        "truncated": len(hits) > _MAX_COMPONENTS,
    }
    if component:
        entry = _resolve(catalog, component, standard)
        body = await connector.get_json(
            client,
            f"/api/v6/standardcontent/d/{entry.document}/parametervalues",
            what="standard content parameters",
            max_bytes=_VALUES_MAX_BYTES,
        )
        result["parameters"] = _parameters(body)
    if in_assembly:
        workspace = await workspace_for(connector, client, args)
        root = await _read_assembly(connector, client, _target(args, workspace))
        result["placed"] = _placed(root, catalog)
    return result


@dataclass(frozen=True)
class _Source:
    """Library ids Onshape reports for a placed standard-content instance."""

    name: str
    document: str
    version: str
    element: str
    part: str
    configuration: str

    @classmethod
    def parse(cls, row: dict[str, Any], entry: _Entry) -> "_Source":
        ids = [row.get(key) for key in ("documentId", "documentVersion", "elementId", "partId")]
        configuration = row.get("configuration")
        if (
            row.get("isStandardContent") is not True
            or row.get("type") != "Part"
            or not all(isinstance(v, str) and _VENDOR_ID.fullmatch(v) for v in ids)
            or not isinstance(configuration, str)
            or not _CONFIGURATION.fullmatch(configuration)
        ):
            raise _invalid("That instance is not an insertable standard content part")
        document, version, element, part = (str(v) for v in ids)
        if document != entry.document:
            raise _invalid(f"That instance is not a {entry.component}")
        return cls(_clean(row.get("name")), document, version, element, part, configuration)

    def payload(self) -> dict[str, Any]:
        return {
            "documentId": self.document,
            "versionId": self.version,
            "elementId": self.element,
            "partId": self.part,
            "configuration": self.configuration,
            "isAssembly": False,
            "isWholePartStudio": False,
            "isHidden": False,
            "isSuppressed": False,
        }

    def matches(self, row: Any) -> bool:
        expected = {
            "documentId": self.document,
            "documentVersion": self.version,
            "elementId": self.element,
            "partId": self.part,
            "configuration": self.configuration,
            "isStandardContent": True,
        }
        return (
            isinstance(row, dict)
            and all(row.get(key) == value for key, value in expected.items())
            and row.get("isHidden") is not True
            and row.get("isSuppressed") is not True
            and row.get("suppressed") is not True
            and not row.get("errorStatus")
            and not row.get("status")
        )


@dataclass(frozen=True)
class _Plan:
    target: str
    entry: _Entry
    source: _Source
    root: dict[str, Any]

    def rows(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        micro = self.root["documentMicroversion"]
        source = self.source
        return [
            {
                "label": "target assembly",
                "before": None,
                "after": f"{args['document_id']} / {args['element_id']}",
            },
            {"label": "target microversion", "before": micro, "after": micro},
            {
                "label": "insert one standard part",
                "before": None,
                "after": (
                    f"{self.entry.standard} {self.entry.component}, like {source.name}: "
                    f"{source.document} / {source.element} / {source.part}"
                ),
            },
            {"label": "library version", "before": None, "after": source.version},
            {"label": "configuration", "before": None, "after": source.configuration},
        ]


def _insert_args(args: dict[str, Any]) -> tuple[str, str, str]:
    validated_id(args, "document_id")
    validated_id(args, "element_id")
    validated_id(args, "workspace_id", required=False)
    instance = args.get("source_instance_id")
    if not isinstance(instance, str) or not _INSTANCE_ID.fullmatch(instance):
        raise _invalid("source_instance_id must be an instance id from find_standard_part")
    component = _arg_text(args, "component", _TEXT_LIMIT, required=True)
    return instance, component, _standard(args)


async def _plan(
    connector: OnshapeConnector, client: httpx.AsyncClient, args: dict[str, Any]
) -> _Plan:
    instance, component, standard = _insert_args(args)
    workspace = await workspace_for(connector, client, args)
    entry = _resolve(await _catalog(connector, client, standard), component, standard)
    target = _target(args, workspace)
    root = await _read_assembly(connector, client, target)
    rows = [row for row in root["instances"] if row["id"] == instance]
    if not rows:
        raise ConnectorError("not_found", "That instance is not in the target assembly")
    return _Plan(target, entry, _Source.parse(rows[0], entry), root)


def _unverified() -> ConnectorError:
    return ConnectorError(
        "mutation_unverified",
        "Standard part insertion could not be verified. Inspect the assembly before "
        "trying again to avoid inserting a duplicate.",
    )


async def preview_insert_standard(
    connector: OnshapeConnector, client: httpx.AsyncClient, args: dict[str, Any]
) -> list[dict[str, Any]]:
    return (await _plan(connector, client, args)).rows(args)


async def _post(connector: OnshapeConnector, client: httpx.AsyncClient, plan: _Plan) -> None:
    try:
        response = await connector.post_json(
            client,
            f"{plan.target}/instances",
            plan.source.payload(),
            what="standard part insertion",
            allow_empty=True,
        )
    except ConnectorError as exc:
        if exc.code == "invalid_credentials":
            raise
        raise _unverified() from exc
    if (
        not isinstance(response, dict)
        or response.get("error")
        or response.get("errors")
        or response.get("errorStatus")
        or response.get("success") is False
        or str(response.get("status", "")).upper() in {"ERROR", "FAILED", "FAILURE"}
    ):
        raise _unverified()


async def insert_standard_part(
    connector: OnshapeConnector, client: httpx.AsyncClient, args: dict[str, Any]
) -> dict[str, Any]:
    plan = await _plan(connector, client, args)
    require_matching_preview(plan.rows(args))
    old_ids = {row["id"] for row in plan.root["instances"]}
    await _post(connector, client, plan)
    try:
        after = await _read_assembly(connector, client, plan.target)
    except ConnectorError as exc:
        # Never let a post-write 401 trigger a credential refresh that replays the POST.
        raise _unverified() from exc
    created = [
        row["id"]
        for row in after["instances"]
        if row["id"] not in old_ids and plan.source.matches(row)
    ]
    if len(created) != 1:
        raise _unverified()
    return {"instance_ids": created}


_COMPONENT = {
    "type": "string",
    "description": "Component name exactly as find_standard_part lists it, e.g. ISO 4762.",
}
_STANDARD_PROP = {"type": "string", "description": "Optional standard, e.g. ISO, ANSI, DIN."}
STANDARD_CONTENT_OPERATIONS = (
    OnshapeOperation(
        name="onshape.find_standard_part",
        description=(
            "Search Onshape's Standard Content catalog (screws, nuts, washers, bearings). "
            "Name a component to list its sizes and lengths; name an assembly to list the "
            "standard parts already placed in it."
        ),
        params=schema(
            element=True,
            extra={
                "standard": _STANDARD_PROP,
                "query": {"type": "string", "description": "Text to filter components by."},
                "component": _COMPONENT,
            },
        ),
        returns={"type": "object"},
        run=find_standard_part,
    ),
    OnshapeOperation(
        name="onshape.insert_standard_part",
        description=(
            "Insert one more copy of a standard part already placed in this assembly, "
            "same size and length. The assembly must be tracked in this project. "
            "Requires approval of the preview."
        ),
        params=schema(
            element=True,
            extra={
                "component": _COMPONENT,
                "standard": _STANDARD_PROP,
                "source_instance_id": {
                    "type": "string",
                    "description": "A placed instance_id from find_standard_part.",
                },
            },
            required=("document_id", "element_id", "component", "source_instance_id"),
        ),
        returns={"type": "object"},
        run=insert_standard_part,
        requires_confirmation=True,
        preview=preview_insert_standard,
        tags=("write", "geometry"),
    ),
)
