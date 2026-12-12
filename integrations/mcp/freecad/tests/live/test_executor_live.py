"""SOLUSDEV-331 T3 - REAL geometry: the add-on executor under FreeCAD's own interpreter.

Skipped when `/Applications/FreeCAD.app` is absent. Each test runs a list of steps in ONE
`freecadcmd` session (subprocess, argument list, no shell) through `live_runner.py`, which loads the
staged add-on the way `Init.py` does and calls the real method table. Each session gets a throwaway
FreeCAD home (`FREECAD_USER_HOME`), so the user's preferences are never rewritten. Nothing is
installed into the user's FreeCAD Mod folder and no GUI is touched.
"""

import json
import math
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from ...solus.addon import build_addon
from ..plan_samples import camera_mount_plan

FREECADCMD = Path("/Applications/FreeCAD.app/Contents/Resources/bin/freecadcmd")
RUNNER = Path(__file__).with_name("live_runner.py")
SO101_ROOT = Path(
    "/private/tmp/claude-501/-Users-mehdihdev--claude-spares-spare-8VLz60/"
    "22d08798-8d83-4596-8fd3-ba976fea5b76/scratchpad/dl-so-arm100/repo"
)
SO101_STEP = "STEP/SO101/Follower_Specific/Wrist_Roll_Follower_SO101.step"
RUN_TIMEOUT_S = 240

pytestmark = pytest.mark.skipif(not FREECADCMD.is_file(), reason="FreeCAD.app is not installed")

Step = dict[str, Any]


@pytest.fixture(scope="module")
def staged_addon(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_addon.stage(tmp_path_factory.mktemp("staged") / "addon")


def run_steps(staged: Path, scratch: Path, steps: list[Step]) -> list[dict[str, Any]]:
    steps_file, out_file = scratch / "steps.json", scratch / "out.json"
    steps_file.write_text(json.dumps(steps), encoding="utf-8")
    home = scratch / "freecad-home"  # freecadcmd rewrites its user.cfg on exit: never the user's
    home.mkdir(exist_ok=True)
    env = {
        **os.environ,
        "FREECAD_USER_HOME": str(home),
        "SOLUS_LIVE_ADDON": str(staged),
        "SOLUS_LIVE_STEPS": str(steps_file),
        "SOLUS_LIVE_OUT": str(out_file),
    }
    done = subprocess.run(  # noqa: S603 - fixed binary, argument list
        [str(FREECADCMD), str(RUNNER)],
        env=env,
        capture_output=True,
        text=True,
        timeout=RUN_TIMEOUT_S,
        check=False,
    )
    assert out_file.is_file(), done.stdout[-2000:] + done.stderr[-2000:]
    payload = json.loads(out_file.read_text(encoding="utf-8"))
    assert "fatal" not in payload, payload.get("fatal")
    steps_out: list[dict[str, Any]] = payload["steps"]
    return steps_out


USER_PREFS = Path.home() / "Library" / "Preferences" / "FreeCAD"


def _prefs_state() -> dict[str, float]:
    return {str(p): p.stat().st_mtime for p in USER_PREFS.rglob("*.cfg")}


def test_a_live_run_never_rewrites_the_users_freecad_preferences(
    staged_addon: Path, tmp_path: Path
) -> None:
    """Live finding (SOLUSDEV-331): freecadcmd rewrites user.cfg on exit; run against the user's
    real FreeCAD home it reset their GUI preferences (FreeCAD showed its first-run dialog). Every
    live run gets a throwaway FreeCAD home."""
    before = _prefs_state()

    (status,) = run_steps(staged_addon, tmp_path, [{"method": "solus.status", "params": {}}])

    assert status["ok"]
    assert _prefs_state() == before


def ok(step: dict[str, Any]) -> dict[str, Any]:
    assert step["ok"], step.get("error")
    result: dict[str, Any] = step["result"]
    return result


def failure(step: dict[str, Any]) -> dict[str, Any]:
    assert not step["ok"], step.get("result")
    error: dict[str, Any] = step["error"]
    return error


def build_step(workspace: Path, plan: dict[str, Any], **extra: Any) -> Step:
    params = {"workspace": str(workspace), "plan": plan, **extra}
    expire = params.pop("expire_after_checks", None)
    step: Step = {"method": "solus.build", "params": params}
    if expire is not None:
        step["expire_after_checks"] = expire
    return step


def fingerprint_step(document: str) -> Step:
    return {"method": "solus.fingerprint", "params": {"document": document}}


def inspect_step(document: str) -> Step:
    return {"method": "solus.inspect_document", "params": {"document": document}}


def list_step(workspace: Path) -> Step:
    return {"method": "solus.list_documents", "params": {"workspace": str(workspace)}}


def names(listing: dict[str, Any]) -> list[str]:
    return [d["name"] for d in listing["documents"]]


def plate_plan(document: str = "Plate", body: str = "Plate") -> dict[str, Any]:
    return {
        "schema_version": 1,
        "title": "Plate",
        "document": document,
        "ops": [
            {"id": "plate", "op": "body", "name": body},
            {
                "id": "base_sketch",
                "op": "sketch",
                "body": "plate",
                "support": {"plane": "XY"},
                "geometry": [{"type": "rect", "origin": [0, 0], "width": 40, "height": 30}],
            },
            {"id": "base", "op": "pad", "sketch": "base_sketch", "length_mm": 5},
        ],
    }


# --- a plate with a pad, a pocket, two holes and a fillet, built for real -------------------

EXPECTED_MOUNT_VOLUME = (
    40 * 30 * 5
    - math.pi * 8**2 * 5  # lens pocket
    - 2 * (math.pi * 3**2 * 2 + math.pi * 1.6**2 * 3)  # counterbored through holes
    - (1 - math.pi / 4) * 2**2 * 5  # one filleted corner
)


def test_the_camera_mount_builds_with_real_geometry(staged_addon: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    plan = camera_mount_plan()
    dry, after_dry = run_steps(
        staged_addon,
        tmp_path,
        [build_step(workspace, plan, expected_absent=True, dry_run=True), list_step(workspace)],
    )
    wrote_during_dry_run = (workspace / "cad").exists()
    built, inspected = run_steps(
        staged_addon,
        tmp_path,
        [build_step(workspace, plan, expected_absent=True), inspect_step("WristMount")],
    )

    preview = ok(dry)
    assert preview["dry_run"] is True
    assert preview["metrics"]["volume_mm3"] == pytest.approx(EXPECTED_MOUNT_VOLUME, abs=1.0)
    assert preview["metrics"]["bbox_mm"]["size"] == pytest.approx([40, 30, 5], abs=1e-6)
    assert preview["metrics"]["interference"]["count"] == 0
    assert 3 <= len(preview["rows"]) <= 40
    assert preview["rows"][0]["text"] == "New document WristMount"
    assert any(r["text"].startswith("Volume ") for r in preview["rows"])
    assert names(ok(after_dry)) == []  # the dry run left no document, hidden or not
    assert not wrote_during_dry_run  # ...and wrote nothing

    result = ok(built)
    assert [op["status"] for op in result["built_ops"]] == ["ok"] * 7
    assert result["metrics"]["volume_mm3"] == pytest.approx(EXPECTED_MOUNT_VOLUME, abs=1.0)
    assert result["saved"]["path"] == "cad/camera_mount.FCStd"
    assert (workspace / "cad" / "camera_mount.FCStd").stat().st_size == result["saved"][
        "size_bytes"
    ]
    objects = {o["type_id"] for o in ok(inspected)["objects"]}
    assert {"PartDesign::Body", "PartDesign::Pad", "PartDesign::Pocket", "PartDesign::Fillet"} <= (
        objects
    )
    assert all(o["shape"]["is_valid"] for o in ok(inspected)["objects"] if o["shape"] is not None)
    # Consumed sketches are hidden like FreeCAD's own Pad/Pocket commands do (live GUI finding).
    sketches = [o for o in ok(inspected)["objects"] if o["type_id"] == "Sketcher::SketchObject"]
    assert sketches and not any(o["visible"] for o in sketches)


def _boss_plan(radius_mm: float = 4, **extra: Any) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "title": "Add a boss",
        "document": "Plate",
        "ops": [
            {"id": "plate", "op": "body", "name": "Plate", "existing": True},
            {
                "id": "boss_sketch",
                "op": "sketch",
                "body": "plate",
                "support": {"face": {"normal": [0, 0, 1], "near": [20, 15, 5]}},
                "geometry": [{"type": "circle", "center": [20, 15], "radius": radius_mm}],
            },
            {"id": "boss", "op": "pad", "sketch": "boss_sketch", "length_mm": 3},
            *extra.get("tail", []),
        ],
    }


def test_a_second_plan_edits_the_existing_document_through_the_fingerprint_guard(
    staged_addon: Path, tmp_path: Path
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    stale = "0123456789abcdef:0123456789abcdef:0123456789abcdef:0123456789abcdef"
    volume_step: Step = {
        "method": "solus.measure",
        "params": {"document": "Plate", "what": "volume", "object": "Body"},
    }

    first, refused, absent_refused, bad_guard, edited, volume = run_steps(
        staged_addon,
        tmp_path,
        [
            build_step(workspace, plate_plan(), expected_absent=True),
            build_step(workspace, _boss_plan(), expected_fingerprint=stale),
            build_step(workspace, _boss_plan(), expected_absent=True),
            build_step(workspace, _boss_plan(), expected_fingerprint="not-a-fingerprint"),
            build_step(workspace, _boss_plan(), expected_fingerprint="$FP:Plate"),
            volume_step,
        ],
    )

    ok(first)
    assert failure(refused)["code"] == "stale_plan"
    assert failure(absent_refused)["code"] == "stale_plan"  # the document exists
    assert failure(bad_guard)["code"] == "invalid_plan"
    ok(edited)
    assert ok(volume)["value"] == pytest.approx(40 * 30 * 5 + math.pi * 4**2 * 3, abs=1e-3)


def test_a_failing_op_rolls_back_an_existing_document(staged_addon: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    huge_fillet = {
        "id": "huge",
        "op": "fillet",
        "body": "plate",
        "edges": [{"near": [0, 0, 2.5], "direction": [0, 0, 1]}],
        "radius_mm": 500,
    }
    failing = _boss_plan(tail=[huge_fillet])

    _, fp_before, inspected_before, failed, fp_after, inspected_after = run_steps(
        staged_addon,
        tmp_path,
        [
            build_step(workspace, plate_plan(), expected_absent=True),
            fingerprint_step("Plate"),
            inspect_step("Plate"),
            build_step(workspace, failing, expected_fingerprint="$FP:Plate"),
            fingerprint_step("Plate"),
            inspect_step("Plate"),
        ],
    )

    error = failure(failed)
    assert error["code"] == "op_failed"
    assert error["details"]["op_id"] == "huge"
    assert error["details"]["op"] == "fillet"
    assert error["details"]["committed"] is False
    assert ok(fp_before)["fingerprint"] == ok(fp_after)["fingerprint"]  # exactly as before
    assert ok(inspected_before)["objects"] == ok(inspected_after)["objects"]


def test_a_failing_op_in_a_new_document_leaves_no_document(
    staged_addon: Path, tmp_path: Path
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    plan = plate_plan("Ghost")
    plan["ops"].append(
        {
            "id": "huge",
            "op": "fillet",
            "body": "plate",
            "edges": [{"near": [0, 0, 2.5], "direction": [0, 0, 1]}],
            "radius_mm": 500,
        }
    )

    failed, listing = run_steps(
        staged_addon,
        tmp_path,
        [build_step(workspace, plan, expected_absent=True), list_step(workspace)],
    )

    assert failure(failed)["details"]["op_id"] == "huge"
    assert names(ok(listing)) == []


def test_selector_misses_are_op_failures_with_a_reason(staged_addon: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    plan = plate_plan("Miss")
    plan["ops"].append(
        {
            "id": "drill",
            "op": "hole",
            "body": "plate",
            "face": {"normal": [1, 0, 0], "near": [20, 15, 5]},  # no such face there
            "positions": [[20, 15, 5]],
            "diameter_mm": 3,
            "through_all": True,
        }
    )

    (failed,) = run_steps(
        staged_addon, tmp_path, [build_step(workspace, plan, expected_absent=True)]
    )

    assert failure(failed)["details"]["reason"] == "selector_no_match"


def test_a_hole_outside_its_face_is_refused(staged_addon: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    plan = plate_plan("Outside")
    plan["ops"].append(
        {
            "id": "drill",
            "op": "hole",
            "body": "plate",
            "face": {"normal": [0, 0, 1], "near": [20, 15, 5]},
            "positions": [[100, 15, 5]],
            "diameter_mm": 3,
            "through_all": True,
        }
    )

    (failed,) = run_steps(
        staged_addon, tmp_path, [build_step(workspace, plan, expected_absent=True)]
    )

    assert failure(failed)["details"]["reason"] == "position_outside_face"
    assert failure(failed)["details"]["position"] == 0


def test_a_hole_in_an_existing_opening_names_the_opening_and_the_position(
    staged_addon: Path, tmp_path: Path
) -> None:
    """Live finding on the SO-101 Moving Jaw: its flat face has five small openings where older
    holes break through, SOL's positions kept landing in them, and "position_outside_face" with no
    index made it guess three times. The failure names the position and says it is an opening."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    plan = plate_plan("Opening")
    top = {"normal": [0, 0, 1], "near": [20, 15, 5]}
    plan["ops"] += [
        {
            "id": "first",
            "op": "hole",
            "body": "plate",
            "face": top,
            "positions": [[10, 15, 5]],
            "diameter_mm": 3,
            "through_all": True,
        },
        {
            "id": "second",
            "op": "hole",
            "body": "plate",
            "face": top,
            "positions": [[30, 15, 5], [10, 15, 5]],
            "diameter_mm": 3,
            "through_all": True,
        },
    ]

    (failed,) = run_steps(
        staged_addon, tmp_path, [build_step(workspace, plan, expected_absent=True)]
    )

    details = failure(failed)["details"]
    assert details["reason"] == "position_in_face_opening"
    assert details["position"] == 1 and details["op_id"] == "second"


def _one_hole_plan(document: str, positions: list[list[float]], diameter: float) -> dict[str, Any]:
    plan = plate_plan(document)
    plan["ops"].append(
        {
            "id": "drill",
            "op": "hole",
            "body": "plate",
            "face": {"normal": [0, 0, 1], "near": [20, 15, 5]},
            "positions": positions,
            "diameter_mm": diameter,
            "through_all": True,
        }
    )
    return plan


def test_a_hole_whose_rim_crosses_the_face_edge_is_refused(
    staged_addon: Path, tmp_path: Path
) -> None:
    """Live finding on the SO-101 Moving Jaw: SOL put a 3.4 mm hole's centre exactly on the end of
    the flat face, half the hole off it, and the dry run passed because only the centre was
    checked. The whole rim must lie on the face."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    plan = _one_hole_plan("Edge", [[20, 15, 5], [39, 15, 5]], 3)

    (failed,) = run_steps(
        staged_addon, tmp_path, [build_step(workspace, plan, expected_absent=True)]
    )

    details = failure(failed)["details"]
    assert details["reason"] == "hole_crosses_face_edge"
    assert details["position"] == 1


def test_a_hole_whose_rim_cuts_into_an_opening_is_refused(
    staged_addon: Path, tmp_path: Path
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    plan = _one_hole_plan("RimOpening", [[10, 15, 5]], 3)
    plan["ops"].append({**plan["ops"][-1], "id": "second", "positions": [[12.5, 15, 5]]})

    (failed,) = run_steps(
        staged_addon, tmp_path, [build_step(workspace, plan, expected_absent=True)]
    )

    details = failure(failed)["details"]
    assert details["reason"] == "position_in_face_opening"
    assert details["position"] == 0 and details["op_id"] == "second"


def test_a_hole_well_inside_its_face_still_builds(staged_addon: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    plan = _one_hole_plan("Inside", [[37, 15, 5], [20, 3, 5]], 3)

    (built,) = run_steps(
        staged_addon, tmp_path, [build_step(workspace, plan, expected_absent=True)]
    )

    assert built["ok"], built.get("result")


# --- the deadline passing mid-build aborts the transaction -----------------------------------


def test_a_deadline_hit_between_ops_aborts_the_whole_build(
    staged_addon: Path, tmp_path: Path
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    plan = plate_plan("Late")

    late, listing = run_steps(
        staged_addon,
        tmp_path,
        [
            build_step(workspace, plan, expected_absent=True, expire_after_checks=2),
            list_step(workspace),
        ],
    )

    error = failure(late)
    assert error["code"] == "op_failed"
    assert error["details"]["reason"] == "rpc_timeout"
    assert error["details"]["committed"] is False
    assert names(ok(listing)) == []  # the document was rolled back and closed


def test_a_deadline_hit_just_before_the_commit_rolls_back_instead_of_committing(
    staged_addon: Path, tmp_path: Path
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    # three build ops (three per-op checks); the fourth check is the one before the commit
    late_build = build_step(
        workspace, _boss_plan(), expected_fingerprint="$FP:Plate", expire_after_checks=3
    )

    _, fp_before, late, fp_after, listing = run_steps(
        staged_addon,
        tmp_path,
        [
            build_step(workspace, plate_plan(), expected_absent=True),
            fingerprint_step("Plate"),
            late_build,
            fingerprint_step("Plate"),
            list_step(workspace),
        ],
    )

    error = failure(late)
    assert error["details"]["reason"] == "rpc_timeout"
    assert error["details"]["op"] == "commit"  # every op had been built; the commit was refused
    assert error["details"]["committed"] is False
    assert ok(fp_before)["fingerprint"] == ok(fp_after)["fingerprint"]
    assert names(ok(listing)) == ["Plate"]


# --- dry run isolation and interference ------------------------------------------------------


def _second_body(name: str = "Other", offset: float = 0.0) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "title": "Overlapping body",
        "document": "Plate",
        "ops": [
            {"id": "other", "op": "body", "name": name},
            {
                "id": "other_sketch",
                "op": "sketch",
                "body": "other",
                "support": {"plane": "XY", "offset_mm": offset},
                "geometry": [{"type": "rect", "origin": [10, 10], "width": 10, "height": 10}],
            },
            {"id": "other_pad", "op": "pad", "sketch": "other_sketch", "length_mm": 5},
        ],
    }


def _both_bodies() -> dict[str, Any]:
    plan = plate_plan()
    plan["ops"] += _second_body()["ops"]
    return plan


def test_a_dry_run_measures_interference_and_never_touches_the_target(
    staged_addon: Path, tmp_path: Path
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    dry_run = build_step(workspace, _second_body(), expected_fingerprint="$FP:Plate", dry_run=True)

    _, before, trial, after, listing, inspected = run_steps(
        staged_addon,
        tmp_path,
        [
            build_step(workspace, plate_plan(), expected_absent=True),
            fingerprint_step("Plate"),
            dry_run,
            fingerprint_step("Plate"),
            list_step(workspace),
            inspect_step("Plate"),
        ],
    )

    preview = ok(trial)
    assert preview["document"]["exists"] is True
    assert preview["document"]["fingerprint"] == ok(before)["fingerprint"]
    interference = preview["metrics"]["interference"]
    assert interference["count"] == 1
    assert interference["pairs"][0]["volume_mm3"] == pytest.approx(10 * 10 * 5, abs=1e-3)
    assert "interference_present" in preview["warnings"]
    assert any(r["text"].startswith("Interference: 1 pair") for r in preview["rows"])
    assert ok(after)["fingerprint"] == ok(before)["fingerprint"]
    assert names(ok(listing)) == ["Plate"]  # no scratch document left behind
    assert ok(listing)["documents"][0]["modified"] is False
    assert all(o["name"] != "Body001" for o in ok(inspected)["objects"])


def test_clearance_and_measure_read_real_shapes(staged_addon: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    pair: Step = {
        "method": "solus.check_clearance",
        "params": {"document": "Plate", "objects": ["Body", "Body001"]},
    }

    def measure(what: str, name: str, other: str | None = None) -> Step:
        params = {"document": "Plate", "what": what, "object": name}
        return {
            "method": "solus.measure",
            "params": {**params, **({"other": other} if other else {})},
        }

    out = run_steps(
        staged_addon,
        tmp_path,
        [
            # SOLUSDEV-332: a new body built INTO an existing one is refused, so both bodies of
            # the overlapping pair come from one plan (new bodies are not judged together).
            build_step(workspace, _both_bodies(), expected_absent=True),
            pair,
            measure("volume", "Body"),
            measure("bbox", "Body001"),
            measure("distance", "Body", "Nope"),
        ],
    )

    clearance = ok(out[1])
    assert clearance["any_interference"] is True
    assert clearance["pairs"][0]["status"] == "interfering"
    assert clearance["pairs"][0]["interference_volume_mm3"] == pytest.approx(500, abs=1e-3)
    assert ok(out[2])["value"] == pytest.approx(6000, abs=1e-3)
    assert ok(out[3])["value"]["size"] == pytest.approx([10, 10, 5], abs=1e-6)
    assert failure(out[4])["code"] == "object_not_found"


def test_clearance_reports_real_distances_between_separate_bodies(
    staged_addon: Path, tmp_path: Path
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    far = _second_body(name="Far")
    far["ops"][1]["geometry"][0]["origin"] = [60, 0]  # 20 mm clear of the 40 mm plate
    clearance: Step = {
        "method": "solus.check_clearance",
        "params": {"document": "Plate", "objects": ["Body", "Body001"], "min_clearance_mm": 25},
    }
    distance: Step = {
        "method": "solus.measure",
        "params": {"document": "Plate", "what": "distance", "object": "Body", "other": "Body001"},
    }

    out = run_steps(
        staged_addon,
        tmp_path,
        [
            build_step(workspace, plate_plan(), expected_absent=True),
            build_step(workspace, far, expected_fingerprint="$FP:Plate"),
            clearance,
            distance,
        ],
    )

    pair = ok(out[2])["pairs"][0]
    assert pair["min_distance_mm"] == pytest.approx(20.0, abs=1e-6)
    assert pair["status"] == "below_min"  # 20 mm is under the 25 mm asked for
    assert pair["interference_volume_mm3"] == 0.0
    assert ok(out[2])["any_interference"] is False
    assert ok(out[3])["value"]["min_distance_mm"] == pytest.approx(20.0, abs=1e-6)


# --- place -----------------------------------------------------------------------------------


def test_place_mates_a_body_face_to_another_with_an_offset(
    staged_addon: Path, tmp_path: Path
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    plan = {
        "schema_version": 1,
        "title": "Stack",
        "document": "Stack",
        "ops": [
            {"id": "lower", "op": "body", "name": "Lower"},
            {
                "id": "lower_sketch",
                "op": "sketch",
                "body": "lower",
                "support": {"plane": "XY"},
                "geometry": [{"type": "rect", "origin": [0, 0], "width": 20, "height": 20}],
            },
            {"id": "lower_pad", "op": "pad", "sketch": "lower_sketch", "length_mm": 10},
            {"id": "upper", "op": "body", "name": "Upper"},
            {
                "id": "upper_sketch",
                "op": "sketch",
                "body": "upper",
                "support": {"plane": "XY"},
                "geometry": [{"type": "rect", "origin": [0, 0], "width": 10, "height": 10}],
            },
            {"id": "upper_pad", "op": "pad", "sketch": "upper_sketch", "length_mm": 5},
            {
                "id": "stack",
                "op": "place",
                "body": "upper",
                "face": {"normal": [0, 0, -1], "near": [5, 5, 0]},
                "target": {"face": {"normal": [0, 0, 1], "near": [10, 10, 10], "of": "lower_pad"}},
                "offset_mm": 1,
            },
            {
                "id": "ride",
                "op": "sketch",
                "body": "upper",
                "support": {"face": {"normal": [0, 0, 1], "near": [10, 10, 16]}},
                "geometry": [{"type": "circle", "center": [10, 10], "radius": 2}],
            },
            {"id": "ride_pocket", "op": "pocket", "sketch": "ride", "depth_mm": 2},
        ],
    }

    built, bbox, volume = run_steps(
        staged_addon,
        tmp_path,
        [
            build_step(workspace, plan, expected_absent=True),
            {
                "method": "solus.measure",
                "params": {"document": "Stack", "what": "bbox", "object": "Body001"},
            },
            {
                "method": "solus.measure",
                "params": {"document": "Stack", "what": "volume", "object": "Body001"},
            },
        ],
    )

    ok(built)
    box = ok(bbox)["value"]
    assert box["min"] == pytest.approx([5, 5, 11], abs=1e-6)
    assert box["max"] == pytest.approx([15, 15, 16], abs=1e-6)
    # the sketch drawn on the moved body's top face cut where it really is
    assert ok(volume)["value"] == pytest.approx(10 * 10 * 5 - math.pi * 2**2 * 2, abs=1e-3)


# --- STEP: import and inspect on a real SO-101 part -------------------------------------------

so101 = pytest.mark.skipif(not (SO101_ROOT / SO101_STEP).is_file(), reason="SO-101 STEP absent")


@so101
def test_inspect_step_reads_a_real_so101_part(staged_addon: Path, tmp_path: Path) -> None:
    (read,) = run_steps(
        staged_addon,
        tmp_path,
        [
            {
                "method": "solus.inspect_step",
                "params": {"workspace": str(SO101_ROOT), "path": SO101_STEP},
            }
        ],
    )

    info = ok(read)
    # Recognised features lead, raw face lists trail: SOL reads tool results through a size cap
    # (live SOLUSDEV-331 finding: the features were cut off when they came last).
    keys = list(info)
    assert keys.index("features") < keys.index("cylindrical_faces") < keys.index("planar_faces")
    assert keys.index("truncated") < keys.index("cylindrical_faces")
    assert info["path"] == SO101_STEP
    assert info["solid_count"] == 1
    assert info["face_count"] == 237
    assert info["volume_mm3"] == pytest.approx(56619.5, abs=1.0)
    assert info["bbox_mm"]["min"] == pytest.approx([-38.7228, -35.8267, -4.73596], abs=1e-3)
    planar, cylinders = info["planar_faces"], info["cylindrical_faces"]
    assert len(planar) == 100 and len(cylinders) == 50  # capped
    assert info["truncated"] == {"planar_faces": True, "cylindrical_faces": True}
    areas = [f["area_mm2"] for f in planar]
    assert areas == sorted(areas, reverse=True)
    assert all(math.isclose(math.hypot(*f["normal"]), 1.0, abs_tol=1e-6) for f in planar)
    assert all(f["radius_mm"] > 0 for f in cylinders)
    # The wrist's two side M3 hex-nut recesses, 8.1 mm apart on one axis, each over an M3 hole:
    # what the reference SO-ARM101 camera mount bolts to (live SOLUSDEV-331 finding).
    recesses = info["features"]["hex_recesses"]
    assert [r["fits"] for r in recesses] == ["M3 nut", "M3 nut"]
    assert all(r["through_hole_diameter_mm"] == pytest.approx(3.2) for r in recesses)
    first, second = (r["center_mm"] for r in recesses)
    assert math.dist(first, second) == pytest.approx(8.1, abs=0.01)
    holes = info["features"]["holes"]
    assert {h["fits"] for h in holes} >= {"M2 clearance", "M3 clearance"}


@so101
def test_inspect_step_refuses_paths_outside_the_workspace(
    staged_addon: Path, tmp_path: Path
) -> None:
    steps: list[Step] = [
        {
            "method": "solus.inspect_step",
            "params": {"workspace": str(tmp_path), "path": "../x.step"},
        },
        {
            "method": "solus.inspect_step",
            "params": {"workspace": str(tmp_path), "path": "missing.step"},
        },
    ]

    escaped, missing = run_steps(staged_addon, tmp_path, steps)

    assert failure(escaped)["code"] == "path_outside_workspace"
    assert failure(missing)["code"] == "file_not_found"


@so101
def test_import_step_builds_a_body_and_edits_apply_to_it(
    staged_addon: Path, tmp_path: Path
) -> None:
    plan = {
        "schema_version": 1,
        "title": "Edit the wrist",
        "document": "Wrist",
        "ops": [
            {"id": "wrist", "op": "import_step", "path": SO101_STEP, "name": "Wrist"},
            {
                "id": "mark",
                "op": "sketch",
                "body": "wrist",
                "support": {"plane": "XY", "offset_mm": 200},
                "geometry": [{"type": "circle", "center": [0, 0], "radius": 3}],
            },
        ],
    }
    dry, real, listing = run_steps(
        staged_addon,
        tmp_path,
        [
            build_step(SO101_ROOT, plan, expected_absent=True, dry_run=True),
            build_step(SO101_ROOT, plan, expected_absent=True),
            list_step(SO101_ROOT),
        ],
    )

    assert ok(dry)["metrics"]["volume_mm3"] == pytest.approx(56619.5, abs=1.0)
    assert ok(real)["metrics"]["bodies"][0]["volume_mm3"] == pytest.approx(56619.5, abs=1.0)
    assert names(ok(listing)) == ["Wrist"]


# --- selectors, RPC and files ----------------------------------------------------------------


def test_selectors_resolve_by_geometry_and_refuse_guesses(
    staged_addon: Path, tmp_path: Path
) -> None:
    (probe,) = run_steps(staged_addon, tmp_path, [{"method": "_selectors"}])

    found = ok(probe)
    assert found["top"] == pytest.approx(10.0)
    assert found["top_far"] == "error:selector_no_match"
    assert found["wrong_normal"] == "error:selector_no_match"
    assert found["bottom"] == pytest.approx(0.0)
    assert found["tilted_ok"] == pytest.approx(10.0)  # within 5 degrees
    assert found["ambiguous"] == "error:selector_ambiguous"
    assert isinstance(found["edge_dir"], int)
    assert found["edge_none"] == "error:selector_no_match"
    assert found["edge_corner_any"] == "error:selector_ambiguous"
    assert found["edge_wrong_dir"] == "error:selector_no_match"


def test_the_rpc_listener_works_end_to_end_inside_freecad(
    staged_addon: Path, tmp_path: Path
) -> None:
    (probe,) = run_steps(staged_addon, tmp_path, [{"method": "_http", "rpc": "solus.hello"}])

    result = ok(probe)
    assert result["no_token"] == 401
    assert result["proved"] is True and result["signed"] is True
    hello = result["envelope"]["result"]
    assert hello["protocol_version"] == 2
    assert "solus.build" in hello["methods"]


def test_save_and_export_write_new_files_and_never_overwrite(
    staged_addon: Path, tmp_path: Path
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    artifacts = workspace / "solus-artifacts"
    artifacts.mkdir()
    base = [
        build_step(workspace, plate_plan(), expected_absent=True),
        fingerprint_step("Plate"),
    ]
    _, guard_step = run_steps(staged_addon, tmp_path, base)
    guard = ok(guard_step)["fingerprint"]

    def save(**extra: Any) -> Step:
        params = {
            "workspace": str(workspace),
            "document": "Plate",
            "expected_fingerprint": guard,
            **extra,
        }
        return {"method": "solus.save_document", "params": params}

    def export(**extra: Any) -> Step:
        params = {"workspace": str(workspace), "document": "Plate", **extra}
        return {"method": "solus.export_document", "params": params}

    _, dry_save = run_steps(
        staged_addon, tmp_path, [base[0], save(path="out/plate.FCStd", dry_run=True)]
    )
    assert not (workspace / "out").exists()  # a dry run created nothing
    out = run_steps(
        staged_addon,
        tmp_path,
        [
            base[0],
            save(path="out/a.FCStd"),
            save(path="out/b.FCStd"),
            save(path="out/a.FCStd"),
            save(path="out/a.FCStd", overwrite=True),
            export(format="step", path="out/plate.step"),
            export(format="step", path="out/plate.step"),
            export(format="stl", artifact_dir=str(artifacts)),
            export(format="fcstd", artifact_dir=str(artifacts)),
            save(path="../escape.FCStd"),
        ],
    )

    dry = ok(dry_save)
    assert dry["exists"] is False and dry["rows"][0]["kind"] == "save"
    assert ok(out[1])["size_bytes"] > 0
    assert ok(out[2])["path"] == "out/b.FCStd"
    assert failure(out[3])["code"] == "file_exists"  # a.FCStd exists and is not the doc's own file
    assert ok(out[4])["path"] == "out/a.FCStd"
    assert (workspace / "out" / "plate.step").stat().st_size > 0
    assert failure(out[6])["code"] == "file_exists"
    stl, fcstd = ok(out[7]), ok(out[8])
    assert stl["artifact"]["filename"].endswith(".stl") and stl["path"] is None
    assert (artifacts / stl["artifact"]["filename"]).is_file()
    assert (artifacts / fcstd["artifact"]["filename"]).is_file()
    assert failure(out[9])["code"] == "path_outside_workspace"


def test_get_view_is_gui_only(staged_addon: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _, shot = run_steps(
        staged_addon,
        tmp_path,
        [
            build_step(workspace, plate_plan(), expected_absent=True),
            {"method": "solus.get_view", "params": {"document": "Plate"}},
        ],
    )

    error = failure(shot)
    assert error["code"] == "addon_unavailable"
    assert error["details"]["reason"] == "gui_required"
