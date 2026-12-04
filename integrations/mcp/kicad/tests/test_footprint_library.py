"""Installed footprint resolution: fixed roots only, bounded, no-follow, fingerprinted."""

import os
import subprocess
from pathlib import Path

import pytest

from test_overlay_support import SOLUS  # noqa: F401  # isort: skip
from solus.development import footprint_library
from solus.development.footprint_library import FootprintResolver, installed_footprint_root
from solus.development.models import DevelopmentError, fingerprint

R0603 = (
    b'(footprint "R_0603_1608Metric" (version 20260206) (generator "test") (layer "F.Cu")\n'
    b'\t(property "Reference" "REF**" (at 0 -1.4 0) (layer "F.SilkS"))\n'
    b'\t(pad "1" smd roundrect (at -0.8 0) (size 0.8 0.9) (layers "F.Cu" "F.Mask" "F.Paste"))\n'
    b'\t(pad "2" smd roundrect (at 0.8 0) (size 0.8 0.9) (layers "F.Cu" "F.Mask" "F.Paste"))\n)\n'
)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    library = tmp_path / "libs" / "Resistor_SMD.pretty"
    library.mkdir(parents=True)
    (library / "R_0603_1608Metric.kicad_mod").write_bytes(R0603)
    return tmp_path / "libs"


def test_resolves_an_installed_footprint_with_a_stable_fingerprint(root: Path) -> None:
    first = FootprintResolver(root).resolve("Resistor_SMD:R_0603_1608Metric")
    again = FootprintResolver(root).resolve("Resistor_SMD:R_0603_1608Metric")
    assert first.library_id == "Resistor_SMD:R_0603_1608Metric"
    assert first.name == "R_0603_1608Metric"
    assert first.data == R0603
    assert first.fingerprint == fingerprint(R0603) == again.fingerprint
    assert [pad for pad in first.pad_numbers] == ["1", "2"]


@pytest.mark.parametrize(
    "library_id",
    [
        "",
        "NoColon",
        "A:B:C",
        ":Name",
        "Lib:",
        "../Lib:Name",
        "Lib:../Name",
        "Lib/x:Name",
        "Lib:Na/me",
        "Lib:Na\\me",
        "Lib:Na\x00me",
        "Lib:Na\nme",
        ".:Name",
        "Lib:..",
        "Lib:" + "N" * 200,
        None,
        7,
    ],
)
def test_unsafe_library_ids_are_refused(root: Path, library_id: object) -> None:
    with pytest.raises(DevelopmentError) as raised:
        FootprintResolver(root).resolve(library_id)  # type: ignore[arg-type]
    assert raised.value.reason == "library_unavailable"


def test_missing_footprint_is_refused_without_naming_paths(root: Path) -> None:
    with pytest.raises(DevelopmentError) as raised:
        FootprintResolver(root).resolve("Resistor_SMD:Nope")
    assert raised.value.reason == "library_unavailable"
    assert str(root) not in str(raised.value)


def test_symlinked_footprint_and_library_directory_are_refused(root: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.kicad_mod"
    outside.write_bytes(R0603)
    (root / "Resistor_SMD.pretty" / "Link.kicad_mod").symlink_to(outside)
    other = tmp_path / "elsewhere.pretty"
    other.mkdir()
    (other / "R_0603_1608Metric.kicad_mod").write_bytes(R0603)
    (root / "Evil.pretty").symlink_to(other)
    for library_id in ("Resistor_SMD:Link", "Evil:R_0603_1608Metric"):
        with pytest.raises(DevelopmentError) as raised:
            FootprintResolver(root).resolve(library_id)
        assert raised.value.reason == "library_unavailable"


def test_fifo_footprint_is_refused_without_waiting(root: Path) -> None:
    os.mkfifo(root / "Resistor_SMD.pretty" / "Pipe.kicad_mod")
    with pytest.raises(DevelopmentError) as raised:
        FootprintResolver(root).resolve("Resistor_SMD:Pipe")
    assert raised.value.reason == "library_unavailable"


def test_oversized_footprint_is_refused(root: Path) -> None:
    big = b'(footprint "Big"' + b" " * footprint_library.MAX_FOOTPRINT_BYTES + b")"
    (root / "Resistor_SMD.pretty" / "Big.kicad_mod").write_bytes(big)
    with pytest.raises(DevelopmentError) as raised:
        FootprintResolver(root).resolve("Resistor_SMD:Big")
    assert raised.value.reason == "file_too_large"


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (b'(footprint "Other" (layer "F.Cu"))', "library_unavailable"),
        (b"(kicad_symbol_lib (version 1))", "library_unavailable"),
        (b'(footprint "Bad" (layer "F.Cu")', "library_unavailable"),
        (b'(footprint "Bad" (layer "F.Cu")) (extra)', "library_unavailable"),
    ],
)
def test_malformed_or_mismatched_footprints_are_refused(
    root: Path, body: bytes, reason: str
) -> None:
    (root / "Resistor_SMD.pretty" / "Bad.kicad_mod").write_bytes(body)
    with pytest.raises(DevelopmentError) as raised:
        FootprintResolver(root).resolve("Resistor_SMD:Bad")
    assert raised.value.reason == reason


def test_native_root_precedes_the_flatpak_probe(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(footprint_library, "_native_footprint_roots", lambda: [root])
    assert installed_footprint_root() == root.resolve()


def test_no_installed_root_is_a_stable_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(footprint_library, "_native_footprint_roots", lambda: [])

    def no_flatpak(*args: object, **kwargs: object) -> object:
        raise OSError("no flatpak")

    monkeypatch.setattr(subprocess, "run", no_flatpak)
    with pytest.raises(DevelopmentError) as raised:
        installed_footprint_root()
    assert raised.value.reason == "library_unavailable"


def test_duplicate_pad_numbers_are_legal_and_reported(root: Path) -> None:
    body = b'(footprint "Dup" (layer "F.Cu") (pad "MP" smd rect) (pad "MP" smd rect))'
    (root / "Resistor_SMD.pretty" / "Dup.kicad_mod").write_bytes(body)
    assert FootprintResolver(root).resolve("Resistor_SMD:Dup").pad_numbers == ["MP", "MP"]
