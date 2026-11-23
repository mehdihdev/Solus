"""The motor_driver fixture read by the repo's real KiCad parser and connector mapping."""

from __future__ import annotations

import re

import pytest
from fixtures.motor_driver_board import (
    EXPECTED_PIN_ROWS,
    FIRMWARE_PATH,
    NETLIST_PATH,
    PROJECT_PATH,
    ROSTER,
    UNCONNECTED_PIN,
)
from solus_api.connectors.eda import build_graph
from solus_api.connectors.kicad import KicadConnector
from solus_api.connectors.kicad_formats import detect_kicad_format


@pytest.fixture(scope="module")
def netlist():  # type: ignore[no-untyped-def]
    return KicadConnector().parse(NETLIST_PATH.read_text())


def test_detected_by_content_and_parsed_warning_free(netlist) -> None:  # type: ignore[no-untyped-def]
    assert detect_kicad_format(NETLIST_PATH.read_text()) == "sexpr_netlist"
    assert not netlist.warnings
    assert "/home" not in NETLIST_PATH.read_text()


def test_roster_is_pinned(netlist) -> None:  # type: ignore[no-untyped-def]
    got = {
        c.designator: (
            c.value,
            c.part_number,
            f"{c.properties['libsource']}",
        )
        for c in netlist.components
    }
    assert got == ROSTER


def test_fields_survive_as_properties(netlist) -> None:  # type: ignore[no-untyped-def]
    props = {c.designator: c.properties for c in netlist.components}
    assert props["U2"]["Gain"] == "20"
    assert props["J3"]["Bitrate"] == "1000000"
    assert {props[q]["Id"] for q in ("Q1", "Q2", "Q3", "Q4")} == {"60A"}


def test_graph_edges_carry_the_mcu_pin_functions(netlist) -> None:  # type: ignore[no-untyped-def]
    entities, relations, errors = build_graph(netlist)
    assert errors == []
    assert {e.source_key for e in entities} >= {"U1", "net:ISENSE", "net:GND"}
    rows = tuple(
        (fn, pin, rel.properties["net"])
        for rel in relations
        if rel.from_key == "U1"
        for pin, fn in rel.properties.get("pin_functions", {}).items()
        if fn.startswith("P") and fn != "PB1"
    )
    assert {r[:3] for r in rows} == {r[:3] for r in EXPECTED_PIN_ROWS}


def test_far_ends_of_the_signal_nets(netlist) -> None:  # type: ignore[no-untyped-def]
    nets = {n.name: {f"{x.designator}:{x.pin}" for x in n.nodes} for n in netlist.nets}
    for fn, pin, net, other in EXPECTED_PIN_ROWS:
        assert nets[net] == {f"U1:{pin}", other}, fn
    assert nets["CANH"] == {"U3:7", "J3:1"}
    assert nets["CANL"] == {"U3:6", "J3:2"}
    assert nets["SHUNT_P"] >= {"R12:1", "U2:6"}


def test_pb1_is_on_no_net(netlist) -> None:  # type: ignore[no-untyped-def]
    name, pin = UNCONNECTED_PIN
    nodes = [(n.designator, n.pin, n.pin_function) for net in netlist.nets for n in net.nodes]
    assert ("U1", pin, name) not in nodes
    assert all(not (d == "U1" and p == pin) for d, p, _ in nodes)
    assert all(f != name for _, _, f in nodes)


def test_firmware_has_the_deliberate_mismatch() -> None:
    text = FIRMWARE_PATH.read_text()
    assert re.search(r"^#define ISENSE_PIN PB1$", text, re.M)
    assert "analogRead(ISENSE_PIN)" in text
    assert "const float ISENSE_GAIN = 20.0f;" in text
    assert "CAN.begin(1000000);" in text
    assert "analogWrite(PA8, duty);" in text
    assert "PB0" not in text


def test_project_file_is_json_settings_only() -> None:
    import json

    assert json.loads(PROJECT_PATH.read_text())["meta"]["filename"] == "motor_driver.kicad_pro"
