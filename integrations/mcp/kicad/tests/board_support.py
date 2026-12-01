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
