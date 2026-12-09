"""SOLUSDEV-331 T2 - the DesignPlan IR dataclasses: frozen, strict, round-trippable.

The IR is pure stdlib (FreeCAD's bundled Python has no pydantic) and importable by both the fork
server and the add-on. `docs/api/freecad-development.md` section 3 is the contract.
"""

import dataclasses
import importlib
import json

import pytest
from solus_contracts.design import models
from solus_contracts.design.validate import parse_plan

from .plan_samples import all_golden_plans, kitchen_sink_plan


def _is_frozen_dataclass(value: object) -> bool:
    params = getattr(type(value), "__dataclass_params__", None)
    return dataclasses.is_dataclass(value) and params is not None and bool(params.frozen)


GOLDEN = [pytest.param(plan, id=name) for name, plan in all_golden_plans()]


def test_documented_limits_are_named_constants() -> None:
    assert models.SCHEMA_VERSION == 1
    assert models.MAX_OPS == 60
    assert models.MAX_GEOMETRY == 64
    assert models.MAX_CONSTRAINTS == 128
    assert models.MAX_POSITIONS == 32
    assert models.MAX_EDGES == 16
    assert models.MAX_PLAN_BYTES == 128 * 1024
    assert (models.DIM_MIN, models.DIM_MAX) == (0.01, 2000.0)
    assert models.COORD_MAX == 2000.0
    assert (models.MAX_LABEL, models.MAX_NAME, models.MAX_PATH) == (120, 64, 512)
    assert (models.MAX_ROWS, models.RESULT_ROW_RESERVE, models.MAX_PLAN_ROWS) == (40, 6, 34)


def test_the_op_vocabulary_is_exactly_the_documented_twelve() -> None:
    assert set(models.OP_NAMES) == {
        "body",
        "import_step",
        "sketch",
        "pad",
        "pocket",
        "hole",
        "fillet",
        "chamfer",
        "place",
        "save",
        "insert",
        "mate",
    }
    assert len(models.OP_NAMES) == 12


def test_no_op_can_run_code() -> None:
    """No op, field or class is named for code, macros or scripts: the vocabulary has no hatch."""
    names = {name.lower() for name in dir(models)}
    for word in ("exec", "eval", "macro", "script", "python", "shell"):
        assert not any(word in name for name in names), word


@pytest.mark.parametrize("data", GOLDEN)
def test_every_model_is_a_frozen_dataclass(data: dict[str, object]) -> None:
    plan = parse_plan(data)
    assert _is_frozen_dataclass(plan)
    for op in plan.ops:
        assert _is_frozen_dataclass(op)
        with pytest.raises(dataclasses.FrozenInstanceError):
            op.id = "other"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        plan.title = "x"  # type: ignore[misc]


def test_a_plan_is_immutable_all_the_way_down() -> None:
    plan = parse_plan(kitchen_sink_plan())
    assert isinstance(plan.ops, tuple)
    sketch = next(op for op in plan.ops if isinstance(op, models.Sketch))
    assert isinstance(sketch.geometry, tuple) and isinstance(sketch.constraints, tuple)
    circle = next(g for g in sketch.geometry if isinstance(g, models.Circle))
    assert isinstance(circle.center, tuple)
    hole = next(op for op in plan.ops if isinstance(op, models.Hole))
    assert isinstance(hole.positions, tuple) and isinstance(hole.positions[0], tuple)
    fillet = next(op for op in plan.ops if isinstance(op, models.Fillet))
    assert isinstance(fillet.edges, tuple)


@pytest.mark.parametrize("data", GOLDEN)
def test_to_dict_from_dict_round_trips(data: dict[str, object]) -> None:
    plan = parse_plan(data)
    again = parse_plan(plan.to_dict())
    assert again == plan
    assert again.to_dict() == plan.to_dict()


@pytest.mark.parametrize("data", GOLDEN)
def test_to_dict_is_plain_json(data: dict[str, object]) -> None:
    text = json.dumps(parse_plan(data).to_dict(), allow_nan=False, sort_keys=True)
    assert json.loads(text) == parse_plan(data).to_dict()


def test_to_dict_materialises_every_default() -> None:
    plan = parse_plan(
        {
            "schema_version": 1,
            "title": "t",
            "document": "D",
            "ops": [
                {"id": "b", "op": "body", "name": "B"},
                {
                    "id": "s",
                    "op": "sketch",
                    "body": "b",
                    "support": {"plane": "XY"},
                    "geometry": [{"type": "circle", "center": [0, 0], "radius": 1}],
                },
                {"id": "p", "op": "pad", "sketch": "s", "length_mm": 1},
            ],
        }
    )
    ops = plan.to_dict()["ops"]
    assert ops[0] == {"id": "b", "op": "body", "name": "B", "existing": False, "label": None}
    assert ops[1]["support"] == {"plane": "XY", "offset_mm": 0.0}
    assert ops[1]["constraints"] == []
    assert ops[1]["require_fully_constrained"] is False
    assert ops[1]["geometry"][0]["id"] == "g1"
    assert ops[2]["direction"] == "normal" and ops[2]["taper_deg"] == 0.0


def test_auto_geometry_ids_skip_explicit_ones() -> None:
    plan = parse_plan(
        {
            "schema_version": 1,
            "title": "t",
            "document": "D",
            "ops": [
                {"id": "b", "op": "body", "name": "B"},
                {
                    "id": "s",
                    "op": "sketch",
                    "body": "b",
                    "support": {"plane": "XY"},
                    "geometry": [
                        {"type": "circle", "center": [0, 0], "radius": 1},
                        {"type": "circle", "id": "g1", "center": [5, 0], "radius": 1},
                        {"type": "circle", "center": [9, 0], "radius": 1},
                    ],
                },
            ],
        }
    )
    sketch = plan.ops[1]
    assert isinstance(sketch, models.Sketch)
    assert [g.id for g in sketch.geometry] == ["g2", "g1", "g3"]


def test_integers_become_floats_and_booleans_stay_booleans() -> None:
    plan = parse_plan(kitchen_sink_plan())
    pad = next(op for op in plan.ops if isinstance(op, models.Pad))
    assert isinstance(pad.length_mm, float) and isinstance(pad.taper_deg, float)
    sketch = next(op for op in plan.ops if isinstance(op, models.Sketch))
    assert sketch.require_fully_constrained is False


def test_models_import_nothing_outside_the_standard_library() -> None:
    """FreeCAD's Python has no pydantic; the IR may use only stdlib and its own package."""
    for module_name in ("models", "validate", "rows", "fingerprint"):
        module = importlib.import_module(f"{models.__package__}.{module_name}")
        for value in vars(module).values():
            top = getattr(value, "__module__", "") or ""
            assert not top.startswith(("pydantic", "yaml", "mcp", "jsonschema")), (module_name, top)
        source = module.__file__ or ""
        text = open(source, encoding="utf-8").read()
        for banned in (
            "import pydantic",
            "from pydantic",
            "import yaml",
            "import mcp",
            "import FreeCAD",
        ):
            assert banned not in text, (module_name, banned)


def test_ops_modules_use_only_relative_imports_internally() -> None:
    """So the same contract works as `solus_contracts.design` and as `ops/` inside the add-on."""
    for module_name in ("models", "validate", "rows", "fingerprint"):
        module = importlib.import_module(f"{models.__package__}.{module_name}")
        text = open(module.__file__ or "", encoding="utf-8").read()
        assert "from solus" not in text and "import solus" not in text, module_name
        assert "freecad_solus" not in text and "integrations" not in text, module_name
