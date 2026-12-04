"""Argument and response bounds for the read, image and export tools, and the 128 KiB input cap."""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path
from typing import Any

import pytest

from .test_server_support import (  # isort: skip
    FP_A,
    PNG,
    AddonError,
    FakeAddon,
    fake_addon,
    make_server,
    text_of,
)


def _invoke(addon: FakeAddon | None, ws: Path | None, tool: str, args: dict[str, Any]) -> Any:
    return asyncio.run(make_server(addon, ws).call(tool, args))


def _issue(result: Any) -> str:
    assert result.isError is True
    text = text_of(result)
    assert text.startswith("invalid_plan: "), text
    return text


EMPTY_DOC = {"document": "Mount", "fingerprint": FP_A, "truncated": False, "objects": []}


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("inspect_document", {"document": "Mount", "max_objects": 0}),
        ("inspect_document", {"document": "Mount", "max_objects": 501}),
        ("inspect_document", {"document": "Mount", "max_objects": True}),
        ("inspect_document", {"document": "Mount", "max_objects": 1.5}),
        ("inspect_document", {"document": "1bad"}),
        ("inspect_document", {"document": "a" * 65}),
        ("inspect_document", {}),
        ("inspect_document", {"document": "Mount", "extra": 1}),
        ("measure", {"document": "Mount", "what": "weight", "object": "Pad"}),
        ("measure", {"document": "Mount", "what": "distance", "object": "Pad"}),
        ("measure", {"document": "Mount", "what": "bbox", "object": "Pad", "other": "Body"}),
        ("measure", {"document": "Mount", "what": "bbox", "object": ""}),
        ("measure", {"document": "Mount", "what": "bbox", "object": "x" * 121}),
        ("check_clearance", {"document": "Mount", "objects": ["A"]}),
        ("check_clearance", {"document": "Mount", "objects": ["A", "A"]}),
        ("check_clearance", {"document": "Mount", "objects": [f"o{i}" for i in range(17)]}),
        ("check_clearance", {"document": "Mount", "objects": ["A", "B"], "min_clearance_mm": -1}),
        ("check_clearance", {"document": "Mount", "objects": ["A", "B"], "min_clearance_mm": 101}),
        (
            "check_clearance",
            {"document": "Mount", "objects": ["A", "B"], "min_clearance_mm": float("nan")},
        ),
        ("export_document", {"document": "Mount", "format": "obj"}),
        ("export_document", {"document": "Mount", "format": "step", "path": "a.stl"}),
        ("get_view", {"document": "Mount", "width_px": 255}),
        ("get_view", {"document": "Mount", "height_px": 1601}),
        ("get_view", {"document": "Mount", "view": "diagonal"}),
        ("get_view", {"document": "Mount", "highlight": [f"o{i}" for i in range(17)]}),
        ("get_status", {"x": 1}),
        ("list_documents", {"x": 1}),
    ],
)
def test_out_of_bounds_arguments_are_invalid_plan(tool: str, args: dict[str, Any]) -> None:
    with fake_addon() as addon:
        _issue(_invoke(addon, None, tool, args))

        assert addon.calls == []  # refused before any RPC


def test_boundary_values_are_accepted() -> None:
    with fake_addon() as addon:
        addon.handlers["solus.inspect_document"] = lambda _p: EMPTY_DOC
        for count in (1, 500):
            result = _invoke(
                addon, None, "inspect_document", {"document": "M", "max_objects": count}
            )
            assert result.isError is False

        sent = [c[1]["max_objects"] for c in addon.calls if c[0] == "solus.inspect_document"]
        assert sent == [1, 500]


def test_max_objects_defaults_to_200() -> None:
    with fake_addon() as addon:
        addon.handlers["solus.inspect_document"] = lambda _p: EMPTY_DOC

        _invoke(addon, None, "inspect_document", {"document": "Mount"})

        assert addon.last("solus.inspect_document") == {"document": "Mount", "max_objects": 200}


def test_input_over_128_kib_is_refused() -> None:
    with fake_addon() as addon:
        args = {"document": "Mount", "what": "bbox", "object": "x" * (129 * 1024)}

        assert "plan_too_large" in _issue(_invoke(addon, None, "measure", args))
        assert addon.calls == []


def test_list_documents_needs_a_workspace_to_relativize_paths() -> None:
    with fake_addon() as addon:
        result = _invoke(addon, None, "list_documents", {})

        assert text_of(result).startswith("path_outside_workspace: ")


def test_list_documents_over_32_is_refused(tmp_path: Path) -> None:
    with fake_addon() as addon:
        addon.handlers["solus.list_documents"] = lambda _p: {
            "documents": [{"name": f"D{i}"} for i in range(33)]
        }

        result = _invoke(addon, tmp_path, "list_documents", {})

        assert text_of(result).startswith("op_failed: ")
        assert "response_too_large" in text_of(result)


def test_inspect_step_checks_extension_and_existence(tmp_path: Path) -> None:
    with fake_addon() as addon:
        _issue(_invoke(addon, tmp_path, "inspect_step", {"path": "a.txt"}))
        missing = _invoke(addon, tmp_path, "inspect_step", {"path": "a.step"})

        assert text_of(missing).startswith("file_not_found: ")
        assert addon.calls == []


def test_inspect_step_refuses_files_over_50_mib(tmp_path: Path) -> None:
    big = tmp_path / "big.step"
    with big.open("wb") as handle:
        handle.truncate(50 * 1024 * 1024 + 1)
    with fake_addon() as addon:
        result = _invoke(addon, tmp_path, "inspect_step", {"path": "big.step"})

        assert "out_of_range" in _issue(result)
        assert addon.calls == []


def test_inspect_step_sends_workspace_and_path(tmp_path: Path) -> None:
    (tmp_path / "w.STEP").write_bytes(b"ISO")
    with fake_addon() as addon:
        addon.handlers["solus.inspect_step"] = lambda _p: {"path": "w.STEP", "face_count": 1}

        result = _invoke(addon, tmp_path, "inspect_step", {"path": "w.STEP"})

        assert result.isError is False
        assert addon.last("solus.inspect_step") == {
            "workspace": str(tmp_path.resolve()), "path": "w.STEP",
        }  # fmt: skip
        assert result.structuredContent == {"path": "w.STEP", "face_count": 1}


def _view_handler(png: bytes) -> Any:
    return lambda _p: {"width_px": 256, "height_px": 256,
                       "png_base64": base64.b64encode(png).decode()}  # fmt: skip


def test_get_view_returns_an_image_block_and_publishes_the_artifact(tmp_path: Path) -> None:
    with fake_addon() as addon:
        addon.handlers["solus.get_view"] = _view_handler(PNG)

        result = _invoke(addon, tmp_path, "get_view", {"document": "Mount", "width_px": 256})

        assert result.isError is False
        images = [b for b in result.content if b.type == "image"]
        assert len(images) == 1 and images[0].mimeType == "image/png"
        assert base64.b64decode(images[0].data) == PNG
        structured = result.structuredContent
        assert structured["artifact"]["size_bytes"] == len(PNG)
        published = tmp_path / structured["artifact_path"]
        assert published.read_bytes() == PNG and published.parent.name == "solus-artifacts"
        assert addon.last("solus.get_view")["view"] == "isometric"
        assert addon.last("solus.get_view")["width_px"] == 256


@pytest.mark.parametrize(
    "png",
    [b"GIF89a" + b"\0" * 32, b"", b"\x89PNG\r\n\x1a\n" + b"\0" * (2 * 1024 * 1024)],
)
def test_get_view_refuses_non_png_or_oversized_images(tmp_path: Path, png: bytes) -> None:
    with fake_addon() as addon:
        addon.handlers["solus.get_view"] = _view_handler(png)

        result = _invoke(addon, tmp_path, "get_view", {"document": "Mount"})

        assert result.isError is True and text_of(result).startswith("op_failed: ")
        assert not (tmp_path / "solus-artifacts").exists()


def test_get_view_refuses_invalid_base64(tmp_path: Path) -> None:
    with fake_addon() as addon:
        addon.handlers["solus.get_view"] = lambda _p: {"png_base64": "@@@not base64@@@"}

        result = _invoke(addon, tmp_path, "get_view", {"document": "Mount"})

        assert text_of(result).startswith("op_failed: ")


def test_get_view_headless_passes_the_gui_required_reason(tmp_path: Path) -> None:
    def headless(_p: dict[str, Any]) -> dict[str, Any]:
        raise AddonError("addon_unavailable", {"reason": "gui_required"})

    with fake_addon() as addon:
        addon.handlers["solus.get_view"] = headless

        result = _invoke(addon, tmp_path, "get_view", {"document": "Mount"})

        assert text_of(result).startswith("addon_unavailable: ")
        assert "gui_required" in text_of(result)


def test_export_without_path_publishes_an_artifact(tmp_path: Path) -> None:
    def export(params: dict[str, Any]) -> dict[str, Any]:
        (Path(params["artifact_dir"]) / "Mount.step").write_bytes(b"ISO-10303")
        return {"document": "Mount", "format": "step", "path": None,
                "artifact": {"filename": "Mount.step", "size_bytes": 9},
                "size_bytes": 9, "sha256": FP_A}  # fmt: skip

    with fake_addon() as addon:
        addon.handlers["solus.export_document"] = export

        result = _invoke(
            addon, tmp_path, "export_document", {"document": "Mount", "format": "step"}
        )

        assert result.isError is False
        structured = result.structuredContent
        assert structured["artifact_path"] == "solus-artifacts/Mount.step"
        assert structured["artifact"] == {"filename": "Mount.step", "size_bytes": 9}
        sent = Path(addon.last("solus.export_document")["artifact_dir"])
        assert sent.is_relative_to(tmp_path.resolve())


def test_export_artifact_name_from_the_add_on_is_confined(tmp_path: Path) -> None:
    with fake_addon() as addon:
        addon.handlers["solus.export_document"] = lambda _p: {
            "document": "Mount", "format": "step", "path": None,
            "artifact": {"filename": "../../etc/passwd", "size_bytes": 9},
            "size_bytes": 9, "sha256": FP_A,
        }  # fmt: skip

        result = _invoke(
            addon, tmp_path, "export_document", {"document": "Mount", "format": "step"}
        )

        assert result.isError is True
        assert "artifact_path" not in (result.structuredContent or {})


def test_export_with_path_refuses_an_existing_file(tmp_path: Path) -> None:
    (tmp_path / "out.step").write_bytes(b"old")
    with fake_addon() as addon:
        args = {"document": "Mount", "format": "step", "path": "out.step"}

        result = _invoke(addon, tmp_path, "export_document", args)

        assert text_of(result).startswith("file_exists: ")
        assert addon.calls == []


def test_export_with_path_sends_the_confined_new_path(tmp_path: Path) -> None:
    with fake_addon() as addon:
        addon.handlers["solus.export_document"] = lambda _p: {
            "document": "Mount", "format": "stl", "path": "cad/o.stl", "artifact": None,
            "size_bytes": 3, "sha256": FP_A,
        }  # fmt: skip
        args = {"document": "Mount", "format": "stl", "path": "cad/o.stl"}

        result = _invoke(addon, tmp_path, "export_document", args)

        assert result.isError is False
        sent = addon.last("solus.export_document")
        assert sent["path"] == "cad/o.stl" and sent["workspace"] == str(tmp_path.resolve())
        assert "artifact_path" not in result.structuredContent


def test_get_status_reports_an_unreachable_add_on_without_raising() -> None:
    result = _invoke(None, None, "get_status", {})

    assert result.isError is False
    assert result.structuredContent == {
        "addon": {"reachable": False, "reason": "not_running", "protocol_version": None,
                  "addon_version": None, "freecad_version": None, "gui": None},
        "workspace_configured": False,
        "active_document": None,
    }  # fmt: skip


def test_get_status_reports_a_reachable_add_on(tmp_path: Path) -> None:
    with fake_addon() as addon:
        addon.handlers["solus.status"] = lambda _p: {
            "active_document": "Mount", "document_count": 1, "busy": False,
        }  # fmt: skip

        result = _invoke(addon, tmp_path, "get_status", {})

        assert result.structuredContent == {
            "addon": {"reachable": True, "reason": None, "protocol_version": 1,
                      "addon_version": "0.1.0", "freecad_version": "26.3", "gui": True},
            "workspace_configured": True,
            "active_document": "Mount",
        }  # fmt: skip


def test_other_tools_are_addon_unavailable_when_unreachable() -> None:
    result = _invoke(None, None, "inspect_document", {"document": "Mount"})

    assert result.isError is True
    assert text_of(result).startswith("addon_unavailable: ")
    assert "details:" in text_of(result)
