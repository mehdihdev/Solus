"""SLIDER, CYLINDRICAL, PLANAR and BALL mates are created only when they cannot move anything."""

import copy
import json
import math
import re
from typing import Any

import httpx
import pytest
import respx
from solus_api.connectors.contracts import ConnectorError, Credentials
from solus_api.connectors.onshape import OnshapeConnector
from solus_api.connectors.onshape_confirmation import PreviewBinding
from solus_api.connectors.onshape_mate_types import MATE_TYPE_OPERATIONS
from test_onshape_mates import ARGS, BASE, assembly, reads, specs, tree

SPECS = re.compile(BASE.replace("/w/workspace/", "/m/[^/]+/") + "/featurespecs")
TYPES = ("SLIDER", "CYLINDRICAL", "PLANAR", "BALL")
NAMES = {t: f"onshape.create_{t.lower()}_mate" for t in TYPES}


def cs(
    origin: tuple[float, float, float] = (0, 0, 0),
    *,
    angle_deg: float = 0,
    opposed: bool = True,
    tilt_deg: float = 0,
) -> dict[str, Any]:
    """A right-handed connector frame: Z up (or opposed), X turned by angle about Z."""
    c, s = math.cos(math.radians(angle_deg)), math.sin(math.radians(angle_deg))
    if tilt_deg:
        t, u = math.cos(math.radians(tilt_deg)), math.sin(math.radians(tilt_deg))
        return {"origin": list(origin), "xAxis": [1, 0, 0], "yAxis": [0, t, u], "zAxis": [0, -u, t]}
    if opposed:
        return {
            "origin": list(origin),
            "xAxis": [c, s, 0],
            "yAxis": [s, -c, 0],
            "zAxis": [0, 0, -1],
        }
    return {"origin": list(origin), "xAxis": [c, s, 0], "yAxis": [-s, c, 0], "zAxis": [0, 0, 1]}


def frames(second: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = assembly()
    root = payload["rootAssembly"]
    root["instances"].append({**root["instances"][0], "id": "part+2"})
    root["occurrences"].append({**root["occurrences"][0], "path": ["part+2"]})
    root["features"] = [
        {
            "id": identity,
            "featureType": "mateConnector",
            "suppressed": False,
            "featureData": {"occurrence": [f"part+{i + 1}"], "mateConnectorCS": frame},
        }
        for i, (identity, frame) in enumerate(
            (("connector_1", cs(opposed=False)), ("connector-2", second or cs()))
        )
    ]
    return payload


def live_specs(*, drop: str | None = None, offset: bool = True) -> dict[str, Any]:
    body = specs()
    params = body["featureSpecs"][1]["parameters"]
    params[0]["options"] = [o for o in ["FASTENED", "REVOLUTE", *TYPES] if o != drop]
    params[-1]["options"] = ["PLUS_X", "MINUS_X", "PLUS_Y", "MINUS_Y"]
    if offset:
        params.append(
            {
                "btType": "BTParameterSpecQuantity-173",
                "parameterId": "mateOffsetDistanceZ",
                "quantityType": "LENGTH",
            }
        )
    return body


def setup(second: dict[str, Any] | None = None, **spec: Any) -> None:
    reads()
    respx.get(BASE).respond(200, json=frames(second))
    respx.get(SPECS).respond(200, json=live_specs(**spec))


async def call(
    mate_type: str,
    changes: dict[str, Any] | None = None,
    *,
    preview: bool = False,
    bound: bool = True,
) -> Any:
    operation = next(op for op in MATE_TYPE_OPERATIONS if op.name == NAMES[mate_type])
    raw = copy.deepcopy({**ARGS[1], **(changes or {})})
    connector = OnshapeConnector(client_id="fixture", client_secret="fixture")
    async with connector.http(Credentials(token="fixture")) as client:
        assert operation.preview
        if preview:
            return await operation.preview(connector, client, raw)
        if not bound:
            return await operation.run(connector, client, raw)
        rows = await operation.preview(connector, client, raw)
        binding = PreviewBinding()
        binding.remember(raw, rows)
        with binding.execution(raw):
            return await operation.run(connector, client, raw)


def accept(captured: list[dict[str, Any]], moved: dict[str, Any] | None = None) -> respx.Route:
    def post(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["rejectMicroversionSkew"] is True
        feature = body["feature"]
        captured.append({p["parameterId"]: p for p in feature["parameters"]})
        feature["featureId"] = "joint_1"
        after = tree()
        after["features"].append(feature)
        after["featureStates"]["joint_1"] = {"featureStatus": "OK"}
        respx.get(f"{BASE}/features").respond(200, json=after)
        if moved is not None:
            respx.get(BASE).respond(200, json=moved)
        return httpx.Response(200, json={"feature": feature})

    return respx.post(f"{BASE}/features").mock(side_effect=post)


# One accepted geometry per type: the second connector frame and the call arguments.
ACCEPTED: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
    "SLIDER": (cs((0, 0, -0.05)), {}),
    "CYLINDRICAL": (cs((0, 0, -0.02), angle_deg=30), {"axial_offset_m": 0.02}),
    "PLANAR": (cs((0.03, 0.04, 0), angle_deg=30), {}),
    "BALL": (cs(tilt_deg=40), {}),
}


@pytest.mark.parametrize("mate_type", TYPES)
@respx.mock
async def test_accepted_geometry_posts_the_type_and_only_spec_parameters(mate_type: str) -> None:
    second, changes = ACCEPTED[mate_type]
    setup(second)
    preview = json.dumps(await call(mate_type, changes, preview=True))
    assert mate_type in preview and "preserv" in preview
    captured: list[dict[str, Any]] = []
    route = accept(captured)
    result = await call(mate_type, changes)
    assert route.call_count == 1
    assert result["feature_id"] == "joint_1" and result["pose_preserved"] is True
    params = captured[0]
    assert params["mateType"]["value"] == mate_type
    assert params["limitsEnabled"]["value"] is False
    assert params["functionalconnection"]["value"] is False
    assert params["primaryAxisAlignment"]["value"] is True
    assert set(params) <= {p["parameterId"] for p in live_specs()["featureSpecs"][1]["parameters"]}
    if mate_type == "CYLINDRICAL":
        assert params["mateOffsetEnabled"]["value"] is True
        assert float(params["mateOffsetDistanceZ"]["expression"][:-2]) == pytest.approx(0.02)
        assert result["axial_offset_m"] == pytest.approx(0.02)
    else:
        assert params["mateOffsetEnabled"]["value"] is False
    if mate_type == "PLANAR":
        assert float(params["mateOffsetDistanceZ"]["expression"][:-2]) == 0
    if mate_type in ("SLIDER", "BALL"):
        assert "mateOffsetDistanceZ" not in params
    if mate_type == "SLIDER":
        assert params["secondaryAxisAlignment"]["value"] == "PLUS_X"
        assert result["secondary_axis_alignment"] == "PLUS_X"


@respx.mock
async def test_slider_measures_quarter_turn_secondary_alignment() -> None:
    setup(cs((0, 0, 0.4), angle_deg=90))
    captured: list[dict[str, Any]] = []
    accept(captured)
    await call("SLIDER")
    assert captured[0]["secondaryAxisAlignment"]["value"] != "PLUS_X"


@respx.mock
async def test_cylindrical_same_direction_axes_unflip_primary_like_revolute() -> None:
    setup(cs(opposed=False))
    captured: list[dict[str, Any]] = []
    accept(captured)
    await call("CYLINDRICAL")
    assert captured[0]["primaryAxisAlignment"]["value"] is False
    assert captured[0]["mateOffsetEnabled"]["value"] is False


@respx.mock
async def test_planar_offset_matches_measured_normal_separation() -> None:
    setup(cs((0.03, 0, -0.01)))
    captured: list[dict[str, Any]] = []
    accept(captured)
    result = await call("PLANAR", {"axial_offset_m": 0.01})
    assert captured[0]["mateOffsetEnabled"]["value"] is True
    assert float(captured[0]["mateOffsetDistanceZ"]["expression"][:-2]) == pytest.approx(0.01)
    assert result["axial_offset_m"] == pytest.approx(0.01)


REFUSED: list[tuple[str, dict[str, Any], dict[str, Any]]] = [
    ("SLIDER", cs((0.01, 0, 0)), {}),  # origins off the shared Z line
    ("SLIDER", cs(opposed=False), {}),  # Z axes not opposed
    ("SLIDER", cs(angle_deg=45), {}),  # no native quarter-turn secondary
    ("SLIDER", cs(tilt_deg=10), {}),  # Z axes not collinear
    ("CYLINDRICAL", cs((0.01, 0, 0)), {}),  # not coaxial
    ("CYLINDRICAL", cs((0, 0, -0.02)), {}),  # separated, no offset given
    ("CYLINDRICAL", cs((0, 0, -0.02)), {"axial_offset_m": 0.03}),  # wrong offset
    ("PLANAR", cs((0.01, 0, -0.02)), {}),  # not coplanar
    ("PLANAR", cs((0.01, 0, -0.02)), {"axial_offset_m": -0.02}),  # wrong offset sign
    ("PLANAR", cs(opposed=False), {}),  # Z axes not opposed
    ("PLANAR", cs(tilt_deg=5), {}),  # planes not parallel
    ("BALL", cs((0, 0.001, 0)), {}),  # centers apart
    ("BALL", cs(), {"axial_offset_m": 0.0}),  # ball takes no offset
]


@pytest.mark.parametrize(("mate_type", "second", "changes"), REFUSED)
@respx.mock
async def test_unsatisfied_geometry_refused_before_any_write(
    mate_type: str, second: dict[str, Any], changes: dict[str, Any]
) -> None:
    setup(second)
    route = respx.post(f"{BASE}/features").respond(500)
    with pytest.raises(ConnectorError) as error:
        await call(mate_type, changes)
    assert error.value.code == "config_invalid"
    assert route.call_count == 0
    assert all(row.request.method == "GET" for row in respx.calls)


@pytest.mark.parametrize("mate_type", ["SLIDER", "CYLINDRICAL", "PLANAR"])
@respx.mock
async def test_geometry_refusal_points_at_move_instance(mate_type: str) -> None:
    setup(cs((0.01, 0.01, 0.01), tilt_deg=20))
    with pytest.raises(ConnectorError, match="onshape.move_instance"):
        await call(mate_type, preview=True)


@pytest.mark.parametrize("mate_type", TYPES)
@respx.mock
async def test_live_spec_without_the_mate_type_refuses(mate_type: str) -> None:
    setup(ACCEPTED[mate_type][0], drop=mate_type)
    with pytest.raises(ConnectorError):
        await call(mate_type, ACCEPTED[mate_type][1])
    assert all(row.request.method == "GET" for row in respx.calls)


@pytest.mark.parametrize("mate_type", ["CYLINDRICAL", "PLANAR"])
@respx.mock
async def test_offset_types_require_the_live_offset_parameter(mate_type: str) -> None:
    setup(ACCEPTED[mate_type][0], offset=False)
    with pytest.raises(ConnectorError):
        await call(mate_type, ACCEPTED[mate_type][1], preview=True)


@pytest.mark.parametrize("mate_type", ["SLIDER", "BALL"])
@respx.mock
async def test_offsetless_types_do_not_need_the_offset_parameter(mate_type: str) -> None:
    setup(ACCEPTED[mate_type][0], offset=False)
    assert await call(mate_type, preview=True)


@pytest.mark.parametrize("mate_type", TYPES)
@respx.mock
async def test_changed_root_after_preview_is_stale_without_post(mate_type: str) -> None:
    second, changes = ACCEPTED[mate_type]
    setup(second)
    original = frames(second)
    changed = copy.deepcopy(original)
    for occurrence in changed["rootAssembly"]["occurrences"]:
        occurrence["transform"][3] = 0.01
    respx.get(BASE).mock(
        side_effect=[httpx.Response(200, json=original), httpx.Response(200, json=changed)]
    )
    with pytest.raises(ConnectorError) as error:
        await call(mate_type, changes)
    assert error.value.code == "stale_state"
    assert all(row.request.method == "GET" for row in respx.calls)


@pytest.mark.parametrize("mate_type", TYPES)
@respx.mock
async def test_uncertain_post_is_unverified_after_one_post(mate_type: str) -> None:
    second, changes = ACCEPTED[mate_type]
    setup(second)
    route = respx.post(f"{BASE}/features").respond(401)
    with pytest.raises(ConnectorError) as error:
        await call(mate_type, changes)
    assert error.value.code == "mutation_unverified"
    assert route.call_count == 1


@pytest.mark.parametrize("mate_type", TYPES)
@respx.mock
async def test_moved_pose_on_readback_is_unverified(mate_type: str) -> None:
    second, changes = ACCEPTED[mate_type]
    setup(second)
    moved = frames(second)
    moved["rootAssembly"]["occurrences"][1]["transform"][7] += 0.001
    route = accept([], moved)
    with pytest.raises(ConnectorError) as error:
        await call(mate_type, changes)
    assert error.value.code == "mutation_unverified"
    assert route.call_count == 1


@pytest.mark.parametrize("mate_type", TYPES)
@respx.mock
async def test_wrong_type_on_readback_is_unverified(mate_type: str) -> None:
    second, changes = ACCEPTED[mate_type]
    setup(second)

    def post(request: httpx.Request) -> httpx.Response:
        feature = json.loads(request.content)["feature"]
        feature["featureId"] = "joint_1"
        observed = copy.deepcopy(feature)
        next(p for p in observed["parameters"] if p["parameterId"] == "mateType")["value"] = (
            "FASTENED"
        )
        after = tree()
        after["features"].append(observed)
        after["featureStates"]["joint_1"] = {"featureStatus": "OK"}
        respx.get(f"{BASE}/features").respond(200, json=after)
        return httpx.Response(200, json={"feature": feature})

    route = respx.post(f"{BASE}/features").mock(side_effect=post)
    with pytest.raises(ConnectorError) as error:
        await call(mate_type, changes)
    assert error.value.code == "mutation_unverified"
    assert route.call_count == 1


@pytest.mark.parametrize("mate_type", TYPES)
@respx.mock
async def test_execution_requires_bound_preview(mate_type: str) -> None:
    setup(ACCEPTED[mate_type][0])
    with pytest.raises(ConnectorError, match="approved"):
        await call(mate_type, ACCEPTED[mate_type][1], bound=False)
    assert all(row.request.method == "GET" for row in respx.calls)


@pytest.mark.parametrize("mate_type", TYPES)
@pytest.mark.parametrize(
    "bad",
    [
        {"unknown": 1},
        {"mate_type": "FASTENED"},
        {"second_connector_id": "connector_1"},
        {"axial_offset_m": float("nan")},
        {"axial_offset_m": 501.0},
    ],
)
@respx.mock
async def test_invalid_arguments_rejected_before_io(mate_type: str, bad: dict[str, Any]) -> None:
    with pytest.raises(ConnectorError):
        await call(mate_type, bad, preview=True)
    assert not respx.calls


def test_operations_are_confirmed_writes_that_teach_the_snap_then_mate_recipe() -> None:
    assert [op.name for op in MATE_TYPE_OPERATIONS] == [NAMES[t] for t in TYPES]
    for operation in MATE_TYPE_OPERATIONS:
        assert operation.requires_confirmation and operation.preview is not None
        assert "write" in operation.tags
        assert "onshape.move_instance" in operation.description
        assert "connector" in operation.description
        assert len(operation.description) <= 400


def test_measurement_refuses_shared_or_parent_occurrences_and_unknown_types() -> None:
    from solus_api.connectors.onshape_mate_types import measure_mate_type
    from solus_api.connectors.onshape_mates import FastenedMateArgs

    args = FastenedMateArgs.model_validate({k: v for k, v in ARGS[1].items() if k != "_documents"})
    shared = frames()["rootAssembly"]
    shared["features"][1]["featureData"]["occurrence"] = ["part+1"]
    parent = frames()["rootAssembly"]
    parent["occurrences"].append({**parent["occurrences"][0], "path": ["part+1", "child"]})
    for root in (shared, parent):
        with pytest.raises(ConnectorError) as error:
            measure_mate_type(root, "BALL", args)
        assert error.value.code == "config_invalid"
    with pytest.raises(ConnectorError):
        measure_mate_type(frames()["rootAssembly"], "FASTENED", args)
    broken = frames()["rootAssembly"]
    broken["occurrences"][0]["transform"] = [2] * 16
    with pytest.raises(ConnectorError) as error:
        measure_mate_type(broken, "CYLINDRICAL", args)
    assert error.value.code != "config_invalid"
