"""The design brief: graph entities in, `DesignBrief` out (SOLUSDEV-331 T8).

Pure: no I/O, no hidden state. The brief says WHAT is to be built and what the graph
actually knows about it. The honesty rule (docs/architecture/sol-context-layers.md s4)
governs: every number carries provenance (`[graph:<id>]`, `[user]` or `[default]`), a
dimension the graph does not hold is an explicit unknown naming the live tool that can
measure it, and nothing is ever invented. Name matching is heuristic and conservative:
a candidate carries a confidence and the reason it matched.

Entity text is untrusted (CLAUDE.md s7). It is length-bounded and stripped of control
characters here, and it only ever appears in `name` fields: no Solus-authored sentence
interpolates it.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Final, Literal

CadTool = Literal["freecad", "onshape"]

MAX_PARTS: Final = 8
MAX_INTERFACES: Final = 16
MAX_DIMENSIONS: Final = 12
MAX_TEXT: Final = 120
MAX_INTENT: Final = 500
MATCH_THRESHOLD: Final = 0.6
MAX_CONFIDENCE: Final = 0.95

#: Words in an intent that name no part: they never seed a match.
_GENERIC: Final = frozenset(
    "for the and with mount bracket holder case housing part design make build new that this "
    "from into onto over under mm cm module".split()
)
_ROLE_ORDER: Final = {"target_part": 0, "board": 1, "module": 2}
_BOARD_KINDS: Final = frozenset({"board", "pcb", "kicad_board"})
_CONNECTOR_WORDS: Final = ("connector", "usb", "jst", "fpc", "ffc", "header", "socket", "hirose")
_MECH_INTERFACE_WORDS: Final = ("hole", "bore", "boss", "flange", "face", "pad")
_HOLE_DIAMETER: Final = re.compile(r"(\d+(?:\.\d+)?)mm", re.IGNORECASE)
_STATED_SIZE: Final = re.compile(
    r"(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)(?:\s*[x×]\s*(\d+(?:\.\d+)?))?"
)
_FASTENER: Final = re.compile(r"\bm([2-4](?:\.5)?)\b", re.IGNORECASE)
_NAMED_TOOL: Final = re.compile(r"\b(freecad|onshape)\b", re.IGNORECASE)
_BOARD_WORDS: Final = re.compile(r"\b(board|pcb|module)\b", re.IGNORECASE)
#: A design that carries a module (and so has a module thickness to ask about); an edit that only
#: adds features to an existing part carries nothing (live SOLUSDEV-331 finding).
_CARRIER_WORDS: Final = re.compile(
    r"\b(mount|holder|bracket|enclosure|case|housing|cradle|carrier|clip)s?\b", re.IGNORECASE
)
#: Standard FR-4 PCB thickness, stated as a `[default]` for a board the user describes.
_PCB_THICKNESS_MM: Final = 1.6
_PCB_NOTE: Final = (
    "standard PCB thickness, excluding components; state it, ask only if fit-critical"
)

#: ISO 273 medium-series clearance holes (mm). Stated defaults, labelled `[default]`.
_CLEARANCE_HOLE: Final = {"2": 2.6, "2.5": 3.1, "3": 3.4, "4": 4.5}
_DEFAULTS: Final = (
    ("fit_clearance", 0.3, "mm per side", "gap between a printed part and its mating part"),
    ("print_hole_oversize", 0.2, "mm", "FDM holes print small; add to a nominal hole diameter"),
    ("min_wall", 2.0, "mm", "thinnest printed wall"),
)


@dataclass(frozen=True)
class EntityView:
    """The slice of a graph entity the brief reads. Built by the tool from team-scoped rows."""

    id: str
    kind: str
    domain: str
    name: str
    attrs: Mapping[str, Any] = field(default_factory=dict)
    source_connector: str | None = None


@dataclass(frozen=True)
class Dimension:
    name: str
    value: float
    unit: str
    provenance: str


@dataclass(frozen=True)
class Candidate:
    """A part or interface found in the graph."""

    entity_id: str
    name: str
    kind: str
    role: str
    confidence: float
    reason: str
    dimensions: tuple[Dimension, ...] = ()


@dataclass(frozen=True)
class Unknown:
    name: str
    why: str
    measure_with: tuple[str, ...] = ()
    ask_user: bool = False
    subject: str | None = None


@dataclass(frozen=True)
class DesignBrief:
    intent: str
    cad_tool: CadTool
    parts: tuple[Candidate, ...]
    interfaces: tuple[Candidate, ...]
    stated_dimensions: tuple[Dimension, ...]
    unknowns: tuple[Unknown, ...]
    constraints: tuple[Dimension, ...]
    procedure: tuple[str, ...]


@dataclass(frozen=True)
class _Toolset:
    read_part: tuple[str, ...]
    measure: tuple[str, ...]
    clearance: str
    view: str
    build: str
    #: ADR-046 item 6: the card-free trial build, where the tool has one.
    dry_run: str | None = None


_TOOLSETS: Final[dict[str, _Toolset]] = {
    "freecad": _Toolset(
        read_part=("freecad.inspect_step", "freecad.measure"),
        measure=("freecad.measure",),
        clearance="freecad.check_clearance",
        view="freecad.get_view",
        build="freecad.build_design",
        dry_run="design.dry_run",
    ),
    "onshape": _Toolset(
        # SOLUSDEV-331 (ADR-047): one plan, one card, as in FreeCAD.
        read_part=("onshape.inspect_part_studio", "onshape.get_body_details"),
        measure=("onshape.get_part_bounds",),
        clearance="onshape.check_clearance",
        view="onshape.get_view",
        build="onshape.build_design",
        dry_run="design.dry_run",
    ),
}


# ----------------------------------------------------------------- text hygiene


def clean_text(value: object, limit: int = MAX_TEXT) -> str:
    """Untrusted text, bounded: control, format and newline characters dropped."""
    text = "" if value is None else str(value)
    kept = "".join(c for c in text if unicodedata.category(c)[0] != "C" and c not in "  ")
    return kept[:limit]


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _intent_tokens(intent: str) -> tuple[str, ...]:
    words = re.findall(r"[a-z0-9]+", intent.lower())
    fused = [a + b for a, b in zip(words, words[1:], strict=False)]
    seen: dict[str, None] = {}
    for token in [*words, *fused]:
        if len(token) >= 3 and not token.isdigit() and token not in _GENERIC:
            seen[token] = None
    return tuple(seen)


# ----------------------------------------------------------------- matching


def _haystack(entity: EntityView) -> str:
    parts = [entity.name]
    for key in ("value", "footprint", "description"):
        value = entity.attrs.get(key)
        if isinstance(value, str):
            parts.append(value)
    return _norm(" ".join(parts))


def _match(entity: EntityView, tokens: Sequence[str]) -> tuple[float, tuple[str, ...]]:
    hay = _haystack(entity)
    hits = tuple(t for t in tokens if t in hay)
    # A fused bigram duplicates the words it joins; keep only the tokens not contained in a hit.
    hits = tuple(t for t in hits if not any(t != o and t in o for o in hits))
    if not hits:
        return 0.0, ()
    return min(MAX_CONFIDENCE, 0.4 + 0.2 * len(hits)), hits


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _mm_dimensions(entity: EntityView) -> tuple[Dimension, ...]:
    """Only `<name>_mm` numeric attrs are dimensions: a bare number has no stated unit."""
    prov = f"[graph:{entity.id}]"
    dims: list[Dimension] = []
    for key, value in entity.attrs.items():
        if key.endswith("_mm") and _is_number(value) and len(key) > 3:
            label = key[:-3].removeprefix("outline_")
            dims.append(Dimension(clean_text(label, 40), float(value), "mm", prov))
    return tuple(sorted(dims, key=lambda d: d.name)[:MAX_DIMENSIONS])


def _position_dimensions(entity: EntityView) -> tuple[Dimension, ...]:
    """KiCad stores board positions in mm; no other source's `position` is read."""
    position = entity.attrs.get("position")
    if entity.source_connector != "kicad" or not isinstance(position, Mapping):
        return ()
    prov = f"[graph:{entity.id}]"
    return tuple(
        Dimension(f"position_{axis}", float(position[axis]), "mm", prov)
        for axis in ("x", "y")
        if _is_number(position.get(axis))
    )


def _candidate(
    entity: EntityView, role: str, confidence: float, reason: str, dims: tuple[Dimension, ...]
) -> Candidate:
    return Candidate(
        entity_id=clean_text(entity.id, 64),
        name=clean_text(entity.name),
        kind=clean_text(entity.kind, 40),
        role=role,
        confidence=round(confidence, 2),
        reason=reason,
        dimensions=dims,
    )


def _part_role(entity: EntityView) -> str:
    if entity.domain == "mechanical":
        return "target_part"
    return "board" if entity.kind in _BOARD_KINDS else "module"


def _interface_kind(entity: EntityView) -> str | None:
    hay = _norm(f"{entity.name} {entity.attrs.get('footprint', '')}")
    if entity.domain == "electrical":
        if "mountinghole" in hay:
            return "mounting_hole"
        if any(word in hay for word in _CONNECTOR_WORDS):
            return "connector"
        return None
    if entity.domain == "mechanical" and any(
        w in _norm(entity.name) for w in _MECH_INTERFACE_WORDS
    ):
        return "mechanical_interface"
    return None


def _interface_dims(entity: EntityView, kind: str) -> tuple[Dimension, ...]:
    dims = list(_mm_dimensions(entity))
    if kind == "mounting_hole":
        footprint = entity.attrs.get("footprint")
        found = _HOLE_DIAMETER.search(footprint) if isinstance(footprint, str) else None
        if found:
            dims.append(Dimension("diameter", float(found.group(1)), "mm", f"[graph:{entity.id}]"))
    dims.extend(_position_dimensions(entity))
    return tuple(dims[:MAX_DIMENSIONS])


# ----------------------------------------------------------------- user-stated numbers


def _stated_dimensions(intent: str) -> tuple[Dimension, ...]:
    found = _STATED_SIZE.search(intent)
    if not found:
        return ()
    values = [g for g in found.groups() if g is not None]
    return tuple(Dimension(f"size_{i}", float(v), "mm", "[user]") for i, v in enumerate(values, 1))


def _constraints(intent: str, interfaces: Sequence[Candidate]) -> tuple[Dimension, ...]:
    out = [Dimension(name, value, unit, "[default]") for name, value, unit, _ in _DEFAULTS]
    if _BOARD_WORDS.search(intent):
        out.append(Dimension("pcb_thickness", _PCB_THICKNESS_MM, "mm", "[default]"))
    for size in dict.fromkeys(m.group(1) for m in _FASTENER.finditer(intent)):
        if size in _CLEARANCE_HOLE:
            name = f"m{size.replace('.', '_')}_clearance_hole"
            out.append(Dimension(name, _CLEARANCE_HOLE[size], "mm", "[default]"))
    return tuple(out)


# ----------------------------------------------------------------- unknowns


def _unknowns(
    intent: str,
    toolset: _Toolset,
    parts: Sequence[Candidate],
    interfaces: Sequence[Candidate],
    stated: Sequence[Dimension],
) -> tuple[Unknown, ...]:
    out: list[Unknown] = []
    targets = [p for p in parts if p.role == "target_part"]
    if not targets:
        out.append(
            Unknown(
                "target_part",
                "no part in the graph matches the intent; ask which part this attaches to",
                ask_user=True,
            )
        )
    for part in targets:
        if not part.dimensions:
            out.append(
                Unknown(
                    "part_geometry",
                    "the graph holds no dimensions for this part",
                    toolset.read_part,
                    subject=part.entity_id,
                )
            )
    holes = [i for i in interfaces if i.kind in ("mounting_hole", "mechanical_interface")]
    if targets and not holes:
        out.append(
            Unknown(
                "mounting_interface",
                "no mounting holes or faces are in the graph; hole positions and diameters "
                "are not known",
                toolset.read_part,
                subject=targets[0].entity_id,
            )
        )
    described_board = _BOARD_WORDS.search(intent) is not None
    if (
        _CARRIER_WORDS.search(intent) is not None
        and not any(p.role in ("module", "board") for p in parts)
        and len(stated) < 3
        and not described_board
    ):
        out.append(
            Unknown(
                "module_thickness",
                "the module's thickness is not stated or in the graph",
                ask_user=True,
            )
        )
    known_hole_diameter = any(d.name == "diameter" for i in holes for d in i.dimensions)
    if not _FASTENER.search(intent) and not known_hole_diameter:
        out.append(Unknown("fastener_size", "no fastener is named or measured", ask_user=True))
    return tuple(out)


def _procedure(cad_tool: CadTool, toolset: _Toolset) -> tuple[str, ...]:
    return (
        f"0. Use only the {cad_tool} CAD tools for mechanical parts, not another CAD source's "
        "tools (their parts are different files). Read a PCB the design must fit live with "
        "kicad.get_board_geometry (outline, mounting holes, connectors), and put it in the plan "
        "as a reference body (outline, thickness and mounting holes) so the dry run shows the "
        "fit: standoffs and screw holes must be coaxial with the board's mounting holes.",
        "1. Brief: this result. For an unknown marked ask_user, use a standard default when one "
        "fits (a clearance hole for the named or usual screw, a 1.6 mm board, a 3 mm plate), say "
        "so in one line and go on: the plan card shows it for approval. Ask the user only when "
        "no standard default settles it (which part it attaches to), one question at a time.",
        f"2. Live reads for each other unknown with its measure_with tool "
        f"({', '.join(toolset.read_part)}). Never guess a dimension.",
        "2b. A part that mounts onto an existing part (SOLUSDEV-332): import that part into the "
        "plan (import_step), read its holes (features.holes: center_mm, axis, fits) on the face it "
        "mounts to, sit the new part flush on that face (never inside the part, never floating), "
        "and put the new part's screw holes coaxial with those holes: the same positions and "
        "spacing, a clearance hole for the same fastener. A hole you add over solid material, or "
        "a plate that covers the part's holes without using one, cannot be screwed on.",
        "3. Write one DesignPlan using only provenance-tagged numbers.",
        *(
            (
                f'3b. Check it with {toolset.dry_run} with cad "{cad_tool}" (no card, nothing '
                "written): fix any interference with the part it mounts to, every fit problem "
                "(its `fit`: a hole that meets solid material, the part's holes covered and "
                "unused) and any loose sketch, then check again. A plan that does not fit is "
                "refused at the build.",
            )
            if toolset.dry_run
            else ()
        ),
        f"4. Call {toolset.build} once with the checked plan: the whole plan is one card.",
        f"5. Verify after the build: {toolset.clearance}, {toolset.measure[0]}, {toolset.view}.",
        "6. If something is wrong, propose a new DesignPlan (a new card); report what is true.",
    )


# ----------------------------------------------------------------- the brief


def _cad_tool(intent: str, entities: Sequence[EntityView]) -> CadTool:
    """The tool the user names, when they name exactly one; else the connected CAD source."""
    named = {m.group(1).lower() for m in _NAMED_TOOL.finditer(intent)}
    if named == {"freecad"}:
        return "freecad"
    if named == {"onshape"}:
        return "onshape"
    return "onshape" if any(e.source_connector == "onshape" for e in entities) else "freecad"


def build_brief(intent: str, entities: Sequence[EntityView]) -> DesignBrief:
    """Ground `intent` in the graph. Same inputs, same brief."""
    intent = clean_text(intent, MAX_INTENT)
    tokens = _intent_tokens(intent)
    cad_tool = _cad_tool(intent, entities)
    toolset = _TOOLSETS[cad_tool]

    matched: list[Candidate] = []
    interfaces: list[Candidate] = []
    for entity in entities:
        kind = _interface_kind(entity)
        if kind is not None and (entity.domain == "electrical" or _match(entity, tokens)[0]):
            found = _candidate(entity, "interface", 1.0, "interface by footprint or name", ())
            interfaces.append(_with_dims(found, kind, _interface_dims(entity, kind)))
            continue
        confidence, hits = _match(entity, tokens)
        if confidence >= MATCH_THRESHOLD:
            reason = "name/value matched: " + ", ".join(hits)
            matched.append(
                _candidate(entity, _part_role(entity), confidence, reason, _mm_dimensions(entity))
            )

    parts = tuple(
        sorted(matched, key=lambda c: (_ROLE_ORDER[c.role], -c.confidence, c.name))[:MAX_PARTS]
    )
    shown = tuple(interfaces[:MAX_INTERFACES]) if parts else ()
    stated = _stated_dimensions(intent)
    return DesignBrief(
        intent=intent,
        cad_tool=cad_tool,
        parts=parts,
        interfaces=shown,
        stated_dimensions=stated,
        unknowns=_unknowns(intent, toolset, parts, shown, stated),
        constraints=_constraints(intent, shown),
        procedure=_procedure(cad_tool, toolset),
    )


def _with_dims(candidate: Candidate, kind: str, dims: tuple[Dimension, ...]) -> Candidate:
    """The interface candidate: its `kind` is the interface kind, not the entity's."""
    return replace(candidate, kind=kind, dimensions=dims)


# ----------------------------------------------------------------- serialization


def _dim(d: Dimension) -> dict[str, Any]:
    return {"name": d.name, "value": d.value, "unit": d.unit, "provenance": d.provenance}


def _cand(c: Candidate) -> dict[str, Any]:
    return {
        "entity_id": c.entity_id,
        "name": c.name,
        "kind": c.kind,
        "role": c.role,
        "confidence": c.confidence,
        "reason": c.reason,
        "dimensions": [_dim(d) for d in c.dimensions],
    }


def _unk(u: Unknown) -> dict[str, Any]:
    out: dict[str, Any] = {
        "name": u.name,
        "why": u.why,
        "measure_with": list(u.measure_with),
        "ask_user": u.ask_user,
    }
    if u.subject is not None:
        out["subject"] = u.subject
    return out


def to_payload(brief: DesignBrief) -> dict[str, Any]:
    """The JSON-native value the tool returns."""
    return {
        "intent": brief.intent,
        "cad_tool": brief.cad_tool,
        "parts": [_cand(c) for c in brief.parts],
        "interfaces": [_cand(c) for c in brief.interfaces],
        "stated_dimensions": [_dim(d) for d in brief.stated_dimensions],
        "unknowns": [_unk(u) for u in brief.unknowns],
        "constraints": [
            {
                **_dim(d),
                "note": next(
                    (n for k, _, _, n in _DEFAULTS if k == d.name),
                    _PCB_NOTE
                    if d.name == "pcb_thickness"
                    else "fastener clearance hole (ISO 273 medium)",
                ),
            }
            for d in brief.constraints
        ],
        "procedure": list(brief.procedure),
    }
