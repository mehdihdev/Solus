"""Golden DesignPlan JSON dicts shared by the plan tests (SOLUSDEV-331 T2).

Plain dicts, exactly as an agent would send them. Each helper returns a FRESH deep copy, so a
test may mutate its plan freely.
"""

from __future__ import annotations

import copy
from typing import Any

Plan = dict[str, Any]


def _fresh(value: Plan) -> Plan:
    return copy.deepcopy(value)


_CAMERA_MOUNT: Plan = {
    "schema_version": 1,
    "title": "Wrist camera mount",
    "document": "WristMount",
    "ops": [
        {"id": "mount", "op": "body", "name": "Camera mount"},
        {
            "id": "base_sketch",
            "op": "sketch",
            "body": "mount",
            "support": {"plane": "XY"},
            "geometry": [{"type": "rect", "origin": [0, 0], "width": 40, "height": 30}],
        },
        {"id": "base", "op": "pad", "sketch": "base_sketch", "length_mm": 5},
        {
            "id": "lens_sketch",
            "op": "sketch",
            "body": "mount",
            "support": {"face": {"normal": [0, 0, 1], "near": [20, 15, 5]}},
            "geometry": [{"type": "circle", "center": [20, 15], "radius": 8}],
        },
        {"id": "lens", "op": "pocket", "sketch": "lens_sketch", "through_all": True},
        {
            "id": "screws",
            "op": "hole",
            "body": "mount",
            "face": {"normal": [0, 0, 1], "near": [5, 5, 5]},
            "positions": [[5, 5, 5], [35, 5, 5]],
            "diameter_mm": 3.2,
            "through_all": True,
            "counterbore": {"diameter_mm": 6, "depth_mm": 2},
        },
        {
            "id": "round",
            "op": "fillet",
            "body": "mount",
            "edges": [{"near": [0, 0, 2.5], "direction": [0, 0, 1]}],
            "radius_mm": 2,
        },
        {"id": "keep", "op": "save", "path": "cad/camera_mount.FCStd"},
    ],
}

_ENCLOSURE: Plan = {
    "schema_version": 1,
    "title": "PCB enclosure",
    "document": "Enclosure",
    "ops": [
        {"id": "pcb", "op": "import_step", "path": "cad/pcb.step", "name": "PCB"},
        {"id": "box", "op": "body", "name": "Box"},
        {
            "id": "box_sketch",
            "op": "sketch",
            "body": "box",
            "support": {"plane": "XY", "offset_mm": -2},
            "geometry": [{"type": "rect", "origin": [-2, -2], "width": 64, "height": 44}],
        },
        {"id": "box_pad", "op": "pad", "sketch": "box_sketch", "length_mm": 20},
        {
            "id": "cavity_sketch",
            "op": "sketch",
            "body": "box",
            "support": {"face": {"normal": [0, 0, 1], "near": [30, 20, 18]}},
            "geometry": [{"type": "rect", "origin": [0, 0], "width": 60, "height": 40}],
        },
        {"id": "cavity", "op": "pocket", "sketch": "cavity_sketch", "depth_mm": 16},
        {
            "id": "seat",
            "op": "place",
            "body": "pcb",
            "face": {"normal": [0, 0, -1], "near": [30, 20, 0]},
            "target": {"face": {"of": "cavity", "normal": [0, 0, 1], "near": [30, 20, 2]}},
            "offset_mm": 0.5,
            "rotation_deg": 90,
        },
        {
            "id": "edge_break",
            "op": "chamfer",
            "body": "box",
            "edges": [{"near": [-2, -2, 9], "direction": [0, 0, 1]}],
            "size_mm": 1,
        },
    ],
}

_SO101_EDIT: Plan = {
    "schema_version": 1,
    "title": "SO-101 wrist part edit",
    "document": "WristEdit",
    "ops": [
        {"id": "wrist", "op": "import_step", "path": "cad/so101/wrist.step", "name": "Wrist"},
        {
            "id": "slot_sketch",
            "op": "sketch",
            "body": "wrist",
            "support": {"face": {"normal": [0, 0, 1], "near": [15, 10, 12]}},
            "geometry": [{"type": "slot", "center": [15, 10], "length": 12, "width": 3.5}],
        },
        {"id": "slot", "op": "pocket", "sketch": "slot_sketch", "depth_mm": 4},
        {"id": "keep", "op": "save"},
    ],
}

_KITCHEN_SINK: Plan = {
    "schema_version": 1,
    "title": "Every op, geometry and constraint",
    "document": "Sink",
    "ops": [
        {"id": "b", "op": "body", "name": "Body", "label": "the body"},
        {
            "id": "s1",
            "op": "sketch",
            "body": "b",
            "support": {"plane": "XZ", "offset_mm": 1.5},
            "geometry": [
                {"type": "line", "id": "l1", "start": [0, 0], "end": [10, 0]},
                {"type": "line", "id": "l2", "start": [10, 0], "end": [10, 10]},
                {
                    "type": "arc",
                    "id": "a1",
                    "center": [10, 10],
                    "radius": 5,
                    "start_deg": 0,
                    "end_deg": 90,
                },
                {"type": "circle", "id": "c1", "center": [20, 5], "radius": 2},
                {"type": "circle", "id": "c2", "center": [30, 5], "radius": 2},
                {"type": "rect", "id": "r1", "origin": [40, 0], "width": 8, "height": 6},
                {
                    "type": "slot",
                    "id": "sl1",
                    "center": [60, 5],
                    "length": 12,
                    "width": 4,
                    "angle_deg": 30,
                },
            ],
            "constraints": [
                {"kind": "coincident", "refs": ["l1.end", "l2.start"]},
                {"kind": "horizontal", "refs": ["l1"]},
                {"kind": "vertical", "refs": ["l2"]},
                {"kind": "horizontal", "refs": ["c1.center", "c2.center"]},
                {"kind": "perpendicular", "refs": ["l1", "l2"]},
                {"kind": "parallel", "refs": ["r1.bottom", "r1.top"]},
                {"kind": "equal", "refs": ["c1", "c2"]},
                {"kind": "tangent", "refs": ["a1", "l2"]},
                {"kind": "fix", "refs": ["l1.start"]},
                {"kind": "radius", "refs": ["c1"], "value": 2},
                {"kind": "diameter", "refs": ["c2"], "value": 4},
                {"kind": "length", "refs": ["l1"], "value": 10},
                {"kind": "distance_x", "refs": ["c1.center", "c2.center"], "value": 10},
                {"kind": "distance_y", "refs": ["l1.start", "l2.end"], "value": 10},
                {"kind": "angle", "refs": ["l1", "l2"], "value": 90},
            ],
            "require_fully_constrained": False,
        },
        {
            "id": "p1",
            "op": "pad",
            "sketch": "s1",
            "length_mm": 12.5,
            "direction": "symmetric",
            "taper_deg": 3,
            "label": "main pad",
        },
        {
            "id": "k1",
            "op": "pocket",
            "sketch": "s1",
            "depth_mm": 2,
            "direction": "symmetric",
        },
        {
            "id": "h1",
            "op": "hole",
            "body": "b",
            "face": {"of": "p1", "normal": [0, 1, 0], "near": [0, 12.5, 0]},
            "positions": [[1, 12.5, 1]],
            "diameter_mm": 2,
            "depth_mm": 6,
            "counterbore": {"diameter_mm": 4, "depth_mm": 1},
        },
        {
            "id": "f1",
            "op": "fillet",
            "body": "b",
            "edges": [{"of": "p1", "near": [0, 0, 0], "within_mm": 2.5}],
            "radius_mm": 0.5,
        },
        {"id": "c3", "op": "chamfer", "body": "b", "edges": [{"near": [1, 1, 1]}], "size_mm": 0.25},
        {"id": "b2", "op": "body", "name": "Second", "existing": False},
        {
            "id": "pl",
            "op": "place",
            "body": "b2",
            "face": {"normal": [0, 0, -1], "near": [0, 0, 0]},
            "target": {"plane": "XY", "offset_mm": 3},
            "offset_mm": 1,
            "shift_mm": [1, 2, 3],
            "rotation_deg": -45,
        },
        {"id": "sv", "op": "save", "path": "cad/sink.FCStd"},
    ],
}


def camera_mount_plan() -> Plan:
    return _fresh(_CAMERA_MOUNT)


def enclosure_plan() -> Plan:
    return _fresh(_ENCLOSURE)


def so101_edit_plan() -> Plan:
    return _fresh(_SO101_EDIT)


def kitchen_sink_plan() -> Plan:
    return _fresh(_KITCHEN_SINK)


def all_golden_plans() -> list[tuple[str, Plan]]:
    return [
        ("camera_mount", camera_mount_plan()),
        ("enclosure", enclosure_plan()),
        ("so101_edit", so101_edit_plan()),
        ("kitchen_sink", kitchen_sink_plan()),
    ]
