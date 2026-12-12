"""SOLUSDEV-332: the API's fit judge is the FreeCAD add-on's, ported unchanged (both kernels must
tell SOL the same thing about the same plate)."""

from __future__ import annotations

import ast
from pathlib import Path

from solus_api.design import occ_fit

ADDON_FIT = (
    Path(__file__).resolve().parents[3] / "integrations/mcp/freecad/solus/addon/SolusFreeCAD/fit.py"
)


def _body(path: Path) -> str:
    """The module's code without its docstring."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return "\n".join(ast.unparse(node) for node in tree.body[1:])


def test_the_api_fit_judge_is_the_addons_unchanged() -> None:
    assert _body(Path(occ_fit.__file__)) == _body(ADDON_FIT)


def test_blocking_names_the_new_bodys_misfits_only() -> None:
    assert occ_fit.blocking(
        ["hole_blocked:p", "not_touching:p", "interference_present", "enters_part:p"]
    ) == ["hole_blocked:p", "enters_part:p"]
