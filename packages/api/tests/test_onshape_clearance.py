"""onshape.check_clearance: does one assembled part clear its neighbours at this pose?"""

import copy
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from solus_api.connectors.contracts import ConnectorError
from solus_api.connectors.onshape import OnshapeConnector
from solus_api.connectors.onshape_ops import operation_by_name

ARGS: dict[str, Any] = {
    "document_id": "doc",
    "workspace_id": "ws",
    "element_id": "assembly",
    "instance_id": "bracket",
    "against": ["finger+1", "finger/2"],
    "_documents": ["doc"],
}


def translation(x_mm: float, y_mm: float = 0.0, z_mm: float = 0.0) -> list[float]:
    return [1, 0, 0, x_mm / 1000, 0, 1, 0, y_mm / 1000, 0, 0, 1, z_mm / 1000, 0, 0, 0, 1]


def root(poses: dict[str, list[float]] | None = None) -> dict[str, Any]:
    placed = poses or {
        "bracket": translation(0),
        "finger+1": translation(30),
        "finger/2": translation(5),
    }
    parts = {"bracket": "JLD", "finger+1": "KFPB", "finger/2": "KFPB"}
    return {
        "rootAssembly": {
            "documentMicroversion": "rev1",
            "configuration": "default",
            "instances": [
                {
                    "id": identity,
                    "name": f"{identity} <1>",
                    "type": "Part",
                    "suppressed": False,
                    "configuration": "default",
                    "documentId": "doc",
                    "elementId": "studio",
                    "documentMicroversion": "pinned",
                    "partId": part,
                }
                for identity, part in parts.items()
            ],
            "occurrences": [
                {"path": [identity], "transform": pose} for identity, pose in placed.items()
            ],
        }
    }


#: Part Studio boxes in metres: the bracket is 20 mm wide, each finger 10 mm.
BOXES = {
    "JLD": {"lowX": 0, "lowY": 0, "lowZ": 0, "highX": 0.02, "highY": 0.01, "highZ": 0.003},
    "KFPB": {"lowX": 0, "lowY": 0, "lowZ": 0, "highX": 0.01, "highY": 0.01, "highZ": 0.01},
}


def setup(root_value: dict[str, Any] | None = None) -> OnshapeConnector:
    subject = OnshapeConnector(client_id="id", client_secret="secret")
    tree = root_value or root()

    def answer(client: Any, path: str, **_: Any) -> Any:
        if path.endswith("/boundingboxes"):
            return copy.deepcopy(BOXES[path.split("/partid/")[1].split("/")[0]])
        return copy.deepcopy(tree)

    subject.get_json = AsyncMock(side_effect=answer)  # type: ignore[method-assign]
    return subject


async def check(subject: OnshapeConnector, **options: Any) -> Any:
    operation = operation_by_name("onshape.check_clearance")
    assert operation is not None, "SOL needs a clearance check"
    assert "read" in operation.tags and not operation.requires_confirmation
    async with httpx.AsyncClient() as client:
        return await operation.run(subject, client, {**ARGS, **options})


async def test_a_part_beyond_the_subject_is_clear_by_its_gap_in_mm() -> None:
    result = await check(setup())
    far = next(r for r in result["results"] if r["instance_id"] == "finger+1")
    assert far["verdict"] == "clear"
    assert far["gap_mm"] == pytest.approx(10.0)
    assert far["overlap_mm"] is None
    assert far["name"] == "finger+1 <1>"
    assert result["units"] == "mm"


async def test_overlapping_boxes_are_possible_contact_not_proof() -> None:
    result = await check(setup())
    near = next(r for r in result["results"] if r["instance_id"] == "finger/2")
    assert near["verdict"] == "boxes_overlap"
    assert near["gap_mm"] is None
    assert near["overlap_mm"] == pytest.approx([10.0, 10.0, 3.0])
    assert result["clear_of_all"] is False
    assert "not proven" in result["method"]


async def test_the_assembly_pose_moves_each_box() -> None:
    poses = {
        "bracket": translation(0),
        "finger+1": translation(0, 0, 50),
        "finger/2": translation(0, -40),
    }
    result = await check(setup(root(poses)))
    gaps = {r["instance_id"]: r["gap_mm"] for r in result["results"]}
    assert gaps == {"finger+1": pytest.approx(47.0), "finger/2": pytest.approx(30.0)}
    assert result["clear_of_all"] is True
    assert result["subject"]["box"]["max"] == pytest.approx([20.0, 10.0, 3.0])


async def test_a_rotated_part_is_boxed_by_its_rotated_corners() -> None:
    quarter_turn_z = [0, -1, 0, 0.1, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
    poses = {"bracket": quarter_turn_z, "finger+1": translation(30), "finger/2": translation(5)}
    result = await check(setup(root(poses)))
    box = result["subject"]["box"]
    assert box["min"] == pytest.approx([90.0, 0.0, 0.0])
    assert box["max"] == pytest.approx([100.0, 20.0, 3.0])


async def test_each_part_is_bounded_once_however_many_instances_share_it() -> None:
    subject = setup()
    await check(subject)
    paths = [call.args[1] for call in subject.get_json.await_args_list]  # type: ignore[attr-defined]
    bounds = [p for p in paths if p.endswith("/boundingboxes")]
    assert len(bounds) == 2
    assert all("/m/pinned/" in p for p in bounds), "bounded at the revision the assembly uses"


@pytest.mark.parametrize(
    "change",
    [
        {"against": []},
        {"against": ["finger+1", "finger+1"]},
        {"against": ["bracket"]},
        {"against": [f"p{i}" for i in range(9)]},
        {"instance_id": "../etc"},
        {"project_id": "other"},
    ],
)
async def test_bad_arguments_are_refused_before_any_read(change: dict[str, Any]) -> None:
    subject = setup()
    with pytest.raises(ConnectorError) as error:
        await check(subject, **change)
    assert error.value.code == "config_invalid"
    assert subject.get_json.await_count == 0  # type: ignore[attr-defined]


async def test_an_instance_absent_from_the_assembly_is_not_found() -> None:
    with pytest.raises(ConnectorError) as error:
        await check(setup(), against=["ghost"])
    assert error.value.code == "not_found"


async def test_an_untracked_donor_document_is_refused() -> None:
    with pytest.raises(ConnectorError) as error:
        await check(setup(), _documents=["elsewhere"])
    assert error.value.code == "not_found"


async def test_a_suppressed_instance_cannot_be_compared() -> None:
    tree = root()
    tree["rootAssembly"]["instances"][1]["suppressed"] = True
    with pytest.raises(ConnectorError) as error:
        await check(setup(tree))
    assert error.value.code == "config_invalid"


async def test_malformed_bounds_are_an_api_error() -> None:
    subject = setup()
    original = subject.get_json.side_effect  # type: ignore[attr-defined]

    def broken(client: Any, path: str, **kw: Any) -> Any:
        if path.endswith("/boundingboxes"):
            return {"lowX": "a lot"}
        return original(client, path, **kw)

    subject.get_json = AsyncMock(side_effect=broken)  # type: ignore[method-assign]
    with pytest.raises(ConnectorError) as error:
        await check(subject)
    assert error.value.code == "api_error"
