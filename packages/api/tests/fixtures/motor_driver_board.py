"""Paths and pinned facts of the motor_driver custom-board fixture (SOLUSDEV-326 P9-T1).

A board a user designed: STM32G431 + DRV8701 half-bridge driver, a 10 mOhm shunt R12 read through a
gain-20 amplifier into PB0 (net ISENSE), encoder connector J2, CAN through U3 to J3. The firmware
deliberately reads the current on PB1 (`#define ISENSE_PIN PB1`): the one mismatch with the
schematic. The fixture lives once on disk under `motor_driver_board/`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from fixtures.kicad_project import find_repo_root

FIXTURE_DIR: Final = (
    find_repo_root(Path(__file__))
    / "packages"
    / "api"
    / "tests"
    / "fixtures"
    / "motor_driver_board"
)
NETLIST_PATH: Final = FIXTURE_DIR / "hardware" / "motor_driver.net"
PROJECT_PATH: Final = FIXTURE_DIR / "hardware" / "motor_driver.kicad_pro"
FIRMWARE_PATH: Final = FIXTURE_DIR / "fw" / "motor_driver" / "motor_driver.ino"

#: refdes -> (value, MPN or None, libsource "lib:part")
ROSTER: Final[dict[str, tuple[str, str | None, str]]] = {
    "U1": ("STM32G431CBTx", "STM32G431CBT6", "MCU_ST_STM32G4:STM32G431CBTx"),
    "U2": ("DRV8701", "DRV8701ERGER", "Driver_Motor:DRV8701"),
    "U3": ("TCAN1042", "TCAN1042DRQ1", "Interface_CAN_LIN:TCAN1042"),
    "Q1": ("60V N-FET", "BSC016N06NS", "Device:Q_NMOS_GDS"),
    "Q2": ("60V N-FET", "BSC016N06NS", "Device:Q_NMOS_GDS"),
    "Q3": ("60V N-FET", "BSC016N06NS", "Device:Q_NMOS_GDS"),
    "Q4": ("60V N-FET", "BSC016N06NS", "Device:Q_NMOS_GDS"),
    "R12": ("10m", "WSL251210L00FEA", "Device:R"),
    "J1": ("Motor", None, "Connector_Generic:Conn_01x02"),
    "J2": ("Encoder", None, "Connector_Generic:Conn_01x04"),
    "J3": ("CAN", None, "Connector_Generic:Conn_01x02"),
    "TH1": ("NTC 10k", "NCP18XH103F03RB", "Device:Thermistor_NTC"),
    "C1": ("10uF", None, "Device:C"),
    "C2": ("100nF", None, "Device:C"),
    "C3": ("100nF", None, "Device:C"),
    "C4": ("100nF", None, "Device:C"),
}

#: U1 (pin function, pin number, net, the other end's refdes:pin). PB1 (pin 19) is on no net.
EXPECTED_PIN_ROWS: Final[tuple[tuple[str, str, str, str], ...]] = (
    ("PA8", "29", "M1_PWM", "U2:4"),
    ("PB0", "18", "ISENSE", "U2:5"),
    ("PA0", "10", "ENC_A", "J2:1"),
    ("PA1", "11", "ENC_B", "J2:2"),
    ("PA11", "32", "CAN_RX", "U3:4"),
    ("PA12", "33", "CAN_TX", "U3:1"),
    ("PA4", "14", "DRV_TEMP", "TH1:1"),
)
UNCONNECTED_PIN: Final = ("PB1", "19")
