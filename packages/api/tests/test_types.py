"""SOLUSDEV-331 T2: the preview/compiler interface types (docs/api/onshape-design.md 4–5)."""

import dataclasses

import pytest
from solus_api.design.types import (
    IDENTITY,
    Anchor,
    DesignOpFailedError,
    Frame,
    LocalBuild,
    MateMove,
)


def test_the_types_are_frozen_values() -> None:
    anchor = Anchor(kind="plane", point=(1.0, 2.0, 3.0), body="mount", normal=(0.0, 0.0, 1.0))
    frame = Frame(origin=(0, 0, 0), u=(1, 0, 0), v=(0, 1, 0), n=(0, 0, 1))
    move = MateMove(mate="fix", instance="mount_in", transform=IDENTITY)

    for value in (anchor, frame, move, LocalBuild(metrics={})):
        with pytest.raises(dataclasses.FrozenInstanceError):
            value.__setattr__("kind", "edge")


def test_identity_is_a_row_major_4x4() -> None:
    assert len(IDENTITY) == 16
    assert [IDENTITY[i * 5] for i in range(4)] == [1.0, 1.0, 1.0, 1.0]


def test_a_failed_op_carries_only_codes_ids_and_paths() -> None:
    error = DesignOpFailedError(
        "screws", "hole", "position_in_face_opening", "$.ops[5].positions[1]"
    )

    assert error.to_details() == {
        "op_id": "screws",
        "op": "hole",
        "reason": "position_in_face_opening",
        "path": "$.ops[5].positions[1]",
        "committed": False,
    }
    assert "path" not in DesignOpFailedError("a", "pad", "recompute_failed").to_details()
