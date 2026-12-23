"""Solus's own device models: generic parts, never a real product's (ADR-048 item 3).

Each is one `.model` line both engines read, with the terminals it needs in SPICE order and the
names a KiCad symbol may give each terminal.
"""

from dataclasses import dataclass

REGULATOR = "regulator"
RESISTANCE = "resistance"


@dataclass(frozen=True)
class Device:
    letter: str
    spec: str
    terminals: tuple[tuple[str, ...], ...]


_DIODE = (("A", "ANODE"), ("K", "C", "CATHODE"))
_BJT = (("C",), ("B",), ("E",))
_MOS = (("D",), ("G",), ("S",))

DEVICES: dict[str, Device] = {
    "diode": Device("D", "D(Is=4e-9 N=1.9 Rs=0.5 Cjo=4p Tt=5n)", _DIODE),
    "schottky": Device("D", "D(Is=1e-6 N=1.05 Rs=0.1 Cjo=50p)", _DIODE),
    # Forward voltage at 10 mA: about 1.9 V, 2.1 V, 3.0 V.
    "led_red": Device("D", "D(Is=1e-18 N=2.0 Rs=2 Cjo=20p)", _DIODE),
    "led_green": Device("D", "D(Is=2e-20 N=2.0 Rs=2 Cjo=20p)", _DIODE),
    "led_blue_white": Device("D", "D(Is=1e-27 N=2.0 Rs=3 Cjo=20p)", _DIODE),
    "npn": Device("Q", "NPN(Is=1e-14 Bf=200 Vaf=100 Rb=10 Rc=0.5 Cje=20p Cjc=6p Tf=400p)", _BJT),
    "pnp": Device("Q", "PNP(Is=1e-14 Bf=200 Vaf=100 Rb=10 Rc=0.5 Cje=20p Cjc=6p Tf=400p)", _BJT),
    "nmos_logic": Device("M", "NMOS(Level=1 Vto=1.2 Kp=2 Lambda=0.01 Rd=0.02 Rs=0.02)", _MOS),
    "pmos_logic": Device("M", "PMOS(Level=1 Vto=-1.2 Kp=2 Lambda=0.01 Rd=0.02 Rs=0.02)", _MOS),
}
