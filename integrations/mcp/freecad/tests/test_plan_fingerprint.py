"""SOLUSDEV-331 T2 - stable digests of a plan and of a document state description
(`docs/api/freecad-development.md` section 9)."""

import copy
import re
from typing import Any

import pytest
from solus_contracts.design.fingerprint import (
    canonical_json,
    format_digest,
    is_fingerprint,
    plan_fingerprint,
    state_fingerprint,
)
from solus_contracts.design.validate import parse_plan

from .plan_samples import Plan, all_golden_plans, camera_mount_plan, kitchen_sink_plan

FINGERPRINT = re.compile(r"^[0-9a-f]{16}(:[0-9a-f]{16}){3}$")


def _state() -> dict[str, Any]:
    return {
        "v": 1,
        "name": "Mount",
        "objects": [
            {
                "name": "Pad",
                "type_id": "PartDesign::Pad",
                "label": "Pad",
                "placement": [0, 0, 0, 0, 0, 0, 1],
                "shape": {
                    "volume_mm3": 5812.4,
                    "bbox_mm": [0, 0, 0, 40, 30, 5],
                    "faces": 14,
                    "edges": 36,
                },
            },
            {
                "name": "Body",
                "type_id": "PartDesign::Body",
                "label": "Body",
                "placement": [0, 0, 0, 0, 0, 0, 1],
                "shape": None,
            },
        ],
    }


# --- format ------------------------------------------------------------------------


def test_format_digest_is_four_sixteen_hex_chunks() -> None:
    digest = format_digest("0123456789abcdef" * 4)
    assert digest == ":".join(["0123456789abcdef"] * 4)
    assert is_fingerprint(digest)


@pytest.mark.parametrize(
    "bad", ["", "abc", "0123456789abcdef" * 4, ":".join(["g" * 16] * 4), None, 5]
)
def test_is_fingerprint_rejects_malformed(bad: object) -> None:
    assert not is_fingerprint(bad)


def test_format_digest_rejects_a_wrong_length() -> None:
    with pytest.raises(ValueError):
        format_digest("abcd")


# --- canonical json ----------------------------------------------------------------


def test_canonical_json_is_sorted_compact_ascii() -> None:
    assert canonical_json({"b": 1.0, "a": [1.5, "é"]}) == '{"a":[1.5,"\\u00e9"],"b":1.0}'


def test_canonical_json_rejects_non_finite() -> None:
    with pytest.raises(ValueError):
        canonical_json({"a": float("nan")})


# --- plan fingerprint --------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "data"), all_golden_plans(), ids=lambda v: v if isinstance(v, str) else ""
)
def test_plan_fingerprint_shape_and_determinism(name: str, data: Plan) -> None:
    first = plan_fingerprint(parse_plan(data))
    assert FINGERPRINT.match(first)
    assert plan_fingerprint(parse_plan(copy.deepcopy(data))) == first


def test_equal_plans_have_equal_fingerprints_regardless_of_key_order_and_int_float() -> None:
    a = camera_mount_plan()
    b = camera_mount_plan()
    b["ops"][2]["length_mm"] = 5.0
    b["ops"][0] = dict(reversed(list(b["ops"][0].items())))
    b = dict(reversed(list(b.items())))
    assert plan_fingerprint(parse_plan(a)) == plan_fingerprint(parse_plan(b))


def test_defaults_do_not_change_the_fingerprint() -> None:
    explicit = camera_mount_plan()
    explicit["ops"][2]["direction"] = "normal"
    explicit["ops"][2]["taper_deg"] = 0
    explicit["ops"][0]["existing"] = False
    assert plan_fingerprint(parse_plan(camera_mount_plan())) == plan_fingerprint(
        parse_plan(explicit)
    )


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p["ops"][2].__setitem__("length_mm", 5.5),
        lambda p: p["ops"][0].__setitem__("name", "Other"),
        lambda p: p["ops"][0].__setitem__("label", "x"),
        lambda p: p.__setitem__("document", "Other"),
        lambda p: p.__setitem__("title", "Other"),
        lambda p: p["ops"][5]["positions"].append([20, 20, 5]),
        lambda p: p["ops"].pop(),
    ],
)
def test_any_change_changes_the_fingerprint(mutate: object) -> None:
    changed = camera_mount_plan()
    mutate(changed)  # type: ignore[operator]
    assert plan_fingerprint(parse_plan(changed)) != plan_fingerprint(
        parse_plan(camera_mount_plan())
    )


def test_sub_micron_noise_does_not_change_the_fingerprint_but_a_micron_does() -> None:
    a = camera_mount_plan()
    b = camera_mount_plan()
    b["ops"][2]["length_mm"] = 5 + 1e-9
    assert plan_fingerprint(parse_plan(a)) == plan_fingerprint(parse_plan(b))
    b["ops"][2]["length_mm"] = 5.001
    assert plan_fingerprint(parse_plan(a)) != plan_fingerprint(parse_plan(b))


def test_negative_zero_equals_zero() -> None:
    a = kitchen_sink_plan()
    b = kitchen_sink_plan()
    a["ops"][8]["shift_mm"] = [0.0, 0.0, 0.0]
    b["ops"][8]["shift_mm"] = [-0.0, -0.0, -0.0]
    assert plan_fingerprint(parse_plan(a)) == plan_fingerprint(parse_plan(b))


# --- state fingerprint -------------------------------------------------------------


def test_state_fingerprint_shape_and_determinism() -> None:
    first = state_fingerprint(_state())
    assert FINGERPRINT.match(first)
    assert state_fingerprint(copy.deepcopy(_state())) == first


def test_object_order_does_not_matter() -> None:
    state = _state()
    shuffled = copy.deepcopy(state)
    shuffled["objects"] = list(reversed(shuffled["objects"]))
    assert state_fingerprint(state) == state_fingerprint(shuffled)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda s: s["objects"][0]["shape"].__setitem__("volume_mm3", 5812.5),
        lambda s: s["objects"][0]["shape"].__setitem__("bbox_mm", [0, 0, 0, 40, 30, 6]),
        lambda s: s["objects"][0]["shape"].__setitem__("faces", 15),
        lambda s: s["objects"][0].__setitem__("placement", [1, 0, 0, 0, 0, 0, 1]),
        lambda s: s["objects"][0].__setitem__("label", "Renamed"),
        lambda s: s["objects"].pop(),
        lambda s: s.__setitem__("name", "Other"),
    ],
)
def test_real_changes_change_the_state_fingerprint(mutate: object) -> None:
    changed = _state()
    mutate(changed)  # type: ignore[operator]
    assert state_fingerprint(changed) != state_fingerprint(_state())


def test_irrelevant_keys_never_change_the_state_fingerprint() -> None:
    """Visibility, camera, file path, modified flag and timestamps are excluded, so viewing,
    selecting, saving and exporting never make a preview stale."""
    noisy = _state()
    noisy["file_path"] = "/x/y.FCStd"
    noisy["modified"] = True
    noisy["camera"] = {"x": 1}
    for obj in noisy["objects"]:
        obj["visible"] = False
        obj["selected"] = True
        obj["timestamp"] = 12345
    assert state_fingerprint(noisy) == state_fingerprint(_state())


def test_rounding_tolerances() -> None:
    state = _state()
    near = copy.deepcopy(state)
    near["objects"][0]["shape"]["volume_mm3"] = 5812.4 + 0.0004
    near["objects"][0]["placement"][0] = 0.00004
    assert state_fingerprint(near) == state_fingerprint(state)
    far = copy.deepcopy(state)
    far["objects"][0]["shape"]["volume_mm3"] = 5812.4 + 0.002
    assert state_fingerprint(far) != state_fingerprint(state)


def test_state_fingerprint_rejects_malformed_states() -> None:
    for bad in (
        {},
        {"v": 2, "name": "x", "objects": []},
        {"v": 1, "name": "x"},
        {"v": 1, "name": "x", "objects": "no"},
        {"v": 1, "name": "x", "objects": [{"name": "a"}]},
    ):
        with pytest.raises(ValueError):
            state_fingerprint(bad)
    nan_state = _state()
    nan_state["objects"][0]["shape"]["volume_mm3"] = float("nan")
    with pytest.raises(ValueError):
        state_fingerprint(nan_state)
    dup = _state()
    dup["objects"][1]["name"] = "Pad"
    with pytest.raises(ValueError):
        state_fingerprint(dup)


def test_a_state_with_no_objects_is_fingerprintable() -> None:
    assert FINGERPRINT.match(state_fingerprint({"v": 1, "name": "Empty", "objects": []}))
