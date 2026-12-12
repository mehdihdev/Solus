"""SOLUSDEV-332 - REAL geometry: how a plate fits the SO-101 wrist roll follower in FreeCAD.

The wrist's outer face at y = -24.22 (normal -Y) carries two M3 clearance holes 8.1 mm apart at
(x, z) = (-5.0, 24.35) and (3.1, 24.35), and an M4 hole at (-8.8, 14.1). A 20 x 16 x 3 mm plate is
sketched on the XZ plane (sketch x = X, sketch y = Z) and padded 3 mm away from the wrist.
User finding 2026-12-11: SOL built plates whose screw holes met solid material, or that sat
inside the part. Skipped without FreeCAD.app or the SO-101 STEP.
"""

import shutil
from pathlib import Path
from typing import Any

import pytest

from .test_executor_live import (
    FREECADCMD,
    build_step,
    failure,
    list_step,
    names,
    ok,
    run_steps,
    staged_addon,  # noqa: F401 - the module-scoped fixture
)

WRIST = Path.home() / "lerobot/cad/so101/Wrist_Roll_Follower_SO101.step"
M3_HOLES = ([-5.0, 24.35], [3.1, 24.35])

pytestmark = pytest.mark.skipif(
    not (FREECADCMD.is_file() and WRIST.is_file()), reason="FreeCAD.app or SO-101 STEP absent"
)


def _workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "ws"
    (workspace / "cad").mkdir(parents=True)
    shutil.copy(WRIST, workspace / "cad" / WRIST.name)
    return workspace


def _plan(holes: Any, *, offset: float = 24.22) -> dict[str, Any]:
    circles = [
        {"type": "circle", "id": f"h{i}", "center": c, "radius": 1.6} for i, c in enumerate(holes)
    ]
    return {
        "schema_version": 1,
        "title": "Wrist plate",
        "document": "Fit",
        "ops": [
            {"id": "wrist", "op": "import_step", "path": f"cad/{WRIST.name}", "name": "Wrist"},
            {"id": "plate", "op": "body", "name": "Plate"},
            {
                "id": "sk",
                "op": "sketch",
                "body": "plate",
                "support": {"plane": "XZ", "offset_mm": offset},
                "geometry": [
                    {"type": "rect", "origin": [-9.0, 12.0], "width": 20, "height": 16},
                    *circles,
                ],
            },
            {"id": "pad", "op": "pad", "sketch": "sk", "length_mm": 3},
        ],
    }


def _dry(staged: Path, tmp_path: Path, *plans: dict[str, Any]) -> list[dict[str, Any]]:
    workspace = _workspace(tmp_path)
    steps = [build_step(workspace, p, expected_absent=True, dry_run=True) for p in plans]
    return [ok(step) for step in run_steps(staged, tmp_path, steps)]


def _contact(result: dict[str, Any]) -> dict[str, Any]:
    (body,) = result["metrics"]["fit"]["bodies"]
    contact: dict[str, Any] = body["contacts"][0]
    return contact


def test_a_plate_on_the_wrists_m3_holes_fits_and_one_beside_them_does_not(
    staged_addon: Path,  # noqa: F811
    tmp_path: Path,
) -> None:
    aligned, blocked, bare = _dry(
        staged_addon,
        tmp_path,
        _plan(M3_HOLES),
        _plan(([-5.4, 20.0], [7.6, 20.0])),  # live take 9: two holes 13 mm apart
        _plan(()),
    )

    assert [w for w in aligned["warnings"] if not w.startswith("sketch_")] == []
    assert {h["status"] for h in _contact(aligned)["holes"]} == {"aligned"}
    assert _contact(aligned)["part"] == "Wrist"
    assert "hole_blocked:plate" in blocked["warnings"]
    assert {h["status"] for h in _contact(blocked)["holes"]} == {"blocked"}
    # what SOL needs to fix it: the wrist's own holes on that face, in world millimetres
    m3 = [h["center_mm"] for h in _contact(blocked)["part_holes"] if h["diameter_mm"] == 3.2]
    assert m3 == [[-5.0, -24.22, 24.35], [3.1, -24.22, 24.35]]
    assert "not_fastened:plate" in bare["warnings"]
    texts = [row["text"] for row in blocked["rows"]]
    assert any("2 meet solid material" in t for t in texts)


def test_a_plate_sunk_into_the_wrist_enters_it_even_with_coaxial_holes(
    staged_addon: Path,  # noqa: F811
    tmp_path: Path,
) -> None:
    # Live finding: an exact boolean read 317 mm^3 of overlap as none when the holes were coaxial.
    (sunk,) = _dry(staged_addon, tmp_path, _plan(M3_HOLES, offset=23.0))

    assert sunk["metrics"]["interference"]["count"] == 1
    assert "enters_part:plate" in sunk["warnings"]


def test_a_real_build_of_a_misfit_commits_nothing(
    staged_addon: Path,  # noqa: F811
    tmp_path: Path,
) -> None:
    workspace = _workspace(tmp_path)
    refused, listing = run_steps(
        staged_addon,
        tmp_path,
        [
            build_step(workspace, _plan(([-5.4, 20.0], [7.6, 20.0])), expected_absent=True),
            list_step(workspace),
        ],
    )

    error = failure(refused)
    assert error["code"] == "op_failed" and error["details"]["reason"] == "fit_failed"
    assert "hole_blocked:plate" in error["details"]["warnings"]
    assert names(ok(listing)) == []  # the new document was closed, never created
