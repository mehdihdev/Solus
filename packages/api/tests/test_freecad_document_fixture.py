"""Shared builders for the FreeCAD connector tests (SOLUSDEV-331 T6). No tests here.

A real `.FCStd` is a zip whose `Document.xml` lists the objects and their properties. These
helpers write a small but structurally faithful `Document.xml` (the FreeCAD 1.0 layout) and zip it
in memory at test time, so no binary blob is committed.
"""

from __future__ import annotations

import base64
import io
import zipfile
from dataclasses import dataclass, field
from xml.sax.saxutils import quoteattr


@dataclass(frozen=True)
class Obj:
    name: str
    type_id: str
    label: str | None = None
    base: tuple[float, float, float] | None = None
    #: Quaternion (x, y, z, w) as FreeCAD writes it (Q0..Q3).
    quat: tuple[float, float, float, float] | None = None
    group: tuple[str, ...] = ()
    tip: str | None = None
    base_feature: str | None = None
    linked: str | None = None
    extra: dict[str, str] = field(default_factory=dict)


def _link(value: str | None) -> str:
    return f'<Link value="{value or ""}"/>'


def _object_data(obj: Obj) -> str:
    props = [
        '<Property name="Label" type="App::PropertyString">'
        f"<String value={quoteattr(obj.label or obj.name)}/></Property>"
    ]
    if obj.base is not None or obj.quat is not None:
        px, py, pz = obj.base or (0.0, 0.0, 0.0)
        q0, q1, q2, q3 = obj.quat or (0.0, 0.0, 0.0, 1.0)
        props.append(
            '<Property name="Placement" type="App::PropertyPlacement">'
            f'<PropertyPlacement Px="{px}" Py="{py}" Pz="{pz}" '
            f'Q0="{q0}" Q1="{q1}" Q2="{q2}" Q3="{q3}" A="0" Ox="0" Oy="0" Oz="1"/></Property>'
        )
    if obj.group:
        links = "".join(_link(member) for member in obj.group)
        props.append(
            '<Property name="Group" type="App::PropertyLinkList">'
            f'<LinkList count="{len(obj.group)}">{links}</LinkList></Property>'
        )
    if obj.tip is not None:
        props.append(f'<Property name="Tip" type="App::PropertyLink">{_link(obj.tip)}</Property>')
    if obj.base_feature is not None:
        props.append(
            '<Property name="BaseFeature" type="App::PropertyLink">'
            f"{_link(obj.base_feature)}</Property>"
        )
    if obj.linked is not None:
        props.append(
            '<Property name="LinkedObject" type="App::PropertyXLink">'
            f"{_link(obj.linked)}</Property>"
        )
    for key, value in obj.extra.items():
        props.append(
            f'<Property name={quoteattr(key)} type="App::PropertyString">'
            f"<String value={quoteattr(value)}/></Property>"
        )
    return (
        f"<Object name={quoteattr(obj.name)} Touched=\"0\"><Properties Count=\"{len(props)}\">"
        + "".join(props)
        + "</Properties></Object>"
    )


def document_xml(objects: list[Obj], *, prolog: str = "") -> str:
    declared = "".join(
        f"<Object type={quoteattr(o.type_id)} name={quoteattr(o.name)} id=\"{i}\"/>"
        for i, o in enumerate(objects, 1)
    )
    data = "".join(_object_data(o) for o in objects)
    return (
        '<?xml version="1.0" encoding="utf-8" standalone="yes" ?>'
        f'{prolog}<Document SchemaVersion="4" ProgramVersion="1.0.0" FileVersion="1">'
        '<Properties Count="0"/>'
        f'<Objects Count="{len(objects)}">{declared}</Objects>'
        f'<ObjectData Count="{len(objects)}">{data}</ObjectData></Document>'
    )


def fcstd_bytes(xml: str, extra: dict[str, bytes] | None = None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("Document.xml", xml)
        archive.writestr("GuiDocument.xml", "<Document/>")
        for name, payload in (extra or {}).items():
            archive.writestr(name, payload)
    return buffer.getvalue()


def fcstd_b64(xml: str, extra: dict[str, bytes] | None = None) -> str:
    return base64.b64encode(fcstd_bytes(xml, extra)).decode("ascii")


#: A 90 degree rotation about Z, as the quaternion FreeCAD stores (x, y, z, w).
QUAT_Z90 = (0.0, 0.0, 0.7071067811865476, 0.7071067811865476)

MOUNT = [
    Obj("Origin", "App::Origin", group=("X_Axis", "Y_Axis", "Z_Axis")),
    Obj("X_Axis", "App::Line"),
    Obj("Y_Axis", "App::Line"),
    Obj("Z_Axis", "App::Line"),
    Obj(
        "Mount",
        "App::Part",
        label="Wrist mount",
        base=(10.0, 0.0, 0.0),
        quat=QUAT_Z90,
        group=("Origin", "Body"),
    ),
    Obj(
        "Body",
        "PartDesign::Body",
        label="Plate",
        base=(0.0, 0.0, 0.0),
        group=("Sketch", "Pad", "Pocket"),
        tip="Pocket",
    ),
    Obj("Sketch", "Sketcher::SketchObject", base=(0.0, 0.0, 0.0)),
    Obj("Pad", "PartDesign::Pad", label="Plate pad"),
    Obj("Pocket", "PartDesign::Pocket", label="Screw hole", base_feature="Pad"),
    Obj("Spare", "Part::Feature", label="Spacer", base=(1.0, 2.0, 3.0)),
    Obj("Instance", "App::Link", label="Plate copy", base=(50.0, 0.0, 0.0), linked="Body"),
]
