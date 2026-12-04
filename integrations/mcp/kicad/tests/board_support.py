"""Shared board fixtures for the PCB tool tests (no test lives here)."""

from pathlib import Path

from test_overlay_support import FORK  # noqa: F401  # isort: skip

FIXTURES = Path(__file__).parent / "fixtures" / "pcb"

HEADER = (
    '(kicad_pcb (version 20260206) (generator "pcbnew") (generator_version "10.0")\n'
    "\t(general (thickness 1.6) (legacy_teardrops no))\n"
    '\t(paper "A4")\n'
    '\t(layers (0 "F.Cu" signal) (2 "B.Cu" signal) (5 "F.SilkS" user "F.Silkscreen")'
    ' (7 "B.SilkS" user "B.Silkscreen") (1 "F.Mask" user) (3 "B.Mask" user)'
    ' (25 "Edge.Cuts" user) (31 "F.CrtYd" user "F.Courtyard") (29 "B.CrtYd" user "B.Courtyard")'
    ' (35 "F.Fab" user) (33 "B.Fab" user))\n'
    "\t(setup (pad_to_mask_clearance 0))\n"
)
EMPTY_BOARD = (HEADER + ")\n").encode()


def footprint(
    reference: str,
    uuid: str,
    *,
    at: str = "10 10",
    layer: str = "F.Cu",
    library: str = "Resistor_SMD:R_0603_1608Metric",
    nets: tuple[str | None, str | None] = ("N1", "N2"),
) -> str:
    """A two-pad 0603-style footprint in KiCad 10 board form."""

    def pad(number: str, x: str, net: str | None) -> str:
        net_node = f' (net "{net}")' if net else ""
        return (
            f'(pad "{number}" smd roundrect (at {x} 0) (size 0.8 0.95)'
            f' (layers "{layer}" "{layer[0]}.Mask" "{layer[0]}.Paste"){net_node}'
            f' (uuid "{uuid}-p{number}"))'
        )

    return (
        f'\t(footprint "{library}" (layer "{layer}") (uuid "{uuid}") (at {at})\n'
        f'\t\t(property "Reference" "{reference}" (at 0 -1.4 0) (layer "{layer[0]}.SilkS")'
        f' (uuid "{uuid}-r") (effects (font (size 1 1) (thickness 0.15))))\n'
        f'\t\t(property "Value" "10k" (at 0 1.4 0) (layer "{layer[0]}.Fab")'
        f' (uuid "{uuid}-v") (effects (font (size 1 1) (thickness 0.15))))\n'
        f"\t\t{pad('1', '-0.825', nets[0])}\n\t\t{pad('2', '0.825', nets[1])}\n\t)\n"
    )


def board_with(*parts: str) -> bytes:
    return (HEADER + "".join(parts) + ")\n").encode()


def _library_footprint(name: str, pads: list[tuple[str, float, float, str]], attr: str) -> str:
    """A KiCad 10 library footprint (no uuids, as the installed libraries are)."""
    body = "".join(
        f'\t(pad "{number}" {kind} (at {x} {y}) (size 0.8 0.9)'
        f' (layers "F.Cu" "F.Mask" "F.Paste"))\n'
        if kind != "np_thru_hole"
        else f'\t(pad "" np_thru_hole circle (at {x} {y}) (size 2.2 2.2) (drill 2.2)'
        ' (layers "*.Cu" "*.Mask"))\n'
        for number, x, y, kind in pads
    )
    return (
        f'(footprint "{name}"\n\t(version 20260206)\n\t(generator "test")\n\t(layer "F.Cu")\n'
        f'\t(descr "test {name}")\n'
        f'\t(property "Reference" "REF**" (at 0 -1.4 0) (layer "F.SilkS")'
        f" (effects (font (size 1 1) (thickness 0.15))))\n"
        f'\t(property "Value" "{name}" (at 0 1.4 0) (layer "F.Fab")'
        f" (effects (font (size 1 1) (thickness 0.15))))\n"
        f"\t(attr {attr})\n"
        f'\t(fp_line (start -1 -1) (end 1 -1) (stroke (width 0.1) (type solid)) (layer "F.Fab"))\n'
        f"{body}\t(embedded_fonts no)\n)\n"
    )


def write_library(root: Path) -> Path:
    """Fake installed footprint libraries with the parts of the camera adapter."""
    two: list[tuple[str, float, float, str]] = [
        ("1", -0.825, 0.0, "smd roundrect"),
        ("2", 0.825, 0.0, "smd roundrect"),
    ]
    parts: dict[str, dict[str, tuple[list[tuple[str, float, float, str]], str]]] = {
        "Resistor_SMD": {"R_0603_1608Metric": (two, "smd")},
        "Capacitor_SMD": {"C_0603_1608Metric": (two, "smd")},
        "LED_SMD": {"LED_0603_1608Metric": (two, "smd")},
        "MountingHole": {
            "MountingHole_2.2mm_M2": ([("", 0, 0, "np_thru_hole")], "exclude_from_bom")
        },
        "Connector_FFC-FPC": {
            "Hirose_FH12-22S-0.5SH_1x22-1MP_P0.50mm_Horizontal": (
                [(str(n), -5.25 + 0.5 * (n - 1), -1.85, "smd rect") for n in range(1, 23)]
                + [("MP", -7.15, 1.4, "smd rect"), ("MP", 7.15, 1.4, "smd rect")],
                "smd",
            ),
            "TE_1-84953-5_1x15-1MP_P1.0mm_Horizontal": (
                [(str(n), -7.0 + (n - 1), 1.85, "smd rect") for n in range(1, 16)]
                + [("MP", -9.0, -1.4, "smd rect"), ("MP", 9.0, -1.4, "smd rect")],
                "smd",
            ),
        },
    }
    for library, footprints in parts.items():
        directory = root / f"{library}.pretty"
        directory.mkdir(parents=True)
        for name, (pads, attr) in footprints.items():
            (directory / f"{name}.kicad_mod").write_text(_library_footprint(name, pads, attr))
    return root


FAKE_FILLING_CLI = """#!{python}
import json, sys
argv = sys.argv[1:]
with open({record!r}, "w") as record:
    json.dump(argv, record)
board = argv[-1]
if {mode!r} == "fail":
    sys.exit(3)
if "--save-board" in argv and {mode!r} == "fill":
    lines = open(board).read().split("\\n")
    out = []
    for line in lines:
        if line.lstrip().startswith("(zone"):
            poly = ' (filled_polygon (layer "F.Cu") (pts (xy 1 1) (xy 2 2) (xy 3 1))))'
            line = line.rstrip()[:-1] + poly
        out.append(line)
    open(board, "w").write("\\n".join(out))
if "--output" in argv:
    open(argv[argv.index("--output") + 1], "w").write({report!r})
"""


def install_fake_cli(
    directory: Path, *, mode: str = "fill", report: str = "{}"
) -> tuple[Path, Path]:
    """A fake kicad-cli (a Python script outside the workspace) and where it records its argv."""
    import stat
    import sys

    directory.mkdir(parents=True, exist_ok=True)
    cli, record = directory / "kicad-cli", directory / "argv.json"
    cli.write_text(
        FAKE_FILLING_CLI.format(python=sys.executable, record=str(record), mode=mode, report=report)
    )
    cli.chmod(cli.stat().st_mode | stat.S_IXUSR)
    return cli, record
