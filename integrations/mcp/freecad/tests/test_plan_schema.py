"""SOLUSDEV-331 T2 - `plan_schema.json` describes the same plan the validator accepts."""

import copy
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from ..solus.ops import models
from .plan_samples import all_golden_plans

SCHEMA_PATH = Path(__file__).resolve().parents[1] / "solus" / "ops" / "plan_schema.json"


def _schema() -> dict[str, Any]:
    loaded = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _walk(node: Any, path: str = "$"):  # type: ignore[no-untyped-def]
    yield path, node
    if isinstance(node, dict):
        for key, value in node.items():
            yield from _walk(value, f"{path}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _walk(value, f"{path}[{index}]")


def test_schema_declares_the_documented_limits() -> None:
    schema = _schema()
    assert schema["properties"]["schema_version"]["const"] == models.SCHEMA_VERSION
    ops = schema["properties"]["ops"]
    assert (ops["minItems"], ops["maxItems"]) == (1, models.MAX_OPS)
    assert schema["properties"]["title"] == {"$ref": "#/$defs/label"}
    assert schema["$defs"]["label"]["maxLength"] == models.MAX_LABEL
    assert schema["$defs"]["dim"] == {"type": "number", "minimum": 0.01, "maximum": 2000.0}
    assert schema["$defs"]["coord"] == {"type": "number", "minimum": -2000.0, "maximum": 2000.0}


def test_schema_knows_exactly_the_op_vocabulary() -> None:
    schema = _schema()
    names = {branch["properties"]["op"]["const"] for branch in schema["$defs"]["op"]["oneOf"]}
    assert names == set(models.OP_NAMES)


def test_every_object_in_the_schema_rejects_unknown_fields() -> None:
    schema = _schema()
    for path, node in _walk(schema):
        if isinstance(node, dict) and node.get("type") == "object":
            assert node.get("additionalProperties") is False, path


def test_schema_has_no_code_hatch() -> None:
    text = SCHEMA_PATH.read_text(encoding="utf-8").lower()
    for word in ("execute", "macro", "script", "eval"):
        assert not re.search(rf"\b{word}", text), word


@pytest.mark.parametrize(
    ("name", "data"), all_golden_plans(), ids=lambda v: v if isinstance(v, str) else ""
)
def test_golden_plans_satisfy_the_schema(name: str, data: dict[str, Any]) -> None:
    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.Draft202012Validator.check_schema(_schema())
    jsonschema.Draft202012Validator(_schema()).validate(data)


def test_the_schema_rejects_what_the_validator_rejects() -> None:
    jsonschema = pytest.importorskip("jsonschema")
    validator = jsonschema.Draft202012Validator(_schema())
    good = all_golden_plans()[0][1]
    mutations: list[Callable[[dict[str, Any]], object]] = [
        lambda p: p.__setitem__("run", "x"),
        lambda p: p["ops"][2].__setitem__("length_mm", 0),
        lambda p: p["ops"][2].__setitem__("length_mm", 2001),
        lambda p: p["ops"][0].__setitem__("op", "execute_code"),
        lambda p: p["ops"][0].__setitem__("id", "Bad Id"),
        lambda p: p.__setitem__("ops", []),
        lambda p: p["ops"][5]["face"].__setitem__("index", 3),
    ]
    for mutate in mutations:
        bad = copy.deepcopy(good)
        mutate(bad)
        assert not validator.is_valid(bad)
