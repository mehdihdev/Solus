"""STEP fixtures for the local OpenCascade preview tests (SOLUSDEV-331 T3).

Shapes are made with OCP and written through XCAF, so names and assembly transforms round-trip
exactly the way an Onshape export carries them. Test data only."""

from __future__ import annotations

import math
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from OCP.BRep import BRep_Builder
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakePrism
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec
from OCP.STEPCAFControl import STEPCAFControl_Writer
from OCP.STEPControl import STEPControl_AsIs
from OCP.TCollection import TCollection_ExtendedString
from OCP.TDataStd import TDataStd_Name
from OCP.TDF import TDF_Label, TDF_LabelSequence
from OCP.TDocStd import TDocStd_Document
from OCP.TopAbs import TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS, TopoDS_Compound
from OCP.XCAFApp import XCAFApp_Application
from OCP.XCAFDoc import XCAFDoc_DocumentTool

Vec = tuple[float, float, float]


def box(origin: Vec, size: Vec) -> Any:
    return BRepPrimAPI_MakeBox(gp_Pnt(*origin), *size).Shape()


def cylinder(base: Vec, axis: Vec, radius: float, height: float) -> Any:
    placement = gp_Ax2(gp_Pnt(*base), gp_Dir(*axis))
    return BRepPrimAPI_MakeCylinder(placement, radius, height).Shape()


def _one_solid(shape: Any) -> Any:
    """The single solid of a boolean result (which OCP returns wrapped in a compound)."""
    walk = TopExp_Explorer(shape, TopAbs_SOLID)
    return TopoDS.Solid_s(walk.Current())


def drilled(solid: Any, base: Vec, axis: Vec, radius: float, height: float) -> Any:
    return _one_solid(BRepAlgoAPI_Cut(solid, cylinder(base, axis, radius, height)).Shape())


def slotted_block() -> Any:
    """A 40 x 30 x 12 block with a 1 mm wide slot across the middle of its top: two coplanar top
    faces both 0.5 mm from (20, 15, 12)."""
    return _one_solid(
        BRepAlgoAPI_Cut(box((0, 0, 0), (40, 30, 12)), box((19.5, -1, 6), (1, 32, 7))).Shape()
    )


def boss_block() -> Any:
    """A 40 x 30 x 12 block with a 6 mm cylindrical boss standing on top (a convex cylinder)."""
    return _one_solid(
        BRepAlgoAPI_Fuse(
            box((0, 0, 0), (40, 30, 12)), cylinder((20, 15, 12), (0, 0, 1), 3.0, 5.0)
        ).Shape()
    )


def hex_prism(centre: Vec, across_flats: float, height: float) -> Any:
    """A hexagonal prism standing on `centre` (z up), for cutting nut recesses."""
    radius = across_flats / math.sqrt(3.0)
    polygon = BRepBuilderAPI_MakePolygon()
    for k in range(6):
        angle = math.radians(60 * k)
        polygon.Add(
            gp_Pnt(
                centre[0] + radius * math.cos(angle),
                centre[1] + radius * math.sin(angle),
                centre[2],
            )
        )
    polygon.Close()
    face = BRepBuilderAPI_MakeFace(polygon.Wire(), True).Face()
    return BRepPrimAPI_MakePrism(face, gp_Vec(0, 0, height)).Shape()


def recessed(solid: Any, tool: Any) -> Any:
    return _one_solid(BRepAlgoAPI_Cut(solid, tool).Shape())


def _document() -> tuple[Any, Any]:
    app = XCAFApp_Application.GetApplication_s()
    doc = TDocStd_Document(TCollection_ExtendedString("MDTV-XCAF"))
    app.InitDocument(doc)
    return doc, XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())


def _name(label: Any, name: str) -> None:
    TDataStd_Name.Set_s(label, TCollection_ExtendedString(name))


def _write(doc: Any) -> str:
    with tempfile.TemporaryDirectory(prefix="solus-occ-fixture-") as tmp:
        path = Path(tmp) / "fixture.step"
        writer = STEPCAFControl_Writer()
        writer.SetNameMode(True)
        writer.Transfer(doc, STEPControl_AsIs)
        writer.Write(str(path))
        return path.read_text(encoding="utf-8", errors="replace")


def step_of(parts: dict[str, Any]) -> str:
    """A Part Studio export: one named free solid per part."""
    doc, tool = _document()
    for name, shape in parts.items():
        _name(tool.AddShape(shape, False), name)
    return _write(doc)


def assembly_step_of(instances: Sequence[tuple[str, Any, Vec]]) -> str:
    """An Assembly export: one root with a named instance per `(part name, shape, translation)`."""
    doc, tool = _document()
    compound = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(compound)
    for _part, shape, offset in instances:
        move = gp_Trsf()
        move.SetTranslation(gp_Vec(*offset))
        builder.Add(compound, shape.Moved(TopLoc_Location(move)))
    root = tool.AddShape(compound, True, True)
    _name(root, "Assembly")
    components = TDF_LabelSequence()
    tool.GetComponents_s(root, components)
    for index, (part_name, _shape, _offset) in enumerate(instances, start=1):
        referred = TDF_Label()
        tool.GetReferredShape_s(components.Value(index), referred)
        _name(referred, part_name)
    return _write(doc)
