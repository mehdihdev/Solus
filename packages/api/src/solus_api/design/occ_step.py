"""Reading a stored STEP export into named, located solids (ADR-047.2).

The export is untrusted: text over 64 MiB, more than 2000 solids, more than 10 000 assembly
nodes or an assembly nested past 32 levels is refused, and anything OpenCascade cannot read is a
`StepError` (the caller reports `export_unavailable`), never a crash. Pure: the only file is a
private temporary one OpenCascade needs to read from, removed on the way out; no name or geometry
is logged.
"""

from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from OCP.IFSelect import IFSelect_ReturnStatus
from OCP.STEPCAFControl import STEPCAFControl_Reader
from OCP.TCollection import TCollection_ExtendedString
from OCP.TDataStd import TDataStd_Name
from OCP.TDF import TDF_Label, TDF_LabelSequence
from OCP.TDocStd import TDocStd_Document
from OCP.TopLoc import TopLoc_Location
from OCP.XCAFApp import XCAFApp_Application
from OCP.XCAFDoc import XCAFDoc_DocumentTool

from solus_api.design import occ_geom as g

MAX_STEP_BYTES = 64 * 1024 * 1024
MAX_SOLIDS = 2000
MAX_DEPTH = 32
#: Every assembly node visited, shared instances counted each time: a DAG export reusing one
#: sub-assembly at every level would otherwise multiply work while staying under MAX_SOLIDS.
MAX_VISITS = 10_000
UNNAMED = "Unnamed"


class StepError(ValueError):
    """The export could not be read; the message is a fixed code, never content."""


@dataclass(frozen=True)
class StepPart:
    """One solid of the export under its part name, already in the export's world frame."""

    name: str
    shape: Any


def _label_name(label: Any) -> str:
    attribute = TDataStd_Name()
    if label.FindAttribute(TDataStd_Name.GetID_s(), attribute):
        text = str(attribute.Get().ToExtString()).strip()
        if text:
            return text
    return ""


def _transfer(path: Path) -> tuple[Any, Any]:
    document = TDocStd_Document(TCollection_ExtendedString("MDTV-XCAF"))
    XCAFApp_Application.GetApplication_s().InitDocument(document)
    reader = STEPCAFControl_Reader()
    reader.SetNameMode(True)
    try:
        if reader.ReadFile(str(path)) != IFSelect_ReturnStatus.IFSelect_RetDone:
            raise StepError("step_unreadable")
        reader.ChangeReader().SetSystemLengthUnit(1.0)  # millimetres, whatever the file says
        if not reader.Transfer(document):
            raise StepError("step_unreadable")
    except StepError:
        raise
    except Exception as error:  # OCCT raises bare Standard_Failure subclasses
        raise StepError("step_unreadable") from error
    return document, XCAFDoc_DocumentTool.ShapeTool_s(document.Main())


class _Walker:
    def __init__(self, tool: Any) -> None:
        self.tool = tool
        self.parts: list[StepPart] = []
        self.visits = 0

    def leaf(self, label: Any, name: str, location: Any) -> None:
        shape = self.tool.GetShape_s(label).Moved(location)
        for solid in g.solids_of(shape):
            if len(self.parts) >= MAX_SOLIDS:
                raise StepError("too_many_solids")
            self.parts.append(StepPart(name or UNNAMED, solid))

    def walk(self, label: Any, name: str, location: Any, depth: int) -> None:
        if depth > MAX_DEPTH:
            raise StepError("too_deep")
        self.visits += 1
        if self.visits > MAX_VISITS:
            raise StepError("too_many_nodes")
        if not self.tool.IsAssembly_s(label):
            self.leaf(label, name, location)
            return
        components = TDF_LabelSequence()
        self.tool.GetComponents_s(label, components)
        for index in range(1, components.Length() + 1):
            component = components.Value(index)
            referred = TDF_Label()
            self.tool.GetReferredShape_s(component, referred)
            placed = location.Multiplied(self.tool.GetLocation_s(component))
            own = _label_name(referred) or _label_name(component)
            self.walk(referred, own, placed, depth + 1)


def read_parts(step_text: str) -> list[StepPart]:
    """Every solid of `step_text` keyed by its part name, in export order."""
    if len(step_text) > MAX_STEP_BYTES or len(step_text.encode("utf-8", "replace")) > (
        MAX_STEP_BYTES
    ):
        raise StepError("too_large")
    with tempfile.TemporaryDirectory(prefix="solus-occ-") as tmp:
        path = Path(tmp) / "export.step"
        path.write_text(step_text, encoding="utf-8", errors="replace")
        document, tool = _transfer(path)
        roots = TDF_LabelSequence()
        tool.GetFreeShapes(roots)
        walker = _Walker(tool)
        try:
            for index in range(1, roots.Length() + 1):
                root = roots.Value(index)
                walker.walk(root, _label_name(root), TopLoc_Location(), 0)
        except StepError:
            raise
        except Exception as error:  # a malformed tree must not escape as a raw OCCT error
            raise StepError("step_unreadable") from error
        del document
    if not walker.parts:
        raise StepError("no_solids")
    return walker.parts
