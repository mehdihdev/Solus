"""SOLUSDEV-331 live finding: the build_design card read "Import [REDACTED]" and "Save to
[REDACTED]", so the person could not see what file they were approving. A FreeCAD plan's own
workspace paths are call-bound display paths, held to the same conservative shape as KiCad's."""

from solus_api.agent.tools.untrusted import call_display_paths, redact_text

PLAN = {
    "ops": [
        {"op": "import_step", "path": "cad/so101/Wrist_Roll_Follower_SO101.step"},
        {"op": "body", "id": "b"},
        {"op": "save", "path": "cad/so101/Wrist_Camera_Mount_SO101.FCStd"},
    ]
}


def test_a_plans_import_and_save_paths_are_shown_on_its_card() -> None:
    for tool in ("freecad.build_design", "design.dry_run"):
        shown = call_display_paths(tool, {"plan": PLAN, "expected_absent": True})

        assert shown == {
            "cad/so101/Wrist_Roll_Follower_SO101.step",
            "cad/so101/Wrist_Camera_Mount_SO101.FCStd",
        }


def test_save_document_shows_its_path() -> None:
    shown = call_display_paths("freecad.save_document", {"path": "cad/mount.FCStd"})

    assert shown == {"cad/mount.FCStd"}


def test_unsafe_or_secret_looking_paths_stay_hidden() -> None:
    plan = {
        "ops": [{"op": "save", "path": "../etc/passwd"}, {"op": "save", "path": "a/token.FCStd"}]
    }

    assert call_display_paths("freecad.build_design", {"plan": plan}) == frozenset()


def test_malformed_plans_show_nothing() -> None:
    for plan in (None, "x", {"ops": "x"}, {"ops": [None, {"path": 3}]}):
        assert call_display_paths("freecad.build_design", {"plan": plan}) == frozenset()


def test_an_allowed_path_survives_redaction_in_a_row() -> None:
    allowed = call_display_paths("freecad.build_design", {"plan": PLAN})
    row = "Save to cad/so101/Wrist_Camera_Mount_SO101.FCStd"

    assert redact_text(row, allowed_paths=allowed) == row
