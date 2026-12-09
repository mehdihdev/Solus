"""SOLUSDEV-249 — `tools_installed` is probed, never assumed: macOS app
bundles, Linux `which`, Windows documented roots; altium is Windows-only;
missing = false. Probes are injectable so no test touches the real machine."""

from collections.abc import Callable

import pytest

from .local_paths import overlay_module  # isort: skip

detect = overlay_module("detect")

ALL_TOOLS = ("kicad", "altium", "vscode", "freecad")


def _exists(present: set[str]) -> Callable[[str], bool]:
    return lambda path: path in present


def _which(present: dict[str, str]) -> Callable[[str], str | None]:
    return lambda name: present.get(name)


def _listdir(tree: dict[str, list[str]]) -> Callable[[str], list[str]]:
    return lambda path: list(tree.get(path, []))


def test_result_always_carries_all_four_keys() -> None:
    result = detect.tools_installed(platform="darwin", exists=_exists(set()), which=_which({}))
    assert result == {"kicad": False, "altium": False, "vscode": False, "freecad": False}


@pytest.mark.parametrize("kicad_app", ["/Applications/KiCad/KiCad.app", "/Applications/KiCad.app"])
def test_darwin_probes_both_kicad_bundle_locations(kicad_app: str) -> None:
    result = detect.tools_installed(
        platform="darwin", exists=_exists({kicad_app}), which=_which({})
    )
    assert result["kicad"] is True
    assert result["altium"] is False
    assert result["vscode"] is False


def test_darwin_vscode_bundle() -> None:
    result = detect.tools_installed(
        platform="darwin",
        exists=_exists({"/Applications/Visual Studio Code.app"}),
        which=_which({}),
    )
    assert result["vscode"] is True and result["kicad"] is False


def test_darwin_ignores_which_and_altium_is_always_false() -> None:
    result = detect.tools_installed(
        platform="darwin",
        exists=_exists({"C:\\Program Files\\Altium\\AD24\\X2.EXE"}),
        which=_which({"kicad": "/usr/local/bin/kicad", "code": "/usr/local/bin/code"}),
    )
    assert result == {"kicad": False, "altium": False, "vscode": False, "freecad": False}


def test_linux_uses_which() -> None:
    result = detect.tools_installed(
        platform="linux",
        exists=_exists({"/Applications/KiCad.app"}),
        which=_which({"kicad": "/usr/bin/kicad", "code": "/usr/bin/code"}),
    )
    assert result == {"kicad": True, "altium": False, "vscode": True, "freecad": False}


def test_linux_missing_binaries() -> None:
    result = detect.tools_installed(platform="linux", exists=_exists(set()), which=_which({}))
    assert result == {"kicad": False, "altium": False, "vscode": False, "freecad": False}


def test_windows_probes_documented_roots() -> None:
    tree = {
        "C:\\Program Files\\KiCad": ["8.0", "9.0"],
        "C:\\Program Files\\Altium": ["AD24"],
    }
    present = {
        "C:\\Program Files\\KiCad\\9.0\\bin\\kicad.exe",
        "C:\\Program Files\\Altium\\AD24\\X2.EXE",
        "C:\\Users\\me\\AppData\\Local\\Programs\\Microsoft VS Code\\Code.exe",
    }
    result = detect.tools_installed(
        platform="win32",
        exists=_exists(present),
        which=_which({}),
        listdir=_listdir(tree),
        home="C:\\Users\\me",
    )
    assert result == {"kicad": True, "altium": True, "vscode": True, "freecad": False}


def test_windows_system_wide_vscode_without_home() -> None:
    result = detect.tools_installed(
        platform="win32",
        exists=_exists({"C:\\Program Files\\Microsoft VS Code\\Code.exe"}),
        which=_which({}),
        listdir=_listdir({}),
        home="",
    )
    assert result == {"kicad": False, "altium": False, "vscode": True, "freecad": False}


def test_windows_nothing_installed() -> None:
    result = detect.tools_installed(
        platform="win32", exists=_exists(set()), which=_which({}), listdir=_listdir({}), home=""
    )
    assert result == {"kicad": False, "altium": False, "vscode": False, "freecad": False}


def test_find_tool_returns_the_launch_target_per_platform() -> None:
    assert (
        detect.find_tool(
            "kicad", platform="darwin", exists=_exists({"/Applications/KiCad/KiCad.app"})
        )
        == "KiCad"
    )
    assert (
        detect.find_tool(
            "vscode",
            platform="darwin",
            exists=_exists({"/Applications/Visual Studio Code.app"}),
        )
        == "Visual Studio Code"
    )
    assert (
        detect.find_tool("kicad", platform="linux", which=_which({"kicad": "/usr/bin/kicad"}))
        == "/usr/bin/kicad"
    )
    assert detect.find_tool("altium", platform="linux", which=_which({"altium": "/x"})) is None
    assert detect.find_tool("unknown", platform="darwin", exists=_exists(set())) is None


def test_probe_failures_read_as_not_installed() -> None:
    def boom(_path: str) -> bool:
        raise OSError("probe exploded")

    result = detect.tools_installed(platform="darwin", exists=boom, which=_which({}))
    assert result == {"kicad": False, "altium": False, "vscode": False, "freecad": False}


def test_default_probe_runs_on_this_machine_without_raising() -> None:
    result = detect.tools_installed()
    assert set(result) == set(ALL_TOOLS)
    assert all(isinstance(value, bool) for value in result.values())


def test_darwin_freecad_bundle_is_the_pinned_app_path() -> None:
    result = detect.tools_installed(
        platform="darwin", exists=_exists({"/Applications/FreeCAD.app"}), which=_which({})
    )
    assert result["freecad"] is True
    assert result["kicad"] is False and result["vscode"] is False
    assert (
        detect.find_tool(
            "freecad", platform="darwin", exists=_exists({"/Applications/FreeCAD.app"})
        )
        == "FreeCAD"
    )


def test_darwin_freecad_absent_elsewhere_on_disk() -> None:
    # A same-named bundle outside the pinned path is not trusted.
    other = {"/Users/me/Downloads/FreeCAD.app", "/opt/FreeCAD.app"}
    assert detect.find_tool("freecad", platform="darwin", exists=_exists(other)) is None


def test_linux_freecad_uses_which() -> None:
    which = _which({"freecad": "/usr/bin/freecad"})
    assert detect.find_tool("freecad", platform="linux", which=which) == "/usr/bin/freecad"
    result = detect.tools_installed(platform="linux", exists=_exists(set()), which=which)
    assert result["freecad"] is True


def test_windows_freecad_picks_the_newest_versioned_install() -> None:
    tree = {"C:\\Program Files": ["FreeCAD 0.21", "FreeCAD 1.0", "KiCad", "Other"]}
    present = {
        "C:\\Program Files\\FreeCAD 0.21\\bin\\FreeCAD.exe",
        "C:\\Program Files\\FreeCAD 1.0\\bin\\FreeCAD.exe",
    }
    found = detect.find_tool(
        "freecad", platform="win32", exists=_exists(present), listdir=_listdir(tree), home=""
    )
    assert found == "C:\\Program Files\\FreeCAD 1.0\\bin\\FreeCAD.exe"


def test_windows_freecad_ignores_lookalike_directories() -> None:
    tree = {"C:\\Program Files": ["NotFreeCAD", "freecad-evil", "..\\FreeCAD"]}
    present = {
        "C:\\Program Files\\NotFreeCAD\\bin\\FreeCAD.exe",
        "C:\\Program Files\\freecad-evil\\bin\\FreeCAD.exe",
        "C:\\Program Files\\..\\FreeCAD\\bin\\FreeCAD.exe",
    }
    result = detect.find_tool(
        "freecad", platform="win32", exists=_exists(present), listdir=_listdir(tree), home=""
    )
    assert result is None
