"""The circuit a bench describes, built from a schematic's own parts and wiring (ADR-048).

Every name in the deck is generated here (`n1`, `R2`) and every number is formatted here. Nothing
the schematic or the model wrote reaches the simulator.
"""

import re
from collections.abc import Collection
from dataclasses import dataclass, field

from solus.development.models import DevelopmentError
from solus.simulation.bench import Bench, Check, Load, PartModel, Place, Signal
from solus.simulation.copper import Copper
from solus.simulation.models import DEVICES, REGULATOR, RESISTANCE, Device
from solus.simulation.netlist import Netlist, Pin
from solus.simulation.values import parse_value

#: References of parts that carry no current by themselves: connectors, test points, holes.
OPEN_PARTS = frozenset({"J", "P", "TP", "H", "MH", "FID", "MK"})
PASSIVES = frozenset({"R", "C", "L"})
GROUND = "0"
#: Holds a node no conducting part reaches, without loading any real one.
LEAK_OHM = 1e9
#: Below this voltage a load fades to nothing, so an unpowered rail is never pulled negative.
FADE_V = 0.5

#: What the simulator records: ("v", node) or ("i", voltage source).
type Vector = tuple[str, str]


def number(value: float) -> str:
    return f"{value:.9g}"


def _prefix(reference: str) -> str:
    found = re.match(r"[A-Za-z]+", reference)
    return found[0].upper() if found else ""


def _pin_name(pin: Pin) -> str:
    """The symbol's name for a pin; KiCad appends `_1` to a name the symbol repeats."""
    return re.sub(r"_\d+$", "", pin.name).upper()


@dataclass
class Circuit:
    bench: Bench
    netlist: Netlist
    copper: dict[str, Copper] | None
    elements: list[str] = field(default_factory=list)
    device_models: dict[str, str] = field(default_factory=dict)
    not_simulated: list[dict[str, str]] = field(default_factory=list)
    waiting_for: list[str] = field(default_factory=list)
    unrouted_nets: list[str] = field(default_factory=list)
    vectors: dict[str, Vector] = field(default_factory=dict)
    signals: dict[str, Vector] = field(default_factory=dict)
    _signal_nets: list[tuple[Signal, str]] = field(default_factory=list)
    _supply_nets: set[str] = field(default_factory=set)
    _nodes: dict[tuple[str, int | None], str] = field(default_factory=dict)
    _joined: dict[str, set[str]] = field(default_factory=dict)
    #: Nets a part can carry a steady current between: a capacitor joins nets but never feeds one.
    _conducts: dict[str, set[str]] = field(default_factory=dict)
    _blockers: dict[str, set[str]] = field(default_factory=dict)
    _check_nets: dict[str, set[str]] = field(default_factory=dict)
    _unprobed: set[str] = field(default_factory=set)
    _count: int = 0

    # ── names ───────────────────────────────────────────────────────────────────────────────

    def _next(self) -> int:
        self._count += 1
        return self._count

    def net_named(self, name: str) -> str | None:
        """The net a bench means: its exact name, or a sheet-local label without its `/` path."""
        nets = self.netlist.nets
        if name in nets:
            return name
        found = [net for net in nets if net.rsplit("/", 1)[-1] == name]
        return found[0] if len(found) == 1 else None

    @property
    def ground(self) -> str:
        return self.net_named(self.bench.ground_net) or self.bench.ground_net

    def _net_at(self, place: Place) -> str | None:
        if place.net is not None:
            return self.net_named(place.net)
        for pin, net in self.netlist.pins_of(place.reference or ""):
            if pin.number == place.pin:
                return net
        return None

    def _node(self, net: str, pin: tuple[str, str] | None) -> str:
        """The simulated node of a pin: its own pad once the net is routed, else the whole net."""
        if net == self.ground:
            return GROUND
        copper = self.copper.get(net) if self.copper is not None else None
        spot = None
        if copper is not None and copper.routed and pin is not None:
            spot = copper.pads.get(pin)
        key = (net, spot)
        if key not in self._nodes:
            self._nodes[key] = f"n{len(self._nodes) + 1}"
        return self._nodes[key]

    def _pin_for(self, net: str, prefer: str) -> tuple[str, str] | None:
        """On a board a net is many places. A bare net name means a connector pin for a supply and
        an IC pin for anything else, or the net's first pin."""
        pins = self.netlist.nets[net]
        ranked = sorted(pins, key=lambda pin: _prefix(pin.reference) != prefer)
        return (ranked[0].reference, ranked[0].number) if ranked else None

    def _place(self, place: Place, prefer: str = "U") -> str:
        net = self._net_at(place)
        assert net is not None  # noqa: S101 - `waiting_for` is empty before any place is used
        if place.reference is not None:
            return self._node(net, (place.reference, place.pin or ""))
        return self._node(net, self._pin_for(net, prefer))

    def _stated_places(self) -> list[Place]:
        bench = self.bench
        return [
            *(supply.at for supply in bench.supplies),
            *(load.at for load in bench.loads),
            *(signal.at for signal in bench.signals),
            *(place for place, _ in bench.capacitance),
        ]

    # ── what is missing ─────────────────────────────────────────────────────────────────────

    def find_missing(self) -> None:
        bench, known = self.bench, self.netlist.values
        places = [
            *self._stated_places(),
            *(check.at for check in bench.checks if check.at is not None),
            Place(net=bench.ground_net),
        ]
        missing: list[str] = []
        for place in places:
            if place.reference is not None and place.reference not in known:
                missing.append(place.reference)
            elif self._net_at(place) is None:
                missing.append(str(place))
        for part in bench.parts:
            pins = {pin.number for pin, _ in self.netlist.pins_of(part.reference)}
            missing += [f"{part.reference}.{p}" for p in part.pins.values() if p not in pins]
        named = [part.reference for part in bench.parts]
        missing += [r for r in (*named, *bench.high_impedance, *bench.values) if r not in known]
        for check in bench.checks:
            if check.through and check.through not in known and not self.net_named(check.through):
                missing.append(check.through)
        self.waiting_for = list(dict.fromkeys(missing))

    # ── parts ───────────────────────────────────────────────────────────────────────────────

    def _join(self, nets: set[str], conducting: set[str]) -> None:
        for links, joined in ((self._joined, nets), (self._conducts, conducting)):
            for net in joined - {self.ground}:
                links.setdefault(net, set()).update(joined - {self.ground})

    def _block(self, nets: set[str], reason: str) -> None:
        for net in nets - {self.ground}:
            self._blockers.setdefault(net, set()).add(reason)

    def _leave_out(self, reference: str, why: str) -> None:
        self.not_simulated.append({"reference": reference, "why": why})
        nets = {net for _, net in self.netlist.pins_of(reference)}
        self._block(nets, f"{reference} is not simulated")

    def _terminal(self, reference: str, node: str) -> str:
        """`node`, or a node in front of it whose current is measured when a check asks for it."""
        checks = [check for check in self.bench.checks if check.through == reference]
        if not checks:
            return node
        index = self._next()
        self.elements.append(f"VP{index} {node} p{index} 0")
        for check in checks:
            self.vectors[check.name] = ("i", f"VP{index}")
        return f"p{index}"

    def _covered(self) -> set[str]:
        named = {place.reference for place in self._stated_places() if place.reference is not None}
        return named | set(self.bench.high_impedance)

    def add_parts(self) -> None:
        models = {part.reference: part for part in self.bench.parts}
        covered = self._covered()
        for reference, value in self.netlist.values.items():
            pins = self.netlist.pins_of(reference)
            if reference in self.netlist.unpopulated or reference.startswith("#") or not pins:
                continue
            prefix = _prefix(reference)
            if reference in models:
                self._add_model(models[reference], pins)
            elif prefix in PASSIVES:
                self._add_passive(prefix, reference, value, pins)
            elif prefix not in OPEN_PARTS and reference not in covered:
                self._leave_out(
                    reference, "name it in loads, signals, parts or high_impedance to cover it"
                )

    def _add_passive(
        self, kind: str, reference: str, value: str, pins: list[tuple[Pin, str]]
    ) -> None:
        amount = parse_value(kind, self.bench.values.get(reference, value))
        if len(pins) != 2:
            self._leave_out(reference, "only a part with two pins is read as a passive")
            return
        if amount is None:
            self._leave_out(reference, "its value is not readable; set one, or try it in values")
            return
        a, b = (self._node(net, (pin.reference, pin.number)) for pin, net in pins)
        nets = {net for _, net in pins}
        self._join(nets, set() if kind == "C" else nets)
        if kind == "C" and amount == 0:
            return
        amount = max(amount, 1e-3) if kind == "R" else max(amount, 1e-15)
        self.elements.append(
            f"{kind}{self._next()} {self._terminal(reference, a)} {b} {number(amount)}"
        )

    def _add_model(self, part: PartModel, pins: list[tuple[Pin, str]]) -> None:
        by_number = {pin.number: net for pin, net in pins}
        if part.model == REGULATOR:
            self._add_regulator(part, by_number)
            return
        if part.model == RESISTANCE:
            chosen = list(part.pins.values()) or [pin.number for pin, _ in pins]
        else:
            chosen = self._device_pins(DEVICES[part.model], part, pins)
        wanted = 2 if part.model == RESISTANCE else len(DEVICES[part.model].terminals)
        if len(chosen) != wanted:
            self._leave_out(part.reference, "its pins are not known; give parts[].pins")
            return
        nodes = [self._node(by_number[pin], (part.reference, pin)) for pin in chosen]
        gate = 1 if len(chosen) == 3 and DEVICES[part.model].letter == "M" else None
        nets = [by_number[pin] for pin in chosen]
        self._join(set(nets), {net for index, net in enumerate(nets) if index != gate})
        nodes[0] = self._terminal(part.reference, nodes[0])
        if part.model == RESISTANCE:
            self.elements.append(
                f"R{self._next()} {' '.join(nodes)} {number(part.numbers['ohms'])}"
            )
            return
        device = DEVICES[part.model]
        if device.letter == "M":
            nodes.append(nodes[-1])  # the body, tied to the source
        name = part.model.upper()
        self.device_models[name] = f".model {name} {device.spec}"
        self.elements.append(f"{device.letter}{self._next()} {' '.join(nodes)} {name}")

    @staticmethod
    def _device_pins(device: Device, part: PartModel, pins: list[tuple[Pin, str]]) -> list[str]:
        stated = {name.upper(): pin for name, pin in part.pins.items()}
        named = {_pin_name(pin): pin.number for pin, _ in pins}
        known = {**named, **stated}
        found = [
            next((known[name] for name in names if name in known), "") for names in device.terminals
        ]
        return [pin for pin in found if pin]

    def _add_regulator(self, part: PartModel, by_number: dict[str, str]) -> None:
        """An ideal pass element: the set voltage, or the input less its dropout. What leaves the
        output enters the input."""
        nets = {role: by_number[pin] for role, pin in part.pins.items()}
        node = {
            role: self._node(net, (part.reference, part.pins[role])) for role, net in nets.items()
        }
        self._join(set(nets.values()), set(nets.values()))
        i = self._next()
        supply = self._terminal(part.reference, node["in"])
        ground, volts, drop = node["gnd"], part.numbers["volts"], part.numbers["dropout_v"]
        across = f"(V({supply})-V({ground}))" if ground != GROUND else f"V({supply})"
        idle = number(part.numbers["quiescent_a"])
        self.elements += [
            f"B{i} r{i} {ground} V=max(0,min({number(volts)},{across}-{number(drop)}))",
            f"VR{i} r{i} q{i} 0",
            f"RR{i} q{i} {node['out']} 0.05",
            f"BI{i} {supply} {ground} I=max(0,I(VR{i}))+{idle}*min(1,max(0,{across}))",
        ]

    # ── the bench around the parts ──────────────────────────────────────────────────────────

    def add_bench(self) -> None:
        for index, supply in enumerate(self.bench.supplies):
            net = self._net_at(supply.at)
            if net == self.ground:
                raise DevelopmentError(f"invalid_bench: supplies[{index}].at is the ground net")
            self._supply_nets.add(net or "")
            i, node = self._next(), self._place(supply.at, "J")
            ramp, volts = number(supply.ramp_s), number(supply.volts)
            self.elements += [
                f"V{i} s{i} 0 PWL(0 0 {ramp} {volts})",
                f"RS{i} s{i} {node} {number(supply.source_ohm)}",
            ]
            for check in self.bench.checks:
                if check.through and self.net_named(check.through) == net:
                    self.vectors[check.name] = ("i", f"V{i}")
        for load in self.bench.loads:
            self._add_load(load)
        for signal in self.bench.signals:
            self._add_signal(signal)
        for place, farads in self.bench.capacitance:
            node = self._place(place)
            if node != GROUND:
                self.elements.append(f"C{self._next()} {node} 0 {number(farads)}")

    def _add_load(self, load: Load) -> None:
        node = self._place(load.at)
        if node == GROUND:
            return
        i = self._next()
        points = [(0.0, load.amps)]
        for at, amps in load.steps:
            points += [(at, points[-1][1]), (at + 1e-6, amps)]
        wave = " ".join(f"{number(at)} {number(amps)}" for at, amps in points)
        self.elements += [
            f"VC{i} c{i} 0 PWL({wave})",
            f"BL{i} {node} 0 I=V(c{i})*min(1,max(0,V({node})/{number(FADE_V)}))",
        ]

    def _add_signal(self, signal: Signal) -> None:
        i, node = self._next(), self._place(signal.at)
        period = 1 / signal.freq_hz
        timing = " ".join(
            number(value)
            for value in (
                signal.start_s,
                signal.edge_s,
                signal.edge_s,
                period / 2 - signal.edge_s,
                period,
            )
        )
        self.signals[str(signal.at)] = ("v", node)
        self._signal_nets.append((signal, self._net_at(signal.at) or ""))
        if signal.kind == "push_pull":
            self.elements += [
                f"V{i} s{i} 0 PULSE(0 {number(signal.high_v)} {timing})",
                f"RS{i} s{i} {node} {number(signal.source_ohm)}",
            ]
            return
        # Released until it starts, then pulled low for half of each period.
        self.elements += [
            f"V{i} s{i} 0 PULSE(0 1 {timing})",
            f"S{i} {node} 0 s{i} 0 SW{i}",
        ]
        self.device_models[f"SW{i}"] = (
            f".model SW{i} SW(Ron={number(signal.source_ohm)} Roff=1e9 Vt=0.5 Vh=0.1)"
        )

    def add_copper(self) -> None:
        if self.copper is None:
            return
        for net, pins in self.netlist.nets.items():
            copper = self.copper.get(net)
            wired = {(pin.reference, pin.number) for pin in pins} - {
                (pin.reference, pin.number)
                for pin in pins
                if pin.reference in self.netlist.unpopulated
            }
            if len(wired) < 2 and (copper is None or copper.routed):
                continue
            if copper is None or not copper.routed or not wired <= set(copper.pads):
                self.unrouted_nets.append(net)
                self._block({net}, f"{net} is not fully routed")
        used = {net for net, spot in self._nodes if spot is not None}
        for net in used:
            for a, b, ohms in self.copper[net].resistors:
                names = [self._spot(net, a), self._spot(net, b)]
                self.elements.append(f"RT{self._next()} {names[0]} {names[1]} {number(ohms)}")

    def _spot(self, net: str, spot: int) -> str:
        return self._nodes.setdefault((net, spot), f"n{len(self._nodes) + 1}")

    # ── checks ──────────────────────────────────────────────────────────────────────────────

    def add_checks(self) -> None:
        for check in self.bench.checks:
            if check.at is not None:
                self.vectors[check.name] = ("v", self._place(check.at))
                self._check_nets[check.name] = {self._net_at(check.at) or ""}
            else:
                self._add_current(check)

    def _add_current(self, check: Check) -> None:
        through = check.through or ""
        net = self.net_named(through)
        if through in self.netlist.values:
            self._check_nets[check.name] = {n for _, n in self.netlist.pins_of(through)}
        elif net is not None:
            self._check_nets[check.name] = {net}
        if check.name not in self.vectors:
            self._unprobed.add(check.name)

    def subject(self, check: Check) -> dict[str, str]:
        """What a check is about, as the schematic names it: a net, or the part a current is
        through. Empty until it is drawn."""
        if check.through in self.netlist.values:
            return {"reference": str(check.through)}
        net = self._net_at(check.at or Place(net=check.through))
        return {} if net is None else {"net": net}

    def blocked(self, check_name: str) -> str | None:
        """Why this check cannot be answered, or None."""
        if self.waiting_for:
            return "waiting for: " + ", ".join(self.waiting_for[:8])
        if self.ground in self.unrouted_nets:
            return f"{self.ground} is not fully routed"
        asked = self._check_nets.get(check_name, set()) - {self.ground}
        reached = _reach(asked, self._joined)
        reasons = sorted({reason for net in reached for reason in self._blockers.get(net, ())})
        if reasons:
            return "; ".join(reasons[:8])
        sources = self._supply_nets | {net for _, net in self._signal_nets}
        if asked and not _reach(asked, self._conducts) & sources:
            return "nothing in the bench drives it: no supply or signal reaches it"
        if check_name in self._unprobed:
            return "no simulated part or supply carries that current"
        return None

    def signal_on(self, check_name: str) -> tuple[Signal, bool] | None:
        """The signal whose line a check is on, and whether it is the very net the signal drives.
        The line goes on through a series part and ends at a supply."""
        asked = self._check_nets.get(check_name, set())
        own = next((signal for signal, net in self._signal_nets if net in asked), None)
        if own is not None:
            return own, True
        if asked & self._supply_nets:
            return None
        for signal, net in self._signal_nets:
            if _reach({net}, self._conducts, self._supply_nets) & asked:
                return signal, False
        return None

    # ── the deck ────────────────────────────────────────────────────────────────────────────

    def deck(self, engine: str) -> str:
        vectors = sorted({v for v in (*self.vectors.values(), *self.signals.values())})
        step, stop = number(self.bench.step_s), number(self.bench.stop_s)
        lines = [
            "solus",
            *self.elements,
            *(
                f"RG{index} {node} 0 {number(LEAK_OHM)}"
                for index, node in enumerate(self._nodes.values(), 1)
            ),
            *self.device_models.values(),
            f".tran {step} {stop} 0 {step}",
            *(f".save {kind}({name})" for kind, name in vectors if name != GROUND),
        ]
        if engine == "ltspice":
            lines.append(".options plotwinsize=0")
        return "\n".join([*lines, ".end", ""])


def _reach(start: set[str], links: dict[str, set[str]], ends: Collection[str] = ()) -> set[str]:
    """Every net joined to `start`, going no further than the nets in `ends`."""
    reached: set[str] = set()
    ahead = set(start)
    while ahead:
        net = ahead.pop()
        reached.add(net)
        if net not in ends:
            ahead |= links.get(net, set()) - reached
    return reached


def build_circuit(
    netlist: Netlist, bench: Bench, copper: dict[str, Copper] | None = None
) -> Circuit:
    circuit = Circuit(bench, netlist, copper)
    circuit.find_missing()
    if circuit.waiting_for:
        return circuit
    circuit.add_parts()
    circuit.add_bench()
    circuit.add_checks()
    circuit.add_copper()
    return circuit
