"""Live and legacy parameter specifications index the same way, and a malformed or
ambiguous collection is refused whole before any value is typed against it.

The value typing itself lives in `onshape_add_feature` (test_onshape_add_feature.py).
"""

import copy
from typing import Any

import pytest
from solus_api.connectors.contracts import ConnectorError
from solus_api.connectors.onshape_ops import _parameter_specs_by_id


def _spec(identity: str = "enabled") -> dict[str, Any]:
    return {
        "parameterId": identity,
        "defaultValue": {"btType": "BTMParameterBoolean-144", "value": False},
    }


@pytest.mark.parametrize("wrapped", [False, True])
def test_live_parameter_specs_index_by_id_without_mutation(wrapped: bool) -> None:
    parameter = _spec()
    spec = {"parameters": [{"message": parameter} if wrapped else parameter]}
    before = copy.deepcopy(spec)
    assert _parameter_specs_by_id(spec) == {"enabled": parameter}
    assert spec == before


def test_legacy_parameter_specs_remain_supported() -> None:
    parameter = _spec()
    parameter.pop("parameterId")
    assert _parameter_specs_by_id({"parameterIdToSpec": {"enabled": parameter}}) == {
        "enabled": parameter
    }


@pytest.mark.parametrize(
    "spec",
    [
        {"parameters": None},
        {"parameters": {}},
        {"parameters": [None]},
        {"parameters": [{}]},
        {"parameters": [_spec("")]},
        {"parameters": [_spec(), _spec()]},
        {"parameters": [{"message": None}]},
        {"parameterIdToSpec": None},
        {"parameterIdToSpec": []},
        {"parameterIdToSpec": {"": _spec()}},
        {"parameterIdToSpec": {"enabled": None}},
        {"parameterIdToSpec": {"enabled": _spec("different")}},
        {"parameters": [_spec()], "parameterIdToSpec": {"enabled": _spec()}},
    ],
)
def test_malformed_or_ambiguous_complete_collection_is_refused(spec: dict[str, Any]) -> None:
    with pytest.raises(ConnectorError) as error:
        _parameter_specs_by_id(spec)
    assert error.value.code == "api_error"


def test_observed_empty_or_absent_collections_index_nothing() -> None:
    specs: tuple[dict[str, Any], ...] = ({}, {"parameters": []}, {"parameterIdToSpec": {}})
    for spec in specs:
        assert _parameter_specs_by_id(spec) == {}
