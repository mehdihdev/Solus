"""Bounds and strictness of the board reader (SOLUSDEV-326 P9 review fixes)."""

from __future__ import annotations

import time
import uuid
from typing import Any

import pytest
from fixtures.motor_driver_board import NETLIST_PATH
from livebench.recognition.firmware import FirmwareFinding
from solus_api.agent.interfaces import EdgeRead, EntityRead, GraphContext
from solus_api.checkers.attributes import CONNECTED_TO
from solus_api.graph import kinds
from solus_api.hardware import board_design as bd
from test_board_design import _graph


class _B:
    """A tiny hand-built netlist."""

    def __init__(self) -> None:
        self.ents: list[EntityRead] = []
        self.edges: list[EdgeRead] = []

    def part(self, name: str, **attrs: Any) -> EntityRead:
        e = EntityRead(
            id=uuid.uuid4(), kind=kinds.COMPONENT, domain="electrical", name=name, attrs=attrs
        )
        self.ents.append(e)
        return e

    def net(self, name: str) -> EntityRead:
        e = EntityRead(id=uuid.uuid4(), kind=kinds.NET, domain="electrical", name=name, attrs={})
        self.ents.append(e)
        return e

    def link(self, part: EntityRead, net: EntityRead, pins: list[str]) -> None:
        self.edges.append(
            EdgeRead(
                src_id=part.id,
                dst_id=net.id,
                relation_type=CONNECTED_TO,
                domain_pair="electrical<->electrical",
                confidence=1.0,
                attrs={"pins": pins},
            )
        )

    def graph(self) -> GraphContext:
        return GraphContext(entities=self.ents, edges=self.edges)


def _big(n: int) -> tuple[GraphContext, EntityRead]:
    b = _B()
    sig, sig2 = b.net("SIG"), b.net("SIG2")
    mcu = b.part("U0", libsource="MCU_X:Y", value="chip")
    parts = [mcu]
    parts += [b.part(f"R{i}", value="0.01") for i in range(n)]
    parts += [b.part(f"U{i + 1}", value="amp", Gain="20") for i in range(n)]
    parts += [b.part(f"J{i}", value="conn") for i in range(n)]
    parts += [b.part(f"Q{i}", value="fet") for i in range(n)]
    for p in parts:
        for nt in (sig, sig2):
            b.link(p, nt, ["1"])
    return b.graph(), mcu


def test_a_4003_entity_design_reads_fast() -> None:
    g, mcu = _big(1000)
    start = time.perf_counter()
    d = bd.analyse(g)
    bd.pin_map(mcu, d)
    bd.expected_roles(d, mcu)
    bd.design_limits(d, mcu)
    assert time.perf_counter() - start < 2.0


def test_old_graph_signatures_still_work() -> None:
    g, mcu = _big(10)
    assert bd.pin_map(mcu, g)
    bd.expected_roles(g)
    bd.design_limits(g)


def test_oversized_design_is_refused() -> None:
    b = _B()
    n = b.net("SIG")
    for i in range(bd.MAX_DESIGN_EDGES + 1):
        b.link(b.part(f"R{i}", value="1k"), n, ["1"])
    with pytest.raises(bd.DesignTooLarge) as err:
        bd.analyse(b.graph())
    assert "This schematic is too large to read here." in str(err.value)


def test_parts_per_net_are_capped() -> None:
    g, mcu = _big(100)
    (row, *_) = bd.pin_map(mcu, g)
    assert len(row["goes_to"]) <= bd.MAX_FAR_ENDS
    assert bd.MAX_PARTS_PER_NET == 64


def _two_mcus() -> tuple[GraphContext, EntityRead, EntityRead]:
    g = _graph()
    (u1,) = bd.board_mcus(g)
    b = _B()
    b.ents, b.edges = list(g.entities), list(g.edges)
    u9 = b.part("U9", libsource="MCU_X:Y", value="chip")
    th9 = b.part("TH9", libsource="Device:Thermistor_NTC", value="NTC 10k")
    n = b.net("TEMP9")
    b.link(u9, n, ["PA0"])
    b.link(th9, n, ["1"])
    return b.graph(), u1, u9


def test_expected_roles_are_scoped_to_the_chosen_mcu() -> None:
    g, u1, u9 = _two_mcus()
    first = {r["role"]: r["components"] for r in bd.expected_roles(g, u1)}
    assert first["temperature"] == ["TH1"]
    assert first["motor"] == ["J1", "Q1", "Q2", "Q3", "Q4"]
    assert [(r["role"], r["components"]) for r in bd.expected_roles(g, u9)] == [
        ("temperature", ["TH9"])
    ]
    assert bd.design_limits(g, u9) == []
    assert {x["quantity"] for x in bd.design_limits(g, u1)} == {
        "current_a",
        "current_scale",
        "sense_gain",
    }


def _fw(**kw: Any) -> FirmwareFinding:
    base: dict[str, Any] = {
        "name": "X",
        "kind": "pin_constant",
        "file": "a.ino",
        "line": 1,
        "language": "cpp",
    }
    return FirmwareFinding(**{**base, **kw})


def _with_field(entity: str, field: str, text: str) -> GraphContext:
    g = _graph()
    ents = [
        e.model_copy(update={"attrs": {**e.attrs, field: text}}) if e.name == entity else e
        for e in g.entities
    ]
    return GraphContext(entities=ents, edges=g.edges)


def _bitrate(text: str) -> dict[str, Any]:
    g = _with_field("J3", "Bitrate", text)
    return dict(bd.compare_firmware([], [_fw(name="Can", kind="bus_bitrate", value=1e6)], g))


@pytest.mark.parametrize("text", ["500 kbps", "1Mbps", "1M bit", "fast"])
def test_bitrate_with_a_unit_word_is_unknown(text: str) -> None:
    out = _bitrate(text)
    assert out["mismatches"] == [] and len(out["unknown"]) == 1


@pytest.mark.parametrize(("text", "ok"), [("1M", True), ("1000k", True), ("500k", False)])
def test_bitrate_bare_si_number_compares(text: str, ok: bool) -> None:
    assert [c["ok"] for c in _bitrate(text)["checked"]] == [ok]


def test_a_gain_field_with_a_unit_word_is_unknown() -> None:
    g = _with_field("U2", "Gain", "20 V/V")
    rows = bd.pin_map(bd.board_mcus(g)[0], g)
    out = bd.compare_firmware(rows, [_fw(name="ISENSE_GAIN", kind="gain_constant", value=20.0)], g)
    assert out["mismatches"] == [] and len(out["unknown"]) == 1


def _one_mcu(*nets: tuple[str, str]) -> tuple[GraphContext, EntityRead]:
    b = _B()
    mcu = b.part("U1", libsource="MCU_X:Y")
    for name, pin in nets:
        b.link(mcu, b.net(name), [pin])
    return b.graph(), mcu


def test_net_name_matches_whole_segments_not_substrings() -> None:
    g, mcu = _one_mcu(("CAN_TX", "PA1"), ("ENC_A", "PA2"))
    rows = bd.pin_map(mcu, g)
    out = bd.compare_firmware(rows, [_fw(name="TX_PIN", pin_ref="PA9")], g)
    assert out["mismatches"] == [] and len(out["unknown"]) == 1
    out = bd.compare_firmware(rows, [_fw(name="CAN_TX_PIN", pin_ref="PA9")], g)
    assert [m["net"] for m in out["mismatches"]] == ["CAN_TX"]


def test_ambiguous_segment_is_unknown() -> None:
    g, mcu = _one_mcu(("M1_PWM", "PA0"), ("M2_PWM", "PA1"))
    out = bd.compare_firmware(bd.pin_map(mcu, g), [_fw(name="PWM_PIN", pin_ref="PA9")], g)
    assert out["mismatches"] == [] and len(out["unknown"]) == 1


def test_pins_that_are_not_mcu_pin_names_compare_unknown() -> None:
    g, mcu = _one_mcu(("LED", "7"))
    out = bd.compare_firmware(bd.pin_map(mcu, g), [_fw(name="LED_PIN", pin_ref="PC13")], g)
    assert out["mismatches"] == [] and len(out["unknown"]) == 1


def test_empty_pins_row_does_not_raise() -> None:
    g, _ = _one_mcu(("LED", "PA1"))
    row = bd.PinRow(pins=[], net="LED", goes_to=[])
    out = bd.compare_firmware([row], [_fw(name="LED_PIN", pin_ref="PC13")], g)
    assert out["mismatches"] == []


def _can_roles(text: str) -> list[str]:
    return [r["role"] for r in bd.expected_roles(_graph(text)) if r["role"] == "can_bus"]


def test_can_transceiver_by_library_or_by_can_pins_not_by_value_prefix() -> None:
    text = NETLIST_PATH.read_text()
    assert _can_roles(text) == ["can_bus"]
    no_lib = text.replace('(lib "Interface_CAN_LIN")', '(lib "Device")')
    assert _can_roles(no_lib) == ["can_bus"]  # CANH/CANL pins still say so
    no_pins = no_lib.replace('(pinfunction "CANH")', "").replace('(pinfunction "CANL")', "")
    assert _can_roles(no_pins) == []


def test_a_net_with_more_chips_than_the_cap_stays_capped() -> None:
    """Commit security check: with more chips than MAX_PARTS_PER_NET on one net, the rest's room
    went negative and a negative slice kept every other part."""
    b = _B()
    sig = b.net("SIG")
    chips = [b.part(f"U{i}", libsource="MCU_X:Y", value="chip") for i in range(70)]
    others = [b.part(f"R{i}", value="0.01") for i in range(300)]
    for p in [*chips, *others]:
        b.link(p, sig, ["1"])
    design = bd.analyse(b.graph())
    assert all(len(parts) <= bd.MAX_PARTS_PER_NET for parts in design.on.values())
    assert design.on[sig.id] and all(p in {c.id for c in chips} for p in design.on[sig.id])


# ------------------------------------------------------------------ round 2: cost at the caps


def _sense_shape(k: int, a: int, y: int) -> tuple[GraphContext, EntityRead]:
    """The worst case for the sense-chain search: k shunt nets of 64 parts, a amplifiers on
    every one of them and on y more nets of 64 parts, one chip on its own net."""
    b = _B()
    mcu = b.part("U0", libsource="MCU_X:Y", value="chip")
    amps = [b.part(f"U{i + 1}", value="amp", Gain="20") for i in range(a)]
    fill = [b.part(f"C{i}", value="1u") for i in range(64 - a)]
    for j in range(y):
        net = b.net(f"Y{j}")
        for p in (*amps, *fill):
            b.link(p, net, ["1"])
    for n in range(k):
        net = b.net(f"X{n}")
        for p in amps:
            b.link(p, net, ["1"])
        for i in range(64 - a):
            b.link(b.part(f"R{n}_{i}", value="0.01"), net, ["1"])
    b.link(mcu, b.net("M"), ["1"])
    return b.graph(), mcu


def test_the_sense_chain_search_is_fast_at_the_caps() -> None:
    g, mcu = _sense_shape(140, 32, 64)
    start = time.perf_counter()

    d = bd.analyse(g)
    bd.pin_map(mcu, d)
    bd.expected_roles(d, mcu)
    bd.design_limits(d, mcu)

    assert time.perf_counter() - start < 1.0


def test_the_fixture_still_reads_one_sense_chain_for_the_chip_and_the_design() -> None:
    g = _graph()
    mcu = bd.board_mcus(g)[0]

    whole = [r for r in bd.expected_roles(g) if r["role"] == "current_sense"]
    scoped = [r for r in bd.expected_roles(g, mcu) if r["role"] == "current_sense"]
    shown = [f["detail"] for row in bd.pin_map(mcu, g) for f in row["goes_to"]]

    assert whole == scoped and len(whole) == 1
    assert any(d.startswith("shunt ") for d in shown)


def test_firmware_compare_is_fast_with_many_facts() -> None:
    b = _B()
    mcu = b.part("U0", libsource="MCU_X:Y", value="chip")
    nets = [b.net(f"SIG_{j}_A_B_C_D") for j in range(2000)]
    for i in range(300):
        part = b.part(f"U{i + 1}", value="x")
        for k in range(8):
            b.link(part, nets[(i * 8 + k) % 2000], [str(k)])
    for n in nets[:20]:
        b.link(mcu, n, ["PA1"])
    d = bd.analyse(b.graph())
    facts = [_fw(name="Can", kind="bus_bitrate", value=5e5)] * 256 + [
        _fw(name="SIG_5_A_B_C_D_PIN", kind="pin_constant", pin_ref="PA1")
    ] * 256
    start = time.perf_counter()

    bd.compare_firmware(bd.pin_map(mcu, d), facts, d)

    assert time.perf_counter() - start < 1.0


def test_an_expired_deadline_stops_the_analysis() -> None:
    g, mcu = _sense_shape(20, 32, 20)
    d = bd.analyse(g, deadline=time.monotonic() - 1)

    with pytest.raises(bd.AnalysisTimeout):
        bd.expected_roles(d, mcu)
    with pytest.raises(bd.AnalysisTimeout):
        bd.compare_firmware([], [_fw(name="Can", kind="bus_bitrate", value=1.0)], d)
