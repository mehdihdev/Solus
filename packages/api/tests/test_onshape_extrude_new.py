"""SOLUSDEV-330: a blind NEW-body extrusion adds a part, verified and never replayed.

`extrude_cut` could only REMOVE material from one part, so SOL had no native way
to add geometry (two FSR pads) to a customer's Part Studio and detoured through
FeatureScript's throwaway sandbox. Same safeguards as the cut; NEW, no target.
"""

import copy
import json
import re
from typing import Any

import httpx
import pytest
import respx
from solus_api.connectors.contracts import ConnectorError, Credentials
from solus_api.connectors.onshape import OnshapeConnector
from solus_api.connectors.onshape_confirmation import PreviewBinding
from solus_api.connectors.onshape_cut import NEW_BODY_OPERATIONS
from test_onshape_cut import BASE, PARTS, SKETCH, tree

ARGS = {
    "document_id": "document",
    "workspace_id": "workspace",
    "element_id": "studio",
    "sketch_feature_id": "sketch1",
    "name": "FSR pad",
    "depth_mm": 0.5,
    "opposite_direction": False,
}
#: Verified live 2026-11-24 on a real Part Studio: NewBodyOperationType offers these.
LIVE_OPERATIONS = ["NEW", "ADD", "REMOVE", "INTERSECT"]


def specs(operations: list[str] | None = None) -> dict[str, Any]:
    parameters = []
    for identity, kind, enum, options in [
        ("bodyType", "Enum", "ExtendedToolBodyType", ["SOLID", "SURFACE", "THIN"]),
        ("operationType", "Enum", "NewBodyOperationType", operations or LIVE_OPERATIONS),
        ("endBound", "Enum", "BoundingType", ["BLIND", "THROUGH_ALL"]),
        ("entities", "Query", None, None),
        ("booleanScope", "Query", None, None),
        ("depth", "Quantity", None, None),
        ("oppositeDirection", "Boolean", None, None),
        ("defaultScope", "Boolean", None, None),
    ]:
        suffix = {"Enum": 171, "Query": 174, "Quantity": 173, "Boolean": 170}[kind]
        parameters.append(
            {
                "parameterId": identity,
                "btType": f"BTParameterSpec{kind}-{suffix}",
                **({"quantityType": "LENGTH"} if kind == "Quantity" else {}),
                **({"enumName": enum, "options": options, "namespace": ""} if enum else {}),
            }
        )
    return {"featureSpecs": [{"featureType": "extrude", "namespace": "", "parameters": parameters}]}


OPERATION = NEW_BODY_OPERATIONS[0]


async def run(args: dict[str, Any] | None = None, *, preview: bool = False) -> Any:
    connector = OnshapeConnector(client_id="fixture", client_secret="fixture")
    raw = ARGS if args is None else args
    async with connector.http(Credentials(token="fixture")) as client:
        assert OPERATION.preview is not None
        if preview:
            return await OPERATION.preview(connector, client, raw)
        rows = await OPERATION.preview(connector, client, raw)
        binding = PreviewBinding()
        binding.remember(raw, rows)
        with binding.execution(raw):
            return await OPERATION.run(connector, client, raw)


def reads(operations: list[str] | None = None) -> respx.Route:
    respx.get(re.compile(BASE.replace("/w/workspace/", "/m/[^/]+/") + "/featurespecs")).respond(
        200, json=specs(operations)
    )
    parts = respx.get(PARTS).respond(200, json=[{"partId": "JHD", "name": "Finger"}])
    respx.get(f"{BASE}/features").respond(200, json=tree())
    return parts


def test_the_tool_is_a_gated_write_with_a_strict_schema() -> None:
    assert OPERATION.name == "onshape.extrude_new"
    assert OPERATION.requires_confirmation and "write" in OPERATION.tags
    assert OPERATION.params["additionalProperties"] is False
    assert "part_id" not in OPERATION.params["properties"]


@respx.mock
async def test_preview_is_read_only_and_says_it_creates_a_new_part() -> None:
    reads()
    rows = await run(preview=True)
    text = str(rows).lower()
    for value in ("fsr pad", "sensor footprint", "sketch1", "0.5 mm", "before", "new part"):
        assert value in text
    assert all(call.request.method == "GET" for call in respx.calls)


@respx.mock
async def test_new_body_posts_new_without_a_target_and_returns_the_new_part() -> None:
    parts = reads()
    payloads: list[dict[str, Any]] = []

    def posted(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        payloads.append(payload)
        feature = {**payload["feature"], "featureId": "pad1"}
        respx.get(f"{BASE}/features").respond(200, json=tree([SKETCH, feature], "after"))
        parts.respond(
            200,
            json=[{"partId": "JHD", "name": "Finger"}, {"partId": "JKD", "name": "Part 2"}],
        )
        return httpx.Response(200, json={"feature": feature})

    post = respx.post(f"{BASE}/features").mock(side_effect=posted)
    result = await run()
    assert post.call_count == 1
    assert result == {
        "feature_id": "pad1",
        "name": "FSR pad",
        "feature_type": "extrude",
        "new_part_ids": ["JKD"],
    }
    payload = payloads[0]
    assert payload["sourceMicroversion"] == "before" and payload["rejectMicroversionSkew"] is True
    fields = {p["parameterId"]: p for p in payload["feature"]["parameters"]}
    assert fields["operationType"]["value"] == "NEW"
    assert fields["bodyType"]["value"] == "SOLID"
    assert fields["depth"]["expression"] == "0.5 mm"
    assert fields["entities"]["queries"] == [
        {
            "btType": "BTMIndividualSketchRegionQuery-140",
            "featureId": "sketch1",
            "filterInnerLoops": True,
        }
    ]
    assert "booleanScope" not in fields, "a new body merges into nothing"


@respx.mock
async def test_a_spec_without_new_is_refused_before_any_write() -> None:
    reads(["ADD", "REMOVE"])
    post = respx.post(f"{BASE}/features")
    with pytest.raises(ConnectorError):
        await run()
    assert post.call_count == 0


async def _approved_then_run(execute_args: dict[str, Any]) -> None:
    """Approve a preview of ARGS, then execute with `execute_args`."""
    connector = OnshapeConnector(client_id="fixture", client_secret="fixture")
    async with connector.http(Credentials(token="fixture")) as client:
        assert OPERATION.preview is not None
        rows = await OPERATION.preview(connector, client, ARGS)
        binding = PreviewBinding()
        binding.remember(ARGS, rows)
        with binding.execution(execute_args):
            await OPERATION.run(connector, client, execute_args)


@respx.mock
async def test_changed_arguments_after_approval_refuse_without_writing() -> None:
    """Security review H2: what runs must be exactly what the person approved."""
    reads()
    post = respx.post(f"{BASE}/features")
    with pytest.raises(ConnectorError):
        await _approved_then_run({**ARGS, "depth_mm": 50.0})
    assert post.call_count == 0


@respx.mock
async def test_a_model_changed_after_approval_refuses_without_writing() -> None:
    reads()
    post = respx.post(f"{BASE}/features")
    connector = OnshapeConnector(client_id="fixture", client_secret="fixture")
    async with connector.http(Credentials(token="fixture")) as client:
        assert OPERATION.preview is not None
        rows = await OPERATION.preview(connector, client, ARGS)
        binding = PreviewBinding()
        binding.remember(ARGS, rows)
        respx.get(f"{BASE}/features").respond(200, json=tree(micro="edited"))
        with pytest.raises(ConnectorError), binding.execution(ARGS):
            await OPERATION.run(connector, client, ARGS)
    assert post.call_count == 0


@respx.mock
async def test_a_verified_write_with_no_new_part_is_unverified_in_new_body_words() -> None:
    reads()

    def posted(request: httpx.Request) -> httpx.Response:
        feature = {**json.loads(request.content)["feature"], "featureId": "pad1"}
        respx.get(f"{BASE}/features").respond(200, json=tree([SKETCH, feature], "after"))
        return httpx.Response(200, json={"feature": feature})

    post = respx.post(f"{BASE}/features").mock(side_effect=posted)
    with pytest.raises(ConnectorError) as caught:
        await run()
    assert caught.value.code == "mutation_unverified"
    assert "cut" not in caught.value.message.lower()
    assert post.call_count == 1


@respx.mock
async def test_an_uncertain_write_is_unverified_and_never_replayed() -> None:
    reads()
    post = respx.post(f"{BASE}/features").respond(200, json={"feature": {}})
    with pytest.raises(ConnectorError) as caught:
        await run()
    assert caught.value.code == "mutation_unverified"
    assert post.call_count == 1


@pytest.mark.parametrize(
    "change",
    [
        {"part_id": "JHD"},
        {"depth_mm": 0},
        {"depth_mm": float("inf")},
        {"name": ""},
        {"sketch_feature_id": "../x"},
    ],
)
@respx.mock
async def test_bad_arguments_are_refused_before_any_read(change: dict[str, Any]) -> None:
    with pytest.raises(ConnectorError) as caught:
        await run({**copy.deepcopy(ARGS), **change}, preview=True)
    assert caught.value.code == "config_invalid"
    assert not respx.calls
