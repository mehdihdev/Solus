"""The FreeCAD connector (SOLUSDEV-331 T6): an `.FCStd` document into the graph.

Mechanical CAD family (`mechanical.py`): the acquisition differs, the graph mapping is shared. A
FreeCAD source supplies one document, either

* `config["export"]`: the `.FCStd` file as base64 text (a zip, so it cannot ride as raw text), or
  the bare `Document.xml` text; or
* a live `ExportAcquirer` (the scoped `freecad.export_document` tool, tried first, declines to the
  inline export), returning the same text.

Only `Document.xml` is ever read (`freecad_document.py` holds every bound and refusal). Each
object of the document becomes a `part` entity: `name` is the user's Label (inert data), the key is
the occurrence path of object Names (`Mount/Body/Pad`), never a Label, so a rename does not change
identity. Group membership is the `part_of` hierarchy (Body or Part to its features), and the
edge carries the child's translation. Beyond that:

* `placement_mm` and `rotation` (`axis`, `angle_deg`) record the object's Placement (mm, degrees);
* `is_tip` marks a Body's Tip feature;
* a PartDesign feature's `BaseFeature` and an `App::Link`'s `LinkedObject` become `depends_on`
  edges (`properties.via` names the property).

Origin plumbing (`App::Origin` and its axes and planes) is skipped: three lines and three planes
per Body would drown the graph. A dangling reference, a group cycle or an object listed in two
groups is a per-item `SyncError`, never a failed sync. Everything ingested is untrusted DATA; the
parse never evaluates anything (CLAUDE.md section 7).
"""

from __future__ import annotations

import base64
import binascii
import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar, Final
from xml.etree import (
    ElementTree as ET,  # noqa: S405 - Element objects only, parsing is in freecad_document
)

from solus_api.connectors.acquisition import ExportAcquirer
from solus_api.connectors.contracts import (
    Capability,
    ConnectorError,
    RelationOut,
    SyncContext,
    SyncResult,
)
from solus_api.connectors.export_common import ErrorRecorder, content_sha, label
from solus_api.connectors.freecad_document import (
    MAX_DOCUMENT_XML_BYTES,
    MAX_FCSTD_BYTES,
    FreecadDocumentError,
    parse_document_xml,
    read_document_xml,
)
from solus_api.connectors.mechanical import (
    MAX_CAD_EXPORT_BYTES,
    CadExportConnector,
    CadModel,
    CadNode,
    build_mechanical_graph,
)

_LOGGER: Final = logging.getLogger("solus.connectors.freecad")

#: Objects mapped per document; the rest are named in one warning.
MAX_OBJECTS: int = 5000
#: Longest object `Name` mapped (FreeCAD names are short identifiers); a longer one is dropped.
MAX_NAME_LENGTH: int = 128
#: Deepest group nesting kept; past it the object starts a fresh root.
MAX_HIERARCHY_DEPTH: int = 64
#: Longest occurrence-path key built (the graph's `source_key` bound).
MAX_KEY_LENGTH: int = 1024

DEPENDS_ON: Final = "depends_on"

#: Types that hold other objects in their `Group`.
ASSEMBLY_TYPES: Final = frozenset(
    {
        "App::Part",
        "PartDesign::Body",
        "App::DocumentObjectGroup",
        "Assembly::AssemblyObject",
        "Assembly::AssemblyLink",
    }
)
#: Origin plumbing, skipped (module docstring).
SKIPPED_TYPES: Final = frozenset({"App::Origin", "App::Line", "App::Plane", "App::Point"})

_B64_OVERHEAD_LIMIT: Final = MAX_FCSTD_BYTES * 4 // 3 + 16
_EPSILON: Final = 1e-9
_DECIMALS: Final = 6
_IDENTITY_AXIS: Final = [0.0, 0.0, 1.0]


@dataclass(frozen=True)
class _Dependency:
    from_key: str
    to_key: str
    via: str


@dataclass(frozen=True)
class FreecadDocument:
    """A parsed document: the shared CAD IR plus the dependency edges the IR cannot carry."""

    model: CadModel
    dependencies: tuple[_Dependency, ...] = ()


# ----------------------------------------------------------- Document.xml reading


def _prop(data: ET.Element, name: str) -> ET.Element | None:
    for prop in data.iterfind("./Properties/Property"):
        if prop.get("name") == name:
            return prop
    return None


def _string(data: ET.Element, name: str) -> str | None:
    prop = _prop(data, name)
    element = prop.find("String") if prop is not None else None
    return None if element is None else element.get("value")


def _link_target(element: ET.Element | None) -> str | None:
    if element is None:
        return None
    value = element.get("value") or element.get("name")
    return value or None


def _link(data: ET.Element, name: str) -> str | None:
    prop = _prop(data, name)
    if prop is None:
        return None
    for tag in ("Link", "XLink", "LinkSub"):
        target = _link_target(prop.find(tag))
        if target:
            return target
    return None


def _links(data: ET.Element, name: str) -> list[str]:
    prop = _prop(data, name)
    if prop is None:
        return []
    return [t for el in prop.iterfind("./LinkList/Link") if (t := _link_target(el))]


def _number(element: ET.Element, attr: str) -> float | None:
    raw = element.get(attr)
    if raw is None:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _rotation(element: ET.Element) -> dict[str, Any] | None:
    """Axis and angle (degrees) from the stored quaternion (Q0..Q3 = x, y, z, w), else from the
    stored axis and angle (radians)."""
    quat = [_number(element, f"Q{i}") for i in range(4)]
    if all(q is not None for q in quat):
        x, y, z, w = (float(q) for q in quat if q is not None)
        norm = math.sqrt(x * x + y * y + z * z + w * w)
        if norm < _EPSILON:
            return {"axis": list(_IDENTITY_AXIS), "angle_deg": 0.0}
        x, y, z, w = x / norm, y / norm, z / norm, w / norm
        if w < 0:
            x, y, z, w = -x, -y, -z, -w
        sine = math.sqrt(max(0.0, 1.0 - w * w))
        angle = math.degrees(2.0 * math.acos(min(1.0, w)))
        axis = list(_IDENTITY_AXIS) if sine < _EPSILON else [x / sine, y / sine, z / sine]
        return _rounded(axis, angle)
    radians = _number(element, "A")
    axis_raw = [_number(element, f"O{c}") for c in "xyz"]
    if radians is None or any(a is None for a in axis_raw):
        return None
    axis_values = [float(a) for a in axis_raw if a is not None]
    if math.sqrt(sum(a * a for a in axis_values)) < _EPSILON:
        return {"axis": list(_IDENTITY_AXIS), "angle_deg": 0.0}
    return _rounded(axis_values, math.degrees(radians))


def _rounded(axis: list[float], angle: float) -> dict[str, Any]:
    return {
        "axis": [round(a, _DECIMALS) + 0.0 for a in axis],
        "angle_deg": round(angle, _DECIMALS) + 0.0,
    }


def _placement(data: ET.Element) -> tuple[tuple[float, float, float] | None, dict[str, Any] | None]:
    prop = _prop(data, "Placement")
    element = prop.find("PropertyPlacement") if prop is not None else None
    if element is None:
        return None, None
    coords = [_number(element, a) for a in ("Px", "Py", "Pz")]
    if any(c is None for c in coords):
        return None, None
    px, py, pz = (float(c) for c in coords if c is not None)
    return (px, py, pz), _rotation(element)


@dataclass(frozen=True)
class _Raw:
    name: str
    type_id: str
    label: str
    group: tuple[str, ...]
    tip: str | None
    base_feature: str | None
    linked: str | None
    base: tuple[float, float, float] | None
    rotation: dict[str, Any] | None


def _raw_objects(root: ET.Element, notes: list[str]) -> tuple[list[_Raw], set[str]]:
    """The mappable objects in declaration order, and the names of skipped plumbing."""
    data_by_name: dict[str | None, ET.Element] = {}
    for data_element in root.iterfind("./ObjectData/Object"):
        data_by_name.setdefault(data_element.get("name"), data_element)
    objects: list[_Raw] = []
    skipped: set[str] = set()
    seen: set[str] = set()
    declared = [o for o in root.iterfind("./Objects/Object") if o.get("name")]
    for element in declared:
        name = element.get("name") or ""
        type_id = element.get("type") or ""
        if name in seen:
            notes.append(f"{label(name)}: declared twice; the first is kept")
            continue
        if len(name) > MAX_NAME_LENGTH:
            notes.append(
                f"{label(name)}: Name is too long (over {MAX_NAME_LENGTH}); object dropped"
            )
            continue
        seen.add(name)
        if type_id in SKIPPED_TYPES:
            skipped.add(name)
            continue
        if len(objects) >= MAX_OBJECTS:
            notes.append(
                f"the document has more than {MAX_OBJECTS} objects; the rest are not mapped"
            )
            break
        data = data_by_name.get(name)
        data = data if data is not None else ET.Element("Object")
        base, rotation = _placement(data)
        objects.append(
            _Raw(
                name=name,
                type_id=type_id,
                label=_string(data, "Label") or name,
                group=tuple(_links(data, "Group")),
                tip=_link(data, "Tip"),
                base_feature=_link(data, "BaseFeature"),
                linked=_link(data, "LinkedObject"),
                base=base,
                rotation=rotation,
            )
        )
    return objects, skipped


def _parents(objects: list[_Raw], skipped: set[str], notes: list[str]) -> dict[str, str]:
    known = {o.name for o in objects}
    parent: dict[str, str] = {}
    for owner in objects:
        for member in owner.group:
            if member in skipped:
                continue
            if member not in known:
                notes.append(
                    f"{label(owner.name)}: group member {label(member)!r} is not an object"
                )
            elif member in parent:
                notes.append(
                    f"{label(member)}: also listed in group {label(owner.name)!r}; kept first"
                )
            else:
                parent[member] = owner.name
    return parent


def _break_cycles(parent: dict[str, str], order: list[str], notes: list[str]) -> None:
    """Cut one link per parent cycle. Iterative and linear: every node is walked once."""
    settled: set[str] = set()
    for start in order:
        path: list[str] = []
        on_path: set[str] = set()
        node: str | None = start
        while node is not None and node not in settled:
            if node in on_path:
                last = path[-1]
                notes.append(f"{label(last)}: group cycle; its parent link is dropped")
                del parent[last]
                break
            path.append(node)
            on_path.add(node)
            node = parent.get(node)
        settled.update(path)


def _build_keys(order: list[str], parent: dict[str, str], notes: list[str]) -> dict[str, str]:
    """Occurrence-path keys (`Mount/Body/Pad`), built iteratively from the root down.

    Bounded two ways before any string is built: a depth past `MAX_HIERARCHY_DEPTH` or a key
    longer than `MAX_KEY_LENGTH` cuts that object's parent link (it becomes a root) and notes it.
    `parent` is edited accordingly. Cycles were broken first; the walk still cannot loop, as it
    stops at any node already keyed.
    """
    keys: dict[str, str] = {}
    depth: dict[str, int] = {}
    for start in order:
        chain: list[str] = []
        node: str | None = start
        while node is not None and node not in keys:
            chain.append(node)
            node = parent.get(node)
        for name in reversed(chain):
            owner = parent.get(name)
            if owner is None or owner not in keys:
                keys[name], depth[name] = name, 0
                continue
            if depth[owner] + 1 > MAX_HIERARCHY_DEPTH:
                notes.append(
                    f"{label(name)}: depth over {MAX_HIERARCHY_DEPTH}; parent link dropped"
                )
            elif len(keys[owner]) + 1 + len(name) > MAX_KEY_LENGTH:
                notes.append(
                    f"{label(name)}: key over {MAX_KEY_LENGTH} characters; parent link dropped"
                )
            else:
                keys[name] = f"{keys[owner]}/{name}"
                depth[name] = depth[owner] + 1
                continue
            del parent[name]
            keys[name], depth[name] = name, 0
    return keys


def _node_properties(raw: _Raw, tips: set[str]) -> dict[str, Any]:
    props: dict[str, Any] = {"freecad_type": raw.type_id, "freecad_name": raw.name}
    if raw.base is not None:
        props["placement_mm"] = [raw.base[0], raw.base[1], raw.base[2]]
    if raw.rotation is not None:
        props["rotation"] = raw.rotation
    if raw.name in tips:
        props["is_tip"] = True
    if raw.linked:
        props["linked_object"] = raw.linked
    return props


def _dependencies(
    objects: list[_Raw], keys: Mapping[str, str], notes: list[str]
) -> tuple[_Dependency, ...]:
    found: list[_Dependency] = []
    for raw in objects:
        for via, target in (("BaseFeature", raw.base_feature), ("LinkedObject", raw.linked)):
            if not target:
                continue
            if target not in keys:
                notes.append(f"{label(raw.name)}: {via} {label(target)!r} is not an object")
                continue
            found.append(_Dependency(keys[raw.name], keys[target], via))
    return tuple(found)


def parse_freecad_document(xml_text: str) -> FreecadDocument:
    """`Document.xml` text to the shared CAD IR plus dependency edges. Raises
    `FreecadDocumentError` on a refused document."""
    root = parse_document_xml(xml_text)
    notes: list[str] = []
    objects, skipped = _raw_objects(root, notes)
    order = [o.name for o in objects]
    parent = _parents(objects, skipped, notes)
    _break_cycles(parent, order, notes)

    known = set(order)
    tips: set[str] = set()
    for raw in objects:
        if raw.tip is None or raw.tip in skipped:
            continue
        if raw.tip in known:
            tips.add(raw.tip)
        else:
            notes.append(f"{label(raw.name)}: Tip {label(raw.tip)!r} is not an object")

    keys = _build_keys(order, parent, notes)
    dependencies = _dependencies(objects, keys, notes)
    nodes = tuple(
        CadNode(
            key=keys[raw.name],
            name=raw.label,
            is_assembly=raw.type_id in ASSEMBLY_TYPES,
            parent_key=keys[parent[raw.name]] if raw.name in parent else None,
            placement=raw.base,
            properties=_node_properties(raw, tips),
        )
        for raw in objects
    )
    return FreecadDocument(
        model=CadModel(nodes=nodes, warnings=tuple(notes)),
        dependencies=dependencies,
    )


# ----------------------------------------------------------- the connector


def document_xml_from_export(export: str) -> str:
    """The `Document.xml` text for one export value: base64 `.FCStd`, or bare `Document.xml`."""
    stripped = export.strip()
    if stripped.startswith("<"):
        if len(stripped.encode("utf-8", "surrogatepass")) > MAX_DOCUMENT_XML_BYTES:
            raise FreecadDocumentError("export_too_large", "Document.xml exceeds the size bound")
        return stripped
    if len(stripped) > _B64_OVERHEAD_LIMIT:
        raise FreecadDocumentError("export_too_large", "the export exceeds the size bound")
    try:
        data = base64.b64decode(stripped, validate=True)
    except (binascii.Error, ValueError):
        raise FreecadDocumentError("export_invalid", "the export is not base64 text") from None
    return read_document_xml(data)


class FreecadConnector(CadExportConnector):
    """FreeCAD `.FCStd` connector: bodies, features and placements as `part` entities."""

    provider: ClassVar[str] = "freecad"
    capabilities: ClassVar[frozenset[Capability]] = frozenset(
        {Capability.CHANGE_SIGNAL, Capability.STRUCTURE}
    )
    #: `project_path` enables the generic source-row project binding for the live acquirer.
    config_fields: ClassVar[tuple[str, ...]] = ("export", "project_path")

    def __init__(self, *, acquirer: ExportAcquirer | None = None) -> None:
        self._acquirer = acquirer

    def parse(self, text: str) -> CadModel:
        """`Document.xml` text to the shared IR (the family's parse seam)."""
        try:
            return parse_freecad_document(text).model
        except FreecadDocumentError as exc:
            raise ConnectorError(exc.code, str(exc)) from None
        except RecursionError:
            raise ConnectorError("export_invalid", "the document is nested too deeply") from None

    async def sync(self, ctx: SyncContext) -> SyncResult:
        xml = await self._document_xml(ctx)
        try:
            document = parse_freecad_document(xml)
        except FreecadDocumentError as exc:
            raise ConnectorError(exc.code, str(exc)) from None
        except RecursionError:
            raise ConnectorError("export_invalid", "the document is nested too deeply") from None
        entities, relations, errors = build_mechanical_graph(document.model, ErrorRecorder())
        emitted = {e.source_key for e in entities}
        depends = [
            RelationOut(
                from_key=d.from_key,
                to_key=d.to_key,
                type=DEPENDS_ON,
                properties={"via": d.via},
            )
            for d in document.dependencies
            if d.from_key in emitted and d.to_key in emitted
        ]
        return SyncResult(
            entities=entities,
            relations=[*relations, *depends],
            cursor={"content_sha": content_sha(xml)},
            errors=errors,
        )

    async def detect_changes(self, ctx: SyncContext) -> bool:
        try:
            xml = await self._document_xml(ctx)
        except ConnectorError:
            return True
        return content_sha(xml) != ctx.cursor.get("content_sha")

    async def _document_xml(self, ctx: SyncContext) -> str:
        export = await self._select_export(ctx)
        try:
            return document_xml_from_export(export)
        except FreecadDocumentError as exc:
            raise ConnectorError(exc.code, str(exc)) from None

    async def _select_export(self, ctx: SyncContext) -> str:
        acquired = await self._acquire(ctx)
        if acquired is not None:
            return self._checked_text(acquired)
        return self._read_export(ctx)

    async def _acquire(self, ctx: SyncContext) -> str | None:
        if self._acquirer is None:
            return None
        try:
            return await self._acquirer.acquire(ctx)
        except Exception as exc:  # noqa: BLE001 - an acquirer failure degrades to the inline export
            _LOGGER.warning("freecad acquirer failed: %s", type(exc).__name__)
            return None

    @staticmethod
    def _checked_text(value: object) -> str:
        if not isinstance(value, str):
            raise ConnectorError("export_invalid", "export content must be text")
        if len(value.encode("utf-8", "surrogatepass")) > MAX_CAD_EXPORT_BYTES:
            raise ConnectorError("export_too_large", "export exceeds the parse limit")
        return value
