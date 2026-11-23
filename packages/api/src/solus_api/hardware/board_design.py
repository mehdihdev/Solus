"""A board the user designed, read from the schematic graph (SOLUSDEV-326 P9).

Pure (ADR-003): `GraphContext` rows in, plain dicts out. No session, no I/O, no model. Every
statement is the schematic's own: pins and nets from the netlist, limits from its fields, and
expected parts from fixed rules over its shape. Nothing here knows a vendor or a product.

Schematic strings are untrusted: each one leaves this module as one printable line of at most
`MAX_TEXT` characters, to be rendered as text.

Public: `analyse`, `board_mcus`, `design_counts`, `pin_map`, `why`, `expected_roles`,
`design_limits`, `compare_firmware`, `schematic_line`, `DesignTooLarge`. `pin_map`,
`expected_roles`, `design_limits` and `compare_firmware` take a `GraphContext` or the `Design`
that `analyse` builds once; pass the `Design` when calling more than one of them.
"""

from __future__ import annotations

import re
import time
from collections import defaultdict
from collections.abc import Iterable, Sequence
from typing import Final, Protocol, TypedDict
from uuid import UUID

from solus_api.agent.interfaces import EntityRead, GraphContext
from solus_api.checkers.attributes import CONNECTED_TO
from solus_api.checkers.netlist_motifs import designator_letter, detect_motifs, si_value
from solus_api.graph import kinds
from solus_api.graph.inference.power_nets import GROUND_NET, is_power_rail_name
from solus_api.hardware.library import is_programmable_chip

MAX_TEXT: Final = 128
MAX_MCUS: Final = 8
MAX_ROWS: Final = 64
MAX_FAR_ENDS: Final = 6
MAX_EXPECTED: Final = 16
MAX_LIMITS: Final = 32
MAX_CHECKED: Final = 64
#: Parts considered on one net, and links in a whole design; past the second it is refused.
MAX_PARTS_PER_NET: Final = 64
MAX_DESIGN_EDGES: Final = 20_000
#: Part-to-part hops from a chip that its own board reaches.
BOARD_REACH: Final = 2
TOO_LARGE: Final = "This schematic is too large to read here."
#: A shunt is a resistor of at most this many ohms.
SHUNT_MAX_OHMS: Final = 0.1

_MCU_PIN: Final = re.compile(r"P[A-K](?:1[0-5]|[0-9])")
_GAIN_TOKEN: Final = re.compile(r"(?:^|_)gain(?:_|$)", re.IGNORECASE)
_PIN_SUFFIX: Final = re.compile(r"_?pin$", re.IGNORECASE)
_AMP_PINS: Final = frozenset({"SP", "SN"})
_CAN_PINS: Final = frozenset({"CANH", "CANL"})
#: A bare number with an optional SI suffix: `20`, `500k`, `1M`. Nothing else is a field value.
_BARE_NUMBER: Final = re.compile(r"\d+(?:\.\d+)?[pnuµμmkKMG]?")
#: An amplifier's output pin function starts with one of these.
_OUT_PINS: Final = ("SO", "OUT", "VO", "AO")
_SOURCE: Final = "kicad:{}"
_ROLE_ORDER: Final = ("motor", "encoder", "current_sense", "temperature", "can_bus")


class DesignTooLarge(ValueError):  # noqa: N818 - the name callers and tests use
    """The schematic has more links than this module reads."""

    def __init__(self) -> None:
        super().__init__(TOO_LARGE)


class AnalysisTimeout(Exception):  # noqa: N818 - the name callers and tests use
    """The reading ran past the deadline `analyse` was given; the hot loops raise it."""


class FarEnd(TypedDict):
    refdes: str
    value: str
    detail: str


class PinRow(TypedDict):
    pins: list[str]
    net: str
    goes_to: list[FarEnd]


class ExpectedRole(TypedDict):
    role: str
    components: list[str]
    expected_from: str


class DesignLimit(TypedDict):
    quantity: str
    value: float
    unit: str
    source: str


class FirmwareFact(Protocol):
    """What the firmware extractor states (`livebench` `FirmwareFinding`); duck-typed so this
    module never imports the optional livebench package."""

    @property
    def name(self) -> str: ...
    @property
    def kind(self) -> str: ...
    @property
    def file(self) -> str: ...
    @property
    def line(self) -> int: ...
    @property
    def pin_ref(self) -> str | None: ...
    @property
    def value(self) -> float | None: ...


class Compared(TypedDict):
    kind: str
    code: str | float
    schematic: str | float
    ok: bool
    net: str | None
    file: str


class Mismatch(TypedDict):
    kind: str
    code: str | float
    schematic: str | float
    net: str | None
    file: str
    line: int


class UnknownRow(TypedDict):
    kind: str
    code: str | float
    reason: str


class FirmwareCheck(TypedDict):
    checked: list[Compared]
    mismatches: list[Mismatch]
    unknown: list[UnknownRow]


def schematic_line(text: object) -> str:
    """One printable line of at most `MAX_TEXT` characters; control characters are removed."""
    flat = re.sub(r"\s+", " ", str(text))
    return "".join(c for c in flat if c.isprintable())[:MAX_TEXT]


def _field_number(text: object) -> float | None:
    """A bare number or one with an SI suffix; a unit word after it makes it unknown."""
    bare = str(text).strip() if text is not None else ""
    return si_value(bare) if _BARE_NUMBER.fullmatch(bare) else None


def _amps_number(text: object) -> float | None:
    return si_value(str(text).strip().rstrip("Aa")) if text is not None else None


def _whole_if_integral(value: float) -> float:
    return int(value) if value == int(value) else value


class _SenseChain:
    """A shunt, the amplifier across it, and the amplifier nets that reach an MCU pin."""

    def __init__(self, shunt: UUID, amp: UUID, out_nets: frozenset[UUID], ohms: float | None):
        self.shunt, self.amp, self.out_nets, self.ohms = shunt, amp, out_nets, ohms


class _Design:
    """The netlist a graph states, read once. Indexed: part to pins and functions, net to
    parts (at most `MAX_PARTS_PER_NET`, chips first)."""

    def __init__(self, graph: GraphContext, deadline: float | None = None) -> None:
        self.graph = graph
        self.deadline = deadline
        self.parts = {e.id: e for e in graph.entities if e.kind == kinds.COMPONENT}
        self.nets = {e.id: e for e in graph.entities if e.kind == kinds.NET}
        self.mcus = frozenset(p for p, e in self.parts.items() if is_programmable_chip(e.attrs))
        self.link: dict[tuple[UUID, UUID], tuple[list[str], dict[str, str]]] = {}
        self.functions: dict[UUID, set[str]] = defaultdict(set)
        wired: dict[UUID, list[UUID]] = defaultdict(list)
        total = 0
        for edge in graph.edges:
            if edge.relation_type != CONNECTED_TO or edge.dst_id not in self.nets:
                continue
            if edge.src_id not in self.parts:
                continue
            total += 1
            if total > MAX_DESIGN_EDGES:
                raise DesignTooLarge
            pins = [str(p) for p in edge.attrs.get("pins") or []]
            funcs = edge.attrs.get("pin_functions")
            named = {str(k): str(v) for k, v in funcs.items()} if isinstance(funcs, dict) else {}
            self.link[(edge.src_id, edge.dst_id)] = (pins, named)
            self.functions[edge.src_id].update(named.values())
            wired[edge.dst_id].append(edge.src_id)
        self.power = {n for n, e in self.nets.items() if self._net_is_power(e)}
        self.on = {n: self._capped(ps) for n, ps in wired.items()}
        nets_of: dict[UUID, list[UUID]] = defaultdict(list)
        for net, parts in self.on.items():
            for part in parts:
                nets_of[part].append(net)
        self.nets_of = {p: self._non_power_nets(ns) for p, ns in nets_of.items()}
        self._chains: dict[frozenset[UUID], list[_SenseChain]] = {}
        self._amplifiers: dict[UUID, bool] = {}

    def check(self) -> None:
        """Raise `AnalysisTimeout` once past the deadline; cheap enough for a hot loop."""
        if self.deadline is not None and time.monotonic() > self.deadline:
            raise AnalysisTimeout

    def _has_mcu(self, parts: Iterable[UUID]) -> bool:
        return any(q in self.mcus for q in parts)

    def _capped(self, parts: list[UUID]) -> list[UUID]:
        ordered = sorted(parts, key=self.ref)
        if len(ordered) <= MAX_PARTS_PER_NET:
            return ordered
        chips = [p for p in ordered if p in self.mcus][:MAX_PARTS_PER_NET]
        rest = [p for p in ordered if p not in self.mcus]
        room = max(0, MAX_PARTS_PER_NET - len(chips))  # never negative: a negative slice keeps all
        return sorted(chips + rest[:room], key=self.ref)

    @staticmethod
    def _net_is_power(net: EntityRead) -> bool:
        bare = net.name.removeprefix("/")
        return (
            net.attrs.get("net_class") == "Power"
            or bool(GROUND_NET.search(bare))
            or is_power_rail_name(bare)
            or bare.upper() == "VM"
        )

    def _non_power_nets(self, ids: Iterable[UUID]) -> list[UUID]:
        return sorted((n for n in ids if n not in self.power), key=lambda n: self.nets[n].name)

    def ref(self, part: UUID) -> str:
        return self.parts[part].name

    def letter(self, part: UUID) -> str | None:
        return designator_letter(self.parts[part].name)

    def field(self, part: UUID, name: str) -> str | None:
        for key, value in self.parts[part].attrs.items():
            if key.casefold() == name.casefold() and value is not None:
                return str(value)
        return None

    def value(self, part: UUID) -> str:
        return str(self.parts[part].attrs.get("value") or "")

    def library(self, part: UUID) -> str:
        return str(self.parts[part].attrs.get("libsource") or "")

    def is_mcu(self, part: UUID) -> bool:
        return part in self.mcus

    def is_can_transceiver(self, part: UUID) -> bool:
        """By its library category, or by pins named CANH and CANL."""
        return "INTERFACE_CAN" in self.library(part).upper() or bool(
            _CAN_PINS & {f.upper() for f in self.functions.get(part, ())}
        )

    def pin_label(self, part: UUID, net: UUID) -> list[str]:
        pins, funcs = self.link[(part, net)]
        return [(funcs.get(p) or p).split("/", 1)[0].strip() for p in pins]

    def scope(self, mcu: UUID | None) -> frozenset[UUID]:
        """The parts within `BOARD_REACH` part-hops of the chip over signal nets; all parts
        for None."""
        if mcu is None:
            return frozenset(self.parts)
        seen, edge = {mcu}, {mcu}
        for _ in range(BOARD_REACH):
            self.check()
            edge = self.neighbours_of(edge) - seen
            seen |= edge
        return frozenset(seen)

    def neighbours_of(self, parts: Iterable[UUID]) -> set[UUID]:
        return {q for p in parts for n in self.nets_of.get(p, ()) for q in self.on[n]}

    def neighbours(self, part: UUID) -> set[UUID]:
        """Parts sharing a non-power net with `part`."""
        return {q for n in self.nets_of.get(part, ()) for q in self.on[n]} - {part}

    def connectors_near(self, part: UUID) -> list[UUID]:
        return sorted((q for q in self.neighbours(part) if self.letter(q) == "J"), key=self.ref)

    def reaches_mcu(self, part: UUID) -> bool:
        return any(self.is_mcu(q) for q in self.neighbours(part))

    def has_pin_function(self, part: UUID, names: frozenset[str]) -> bool:
        return not names.isdisjoint(self.functions.get(part, ()))

    def shunts(self, scope: frozenset[UUID]) -> list[UUID]:
        found = []
        for part in scope:
            ohms = si_value(self.value(part)) if self.letter(part) == "R" else None
            if ohms is not None and 0 < ohms <= SHUNT_MAX_OHMS:
                found.append(part)
        return sorted(found, key=self.ref)

    def is_amplifier(self, part: UUID) -> bool:
        if part not in self._amplifiers:
            self._amplifiers[part] = (
                self.letter(part) == "U"
                and not self.is_mcu(part)
                and (self.field(part, "Gain") is not None or self.has_pin_function(part, _AMP_PINS))
            )
        return self._amplifiers[part]

    def chains(self, scope: frozenset[UUID] | None = None) -> list[_SenseChain]:
        """The sense chains whose shunt is in `scope` (the whole design for None); each scope
        is searched once."""
        key = frozenset(self.parts) if scope is None else scope
        if key not in self._chains:
            self._chains[key] = self._find_chains(key)
        return self._chains[key]

    def _find_chains(self, scope: frozenset[UUID]) -> list[_SenseChain]:
        # The signal nets holding a chip, and per amplifier the ones it reaches: both once.
        mcu_nets = {n for n, ps in self.on.items() if n not in self.power and self._has_mcu(ps)}
        amps = [p for p in self.parts if self.is_amplifier(p)]
        reach = {a: [n for n in self.nets_of.get(a, ()) if n in mcu_nets] for a in amps}
        found = []
        for shunt in self.shunts(scope):
            self.check()
            shunt_nets = set(self.nets_of.get(shunt, ()))
            for amp in sorted({q for n in shunt_nets for q in self.on[n]}, key=self.ref):
                if amp not in reach:
                    continue
                reaching = [n for n in reach[amp] if n not in shunt_nets]
                named = [
                    n
                    for n in reaching
                    if (self.pin_label(amp, n) or [""])[0].upper().startswith(_OUT_PINS)
                ]
                outs = named or reaching
                if outs:
                    ohms = si_value(self.value(shunt))
                    found.append(_SenseChain(shunt, amp, frozenset(outs), ohms))
                    break
        return found


Source = GraphContext | _Design


def analyse(graph: GraphContext, deadline: float | None = None) -> _Design:
    """Read the netlist once; raises `DesignTooLarge` past `MAX_DESIGN_EDGES` links. Every later
    reading of the returned design raises `AnalysisTimeout` once `time.monotonic()` passes
    `deadline`."""
    return _Design(graph, deadline)


def _design(source: Source) -> _Design:
    return source if isinstance(source, _Design) else _Design(source)


def board_mcus(graph: GraphContext) -> list[EntityRead]:
    """The programmable chips of the schematic, by refdes, at most `MAX_MCUS`."""
    chips = [
        e for e in graph.entities if e.kind == kinds.COMPONENT and is_programmable_chip(e.attrs)
    ]
    return sorted(chips, key=lambda e: e.name)[:MAX_MCUS]


def design_counts(graph: GraphContext) -> dict[str, int]:
    return {
        "components": sum(e.kind == kinds.COMPONENT for e in graph.entities),
        "nets": sum(e.kind == kinds.NET for e in graph.entities),
    }


def why(mcu: EntityRead) -> str:
    """Why the part is a brain: its symbol comes from an MCU library."""
    chip = schematic_line(mcu.attrs.get("value") or "chip")
    return f"{schematic_line(mcu.name)} is a {chip}, a programmable chip."


def _ohm_text(ohms: float | None) -> str:
    if ohms is None:
        return "? Ohm"
    return f"{round(ohms * 1000, 6):g} mOhm" if ohms < 1 else f"{ohms:g} Ohm"


def _sense_detail(d: _Design, chain: _SenseChain) -> str:
    gain = _field_number(d.field(chain.amp, "Gain"))
    text = f"shunt {d.ref(chain.shunt)}, {_ohm_text(chain.ohms)}"
    return text if gain is None else f"{text}, gain {gain:g}"


def _far_detail(d: _Design, part: UUID, net: UUID) -> str:
    pins, _ = d.link[(part, net)]
    labels = d.pin_label(part, net)
    return ", ".join(f"pin {p}" if p == lab else lab for p, lab in zip(pins, labels, strict=True))


def pin_map(mcu: EntityRead, source: Source) -> list[PinRow]:
    """One row per non-power net on the chip: its pins, the net and the parts on its far ends."""
    d = _design(source)
    chains = {(c.amp, n): c for c in d.chains(d.scope(mcu.id)) for n in c.out_nets}
    rows: list[PinRow] = []
    for net in d.nets_of.get(mcu.id, ()):
        far = []
        for part in d.on[net]:
            if part == mcu.id:
                continue
            chain = chains.get((part, net))
            detail = _sense_detail(d, chain) if chain else _far_detail(d, part, net)
            far.append(
                FarEnd(
                    refdes=schematic_line(d.ref(part)),
                    value=schematic_line(d.value(part)),
                    detail=schematic_line(detail),
                )
            )
        pins = dict.fromkeys(schematic_line(p) for p in d.pin_label(mcu.id, net))
        rows.append(
            PinRow(
                pins=list(pins),
                net=schematic_line(d.nets[net].name),
                goes_to=far[:MAX_FAR_ENDS],
            )
        )
    return rows[:MAX_ROWS]


# ------------------------------------------------------------------ expected parts


def _planned_row(role: str, d: _Design, anchor: UUID, *others: UUID) -> ExpectedRole:
    rest = sorted(set(others) - {anchor}, key=d.ref)
    return ExpectedRole(
        role=role,
        components=[schematic_line(d.ref(p)) for p in (anchor, *rest)],
        expected_from=_SOURCE.format(schematic_line(d.ref(anchor))),
    )


def _driven_connectors(d: _Design, scope: frozenset[UUID]) -> list[tuple[UUID, set[UUID]]]:
    """A connector on two or more nets that each hold a pair of transistors: a bridge's outputs,
    also when its low side runs through a sense resistor (the motif needs that to be ground)."""
    found = []
    for part in sorted(scope, key=d.ref):
        d.check()
        if d.letter(part) != "J":
            continue
        pairs = [[q for q in d.on[n] if d.letter(q) == "Q"] for n in d.nets_of.get(part, ())]
        legs = [fets for fets in pairs if len(fets) >= 2]
        if len(legs) >= 2:
            found.append((part, {q for fets in legs for q in fets}))
    return found


def _bridge_roles(d: _Design, scope: frozenset[UUID]) -> list[ExpectedRole]:
    found: dict[UUID, ExpectedRole] = {}
    d.check()
    for motif in detect_motifs(_motif_graph(d, scope)):
        fets = {m for m in motif.members if m in scope and d.letter(m) == "Q"}
        if motif.kind == "h_bridge" and fets:
            near = sorted({c for q in fets for c in d.connectors_near(q)}, key=d.ref)
            anchor = (near or sorted(fets, key=d.ref))[0]
            found[anchor] = _planned_row("motor", d, anchor, *fets)
    for connector, fets in _driven_connectors(d, scope):
        found.setdefault(connector, _planned_row("motor", d, connector, *fets))
    return list(found.values())


def _is_encoder(d: _Design, part: UUID) -> bool:
    named = [n for n in d.nets_of.get(part, ()) if d.nets[n].name.casefold().startswith("enc_")]
    return d.letter(part) == "J" and len(named) >= 2


def _motif_graph(d: _Design, scope: frozenset[UUID]) -> GraphContext:
    """The scoped, capped netlist: what the motif finder reads, so its cost is bounded too."""
    keep = scope | set(d.nets)
    return GraphContext(
        entities=[e for e in d.graph.entities if e.id in keep],
        edges=[
            e
            for e in d.graph.edges
            if e.relation_type == CONNECTED_TO
            and e.src_id in scope
            and e.src_id in d.on.get(e.dst_id, ())  # only links the per-net cap kept
        ],
    )


def _by_rule(d: _Design, scope: frozenset[UUID]) -> dict[str, list[ExpectedRole]]:
    found: dict[str, list[ExpectedRole]] = defaultdict(list)
    for part in sorted(scope, key=d.ref):
        d.check()
        text = f"{d.library(part)} {d.value(part)}".upper()
        if _is_encoder(d, part):
            found["encoder"].append(_planned_row("encoder", d, part))
        if ("THERMISTOR" in text or "NTC" in text) and d.reaches_mcu(part):
            found["temperature"].append(_planned_row("temperature", d, part))
        conns = d.connectors_near(part) if d.is_can_transceiver(part) else []
        if conns and d.reaches_mcu(part):
            found["can_bus"].append(_planned_row("can_bus", d, conns[0], part, *conns))
    for chain in d.chains(scope):
        found["current_sense"].append(_planned_row("current_sense", d, chain.shunt, chain.amp))
    return found


def expected_roles(source: Source, mcu: EntityRead | None = None) -> list[ExpectedRole]:
    """The parts the schematic implies, by fixed rules, at most `MAX_EXPECTED`: an H-bridge is a
    motor, `ENC_*` nets an encoder, a shunt into an amplifier into an MCU pin a current sense, a
    thermistor on an MCU net a temperature sensor, a CAN transceiver to a connector a bus. With
    `mcu`, only the parts its own board reaches; without, the whole design."""
    d = _design(source)
    scope = d.scope(mcu.id if mcu else None)
    found = _by_rule(d, scope)
    found["motor"] = _bridge_roles(d, scope)
    return [row for role in _ROLE_ORDER for row in found[role]][:MAX_EXPECTED]


# ------------------------------------------------------------------ limits


def _design_limit(quantity: str, value: float, unit: str, refdes: str) -> DesignLimit:
    return DesignLimit(
        quantity=quantity,
        value=float(value),
        unit=unit,
        source=_SOURCE.format(schematic_line(refdes)),
    )


def _rated_current(d: _Design, part: UUID) -> float | None:
    if d.letter(part) == "Q" and (amps := _amps_number(d.field(part, "Id"))) is not None:
        return amps
    return _amps_number(d.field(part, "I_max"))


def design_limits(source: Source, mcu: EntityRead | None = None) -> list[DesignLimit]:
    """Limits the schematic's own fields state; an absent field is an absent limit. With `mcu`,
    only from the parts its own board reaches."""
    d = _design(source)
    scope = d.scope(mcu.id if mcu else None)
    found: list[DesignLimit] = []
    d.check()
    rated = [(v, d.ref(p)) for p in scope if (v := _rated_current(d, p)) is not None]
    if rated:
        low = min(v for v, _ in rated)
        found.append(_design_limit("current_a", low, "A", min(r for v, r in rated if v == low)))
    for chain in d.chains(scope):
        gain = _field_number(d.field(chain.amp, "Gain"))
        if gain is None or chain.ohms is None:
            continue
        scale = round(chain.ohms * gain, 9)
        found.append(_design_limit("current_scale", scale, "V/A", d.ref(chain.shunt)))
        found.append(_design_limit("sense_gain", gain, "V/V", d.ref(chain.amp)))
    return found[:MAX_LIMITS]


# ------------------------------------------------------------------ firmware compare


def _segments(name: str) -> list[str]:
    return [seg for seg in re.split(r"[_/]", name.casefold()) if seg]


def _net_named(d: _Design, token: str, segs: dict[UUID, list[str]] | None = None) -> UUID | None:
    """The one net named `token` (casefolded), else the one whose name holds a multi-word token
    as whole `_`/`/` segments. A single word never matches inside another name (`TX` is not
    `CAN_TX`); more than one candidate is no match."""
    want = _segments(token)
    if not want:
        return None
    segs = _net_segments(d) if segs is None else segs
    pick = [n for n, s in segs.items() if s == want]
    if not pick and len(want) > 1:
        run = len(want)
        pick = [n for n, s in segs.items() if any(s[i : i + run] == want for i in range(len(s)))]
    return pick[0] if len(pick) == 1 else None


def _net_segments(d: _Design) -> dict[UUID, list[str]]:
    return {n: _segments(d.nets[n].name) for n in d.nets if n not in d.power}


def _can_bitrates(d: _Design) -> set[float]:
    rates = {
        _field_number(d.field(conn, "Bitrate"))
        for part in d.parts
        if d.is_can_transceiver(part)
        for conn in d.connectors_near(part)
    }
    return {r for r in rates if r is not None}


class _Compare:
    def __init__(self, rows: Sequence[PinRow], source: Source) -> None:
        self.rows = {r["net"]: r for r in rows}
        self.d = _design(source)
        self.out = FirmwareCheck(checked=[], mismatches=[], unknown=[])
        self.segments = _net_segments(self.d)  # once per design, not once per fact
        self.rates = _can_bitrates(self.d)

    def run(self, findings: Iterable[FirmwareFact]) -> FirmwareCheck:
        handlers = {
            "pin_constant": self._pin_constant,
            "analog_read": self._analog_read,
            "bus_bitrate": self._bitrate,
            "gain_constant": self._gain,
        }
        for f in findings:
            handler = handlers.get(f.kind)
            if handler is not None:
                self.d.check()
                handler(f)
        return FirmwareCheck(
            checked=self.out["checked"][:MAX_CHECKED],
            mismatches=self.out["mismatches"][:MAX_CHECKED],
            unknown=self.out["unknown"][:MAX_CHECKED],
        )

    def _compared(
        self,
        f: FirmwareFact,
        kind: str,
        code: str | float,
        schematic: str | float,
        net: str | None,
    ) -> None:
        ok = code == schematic
        file = schematic_line(f.file)
        self.out["checked"].append(
            Compared(kind=kind, code=code, schematic=schematic, ok=ok, net=net, file=file)
        )
        if not ok:
            self.out["mismatches"].append(
                Mismatch(kind=kind, code=code, schematic=schematic, net=net, file=file, line=f.line)
            )

    def _unknown(self, kind: str, code: str | float, reason: str) -> None:
        self.out["unknown"].append(UnknownRow(kind=kind, code=code, reason=reason))

    def _pin_constant(self, f: FirmwareFact) -> None:
        code = schematic_line(f.pin_ref or "")
        net = _net_named(self.d, _PIN_SUFFIX.sub("", f.name), self.segments)
        row = self.rows.get(schematic_line(self.d.nets[net].name)) if net else None
        if row is None:
            self._unknown("pin", code, "No net in the schematic is named like this constant.")
        elif not row["pins"] or not all(_MCU_PIN.fullmatch(p) for p in row["pins"]):
            self._unknown("pin", code, "The schematic names no chip pin on that net.")
        else:
            seen = code if code in row["pins"] else row["pins"][0]
            self._compared(f, "pin", code, seen, row["net"])

    def _analog_read(self, f: FirmwareFact) -> None:
        code = schematic_line(f.pin_ref or "")
        if _MCU_PIN.fullmatch(code) and all(code not in r["pins"] for r in self.rows.values()):
            self._compared(f, "pin", code, "unconnected", None)

    def _bitrate(self, f: FirmwareFact) -> None:
        rates, code = self.rates, _whole_if_integral(f.value or 0)
        if len(rates) == 1:
            self._compared(f, "bitrate", code, _whole_if_integral(next(iter(rates))), None)
        else:
            self._unknown("bitrate", code, "The schematic states no single CAN bitrate.")

    def _gain(self, f: FirmwareFact) -> None:
        code = _whole_if_integral(f.value or 0)
        net = _net_named(self.d, _GAIN_TOKEN.sub("_", f.name), self.segments)
        gains = {
            g
            for p in (self.d.on.get(net, ()) if net else ())
            if (g := _field_number(self.d.field(p, "Gain"))) is not None
        }
        if net is not None and len(gains) == 1:
            name = schematic_line(self.d.nets[net].name)
            self._compared(f, "gain", code, _whole_if_integral(next(iter(gains))), name)
        else:
            self._unknown("gain", code, "The schematic states no single gain on that net.")


def compare_firmware(
    pin_rows: Sequence[PinRow], findings: Iterable[FirmwareFact], design: Source
) -> FirmwareCheck:
    """Firmware against schematic, only where both state a value. Everything else is unknown,
    never a mismatch. `pin_rows` is `pin_map` of the chip the firmware runs on."""
    return _Compare(pin_rows, design).run(findings)
