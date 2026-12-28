"""What a design report is made of, validated. All of it came from the person's own companion, so
it is untrusted: bounded here, and drawn as plain text by `sheets.py`. A part that could not be
made is None with its reason in `Report.why`; nothing is ever filled in."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Annotated, Any, Final, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from solus_api.agent.diagram.waveforms import Run

MAX_TEXT: Final = 400


def _plain(value: Any) -> Any:
    """Printable and bounded text; anything else is left for the type to refuse."""
    if not isinstance(value, str):
        return value
    return "".join(c if c.isprintable() else " " for c in value[:MAX_TEXT]).strip()


#: A parts-list row's references: a design can hold hundreds of one capacitor.
MAX_REFERENCES: Final = 4000


def _references(value: Any) -> Any:
    if isinstance(value, str) and len(value) > MAX_REFERENCES:
        raise ValueError("more references than a row takes")
    return " ".join(value.split()) if isinstance(value, str) else value


References = Annotated[str, BeforeValidator(_references)]
Text = Annotated[str, BeforeValidator(_plain)]
Millimetres = Annotated[float, Field(allow_inf_nan=False, ge=-1e5, le=1e5)]
Size = Annotated[float, Field(allow_inf_nan=False, gt=0, le=1e4)]
Count = Annotated[int, Field(ge=0, le=10_000_000)]


class _Part(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")


class TitleBlock(_Part):
    title: Text | None = None
    revision: Text | None = None
    date: Text | None = None
    company: Text | None = None


class PartRow(_Part):
    references: References
    quantity: Count | None = None
    value: Text | None = None
    footprint: Text | None = None
    not_fitted: bool = False
    manufacturer: Text | None = None
    part_number: Text | None = None


class Schematic(_Part):
    kicad_version: Text | None = None
    title_block: TitleBlock | None = None
    parts: tuple[PartRow, ...] | None = Field(default=None, max_length=500)


class BoardSize(_Part):
    width_mm: Size | None = None
    height_mm: Size | None = None
    thickness_mm: Size | None = None
    narrowest_track_mm: Size | None = None
    smallest_clearance_mm: Size | None = None
    smallest_drill_mm: Size | None = None


class HoleTool(_Part):
    diameter_mm: Size
    plated: bool | None = None
    used_for: Literal["via", "part"] | None = None
    #: [x, y] of a round hole or [x, y, x, y] of a slot, in the board file's own millimetres.
    hits: tuple[tuple[Millimetres, ...], ...] = Field(max_length=2000)


class Placement(_Part):
    reference: Text | None = None
    value: Text | None = None
    x_mm: Millimetres
    y_mm: Millimetres
    rotation_deg: Millimetres | None = None
    side: Literal["top", "bottom"]


class StackLayer(_Part):
    name: Text | None = None
    type: Text | None = None
    thickness_mm: Annotated[float, Field(allow_inf_nan=False, ge=0, le=100)] | None = None
    material: Text | None = None
    color: Text | None = None


class Build(_Part):
    copper_layers: Count
    stackup: tuple[StackLayer, ...] = Field(default=(), max_length=64)
    finish: Text | None = None
    title_block: TitleBlock | None = None


class Board(_Part):
    size: BoardSize = BoardSize()
    corner_mm: tuple[Millimetres, Millimetres] | None = None
    holes: tuple[HoleTool, ...] | None = Field(default=None, max_length=200)
    placements: tuple[Placement, ...] | None = Field(default=None, max_length=500)
    build: Build | None = None


class FindingItem(_Part):
    description: Text = ""


class Finding(_Part):
    severity: Text
    description: Text = ""
    items: tuple[FindingItem, ...] = Field(default=(), max_length=50)


class RuleCheck(_Part):
    """`check_erc` and `check_board_drc`, as far as a report states them."""

    checked: bool
    fingerprint: Text | None = None
    reason: Text | None = None
    errors: Count | None = None
    warnings: Count | None = None
    unconnected: Count | None = None
    parity_violations: Count | None = None
    schematic_parity_checked: bool = False
    violations: tuple[Finding, ...] = Field(default=(), max_length=5000)
    violations_truncated: bool = False
    ignored_checks: tuple[FindingItem, ...] = Field(default=(), max_length=500)


Section = Literal["schematic", "board", "simulation", "erc", "drc", "pictures"]


@dataclass(frozen=True, slots=True)
class Report:
    """Everything one report states. `why` says, per section, why it could not be made."""

    name: str
    made_on: date
    schematic: Schematic
    schematic_pdf: bytes
    has_board: bool = False
    board: Board | None = None
    board_pdf: bytes | None = None
    #: PNGs by view: isometric, top, bottom.
    pictures: dict[str, bytes] = field(default_factory=dict)
    run: Run | None = None
    erc: RuleCheck | None = None
    drc: RuleCheck | None = None
    why: dict[Section, str] = field(default_factory=dict)
    #: Facts KiCad did not deliver, by name.
    missing: tuple[str, ...] = ()
