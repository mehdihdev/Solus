"""SOLUSDEV-331 T7a: a folder scan detects `.FCStd` files as FreeCAD projects."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError
from solus_api.connectors.contracts import Domain
from solus_api.connectors.local_folder import (
    CLONE_KEY,
    PROJECT_KINDS,
    FolderScan,
    ScannedFile,
    derive_local_graph,
    detected_entries,
)
from solus_api.routers.local_folder import _TOOL_FOR_KIND, _open_targets


def _scan(*files: tuple[list[str], str]) -> FolderScan:
    return FolderScan.model_validate(
        {
            "schema_version": 1,
            "root_name": "wrist",
            "digest": "d" * 32,
            "files": [
                {"parts": parts, "size": 10, "hash": "1" * 32, "tool": tool}
                for parts, tool in files
            ],
        }
    )


def _graph(scan: FolderScan) -> Any:
    return derive_local_graph(scan, machine_name="bench-mac", gitlab_host=None)


def test_a_scanned_fcstd_file_validates_with_the_freecad_tool() -> None:
    file = ScannedFile(parts=["cad", "Mount.FCStd"], size=1, tool="freecad")
    assert file.tool == "freecad" and file.path == "cad/Mount.FCStd"
    with pytest.raises(ValidationError):
        ScannedFile(parts=["cad", "Mount.FCStd"], size=1, tool="freecadx")  # type: ignore[arg-type]


def test_each_fcstd_file_is_one_mechanical_project_node() -> None:
    graph = _graph(_scan((["cad", "Mount.FCStd"], "freecad"), (["cad", "Plate.FCStd"], "freecad")))

    nodes = [e for e in graph.entities if e.type == PROJECT_KINDS["freecad"]]
    assert PROJECT_KINDS["freecad"] == "freecad_project"
    assert sorted(n.name for n in nodes) == ["Mount", "Plate"]
    assert {n.domain for n in nodes} == {Domain.MECHANICAL}
    mount = next(n for n in nodes if n.name == "Mount")
    assert mount.properties["project_file"] == "cad/Mount.FCStd"
    assert mount.properties["path"] == "cad"
    assert graph.open_paths[mount.source_key] == "cad/Mount.FCStd"
    assert {(r.from_key, r.to_key) for r in graph.relations if r.type == "contains"} >= {
        (CLONE_KEY, n.source_key) for n in nodes
    }


def test_detected_entries_name_the_freecad_tool() -> None:
    graph = _graph(_scan((["Mount.FCStd"], "freecad")))

    (entry,) = [e for e in detected_entries(graph) if e["tool"] == "freecad"]
    assert entry["name"] == "Mount" and entry["path"] == "Mount.FCStd"


def test_same_stem_in_two_folders_stay_two_nodes() -> None:
    graph = _graph(_scan((["a", "Mount.FCStd"], "freecad"), (["b", "Mount.FCStd"], "freecad")))

    keys = [e.source_key for e in graph.entities if e.type == PROJECT_KINDS["freecad"]]
    assert len(keys) == len(set(keys)) == 2


def test_generic_cad_files_are_still_a_cad_folder() -> None:
    graph = _graph(_scan((["mech", "frame.step"], "cad")))

    assert [e.type for e in graph.entities if e.type != "local_folder"] == ["cad_folder"]


def test_freecad_projects_open_in_freecad_when_installed() -> None:
    assert _TOOL_FOR_KIND[PROJECT_KINDS["freecad"]] == "freecad"
    assert _open_targets("freecad_project", {"freecad": True})[0] == "freecad"
    assert _open_targets("freecad_project", {"freecad": False}) == ["system"]
    assert "freecad" not in _open_targets("kicad_project", {"freecad": True})
