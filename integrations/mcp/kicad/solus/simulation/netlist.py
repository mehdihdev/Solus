"""A schematic's parts and nets from KiCad's own kicadxml export, read as untrusted input."""

from dataclasses import dataclass
from xml.etree import ElementTree as ET  # noqa: S405 - DTD/entities refused before parsing

from solus.development.models import DevelopmentError

MAX_XML_BYTES = 8 * 1024 * 1024
MAX_PARTS = 512
MAX_PINS = 4096


@dataclass(frozen=True)
class Pin:
    reference: str
    number: str
    name: str


@dataclass(frozen=True)
class Netlist:
    values: dict[str, str]
    nets: dict[str, tuple[Pin, ...]]
    unpopulated: frozenset[str]

    def pins_of(self, reference: str) -> list[tuple[Pin, str]]:
        """Each pin of a part, with its net."""
        return [
            (pin, net)
            for net, pins in self.nets.items()
            for pin in pins
            if pin.reference == reference
        ]


def _root(data: bytes) -> ET.Element:
    if len(data) > MAX_XML_BYTES:
        raise DevelopmentError("file_too_large")
    try:
        text = data.decode("utf-8")
        if "<!DOCTYPE" in text or "<!ENTITY" in text:
            raise DevelopmentError("guard_failed")
        root = ET.fromstring(text)  # noqa: S314 - size/UTF-8/DTD guard above
    except (UnicodeError, ET.ParseError):
        raise DevelopmentError("guard_failed") from None
    if root.tag != "export" or root.find("nets") is None or root.find("components") is None:
        raise DevelopmentError("guard_failed")
    return root


def read_netlist(data: bytes) -> Netlist:
    root = _root(data)
    values: dict[str, str] = {}
    unpopulated: set[str] = set()
    from_power: set[str] = set()
    for part in root.findall("components/comp"):
        reference = part.get("ref") or ""
        values[reference] = part.findtext("value") or ""
        if any((item.get("name") or "").lower() == "dnp" for item in part.findall("property")):
            unpopulated.add(reference)
        source = part.find("libsource")
        if source is not None and source.get("lib") == "power":
            from_power.add(reference)
    nets: dict[str, tuple[Pin, ...]] = {}
    for net in root.findall("nets/net"):
        pins = tuple(
            Pin(node.get("ref") or "", node.get("pin") or "", node.get("pinfunction") or "")
            for node in net.findall("node")
        )
        nets[net.get("name") or ""] = pins
    # A power port or PWR_FLAG is a drawing mark, not a part. A library's name proves nothing on
    # its own (a team may call its regulators "power"), so the mark's single pin is required too.
    joined = [pin.reference for pins in nets.values() for pin in pins]
    unpopulated |= {reference for reference in from_power if joined.count(reference) == 1}
    if len(values) > MAX_PARTS or sum(map(len, nets.values())) > MAX_PINS:
        raise DevelopmentError("file_too_large")
    return Netlist(values, nets, frozenset(unpopulated))
