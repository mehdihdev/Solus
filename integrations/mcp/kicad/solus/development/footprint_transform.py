"""Embed, flip, rotate and move one footprint node, matching KiCad 10's own behaviour.

A footprint is re-serialized from a small tree (leaves are ("atom"|"str", raw text); lists are
Python lists), never from floats: untouched numbers keep their exact text. The flip is KiCad's
in-place left-right flip, verified against the `pcbnew` API: layers F.* <-> B.*, footprint
orientation r -> 180 - r, child local y negated, pad angles a -> 180 - a, texts a -> -a kept
within +-90 degrees (justification swapped when that took a half turn) and mirrored only on back
layers. Footprints holding anything this transform cannot mirror exactly are refused.
"""

import itertools
import uuid
from collections.abc import Callable
from decimal import Decimal
from typing import Any, Literal

from solus.development.board_inputs import (
    board_reference,
    coordinate,
    identity,
    net_name,
    quarter_turn,
)
from solus.development.common import format_number, quoted, text
from solus.development.footprint_library import FootprintDefinition
from solus.development.models import DevelopmentError
from solus.write.sexpr import Node, SExprSyntaxError, TokenKind, parse

Leaf = tuple[str, str]
Tree = Any
Side = Literal["front", "back"]

ALLOWED_HEADS = frozenset(
    {
        "layer", "uuid", "at", "descr", "tags", "property", "attr", "path", "sheetname",
        "sheetfile", "duplicate_pad_numbers_are_jumpers", "fp_line", "fp_rect", "fp_circle",
        "fp_arc", "fp_poly", "fp_curve", "fp_text", "pad", "model", "embedded_fonts",
        "embedded_files", "net_tie_pad_groups", "solder_mask_margin", "solder_paste_margin",
        "solder_paste_ratio", "solder_paste_margin_ratio", "clearance", "zone_connect",
        "thermal_width", "thermal_gap",
        "locked", "placed", "private_layers", "version", "generator", "generator_version",
        "tedit", "component_classes",
    }
)  # fmt: skip
_GRAPHICS = frozenset({"fp_line", "fp_rect", "fp_circle", "fp_arc", "fp_poly", "fp_curve"})
_COORDINATE_HEADS = frozenset({"start", "end", "center", "mid", "xy"})
_PAD_REFUSED = frozenset({"rect_delta", "options", "primitives", "chamfer", "chamfer_ratio"})
_LAYER_PAIRS = {
    "F.Cu": "B.Cu", "F.SilkS": "B.SilkS", "F.Mask": "B.Mask", "F.Paste": "B.Paste",
    "F.CrtYd": "B.CrtYd", "F.Fab": "B.Fab", "F.Adhes": "B.Adhes",
}  # fmt: skip
_FLIPPED = {**_LAYER_PAIRS, **{back: front for front, back in _LAYER_PAIRS.items()}}
_DROPPED_ON_EMBED = frozenset({"version", "generator", "generator_version", "tedit"})
_FULL_TURN = Decimal(360)


# --- tree <-> bytes -----------------------------------------------------------------------


def _tree(node: Node, data: bytes) -> Tree:
    if node.kind is TokenKind.ATOM:
        return ("atom", str(node.value))
    if node.kind is TokenKind.STRING:
        return ("str", data[node.start + 1 : node.end - 1].decode())
    return [_tree(child, data) for child in node.children]


def parse_tree(data: bytes) -> Tree:
    try:
        return _tree(parse(data), data)
    except (SExprSyntaxError, UnicodeError, RecursionError) as exc:
        raise DevelopmentError("guard_failed") from exc


def _is_leaf(tree: Tree) -> bool:
    return isinstance(tree, tuple)


def _leaf_text(leaf: Leaf) -> str:
    return leaf[1] if leaf[0] == "atom" else '"' + leaf[1] + '"'


def _format(tree: Tree, level: int) -> str:
    if _is_leaf(tree):
        return _leaf_text(tree)
    split = next((i for i, item in enumerate(tree) if not _is_leaf(item)), len(tree))
    lead, rest = tree[:split], tree[split:]
    inline = " ".join(_leaf_text(item) for item in lead)
    if not rest:
        return f"({inline})"
    indent = "\t" * (level + 1)
    body = "".join(f"\n{indent}{_format(item, level + 1)}" for item in rest)
    return f"({inline}{body}\n{'\t' * level})"


def serialize(tree: Tree, level: int = 1) -> bytes:
    return _format(tree, level).encode()


# --- small tree helpers -------------------------------------------------------------------


def _head(tree: Tree) -> str | None:
    if _is_leaf(tree) or not tree or not _is_leaf(tree[0]):
        return None
    return str(tree[0][1])


def _leaf(text_: str) -> Leaf:
    return ("atom", text_)


def _string(raw_text: str) -> Leaf:
    return ("str", _escape(raw_text))


def _escape(plain: str) -> str:
    return quoted(plain)[1:-1].decode()


def _child(tree: Tree, name: str) -> Tree | None:
    found = [item for item in tree if _head(item) == name]
    if len(found) > 1:
        raise DevelopmentError("ambiguous_target")
    return found[0] if found else None


def _replace(tree: Tree, name: str, new: Tree) -> Tree:
    return [new if _head(item) == name else item for item in tree]


def _map(tree: Tree, name: str, change: Callable[[Tree], Tree]) -> Tree:
    return [change(item) if _head(item) == name else item for item in tree]


def _decimal(leaf: Leaf) -> Decimal:
    try:
        return Decimal(leaf[1])
    except ArithmeticError as exc:
        raise DevelopmentError("unsupported_symbol") from exc


def _number(number: Decimal) -> Leaf:
    if number == 0:
        return _leaf("0")
    return _leaf(format(number.normalize(), "f"))


def _negated(leaf: Leaf) -> Leaf:
    number = _decimal(leaf)
    if number == 0:
        return leaf
    return _leaf(leaf[1][1:] if leaf[1].startswith("-") else "-" + leaf[1])


def _angle(number: Decimal) -> Decimal:
    return ((number % _FULL_TURN) + _FULL_TURN) % _FULL_TURN


def _signed(number: Decimal) -> Decimal:
    turned = _angle(number)
    return turned - _FULL_TURN if turned > 180 else turned


# --- validation ---------------------------------------------------------------------------


def _refuse() -> DevelopmentError:
    return DevelopmentError("unsupported_symbol")


def _check_layer_name(name: str) -> None:
    if name.startswith("In") and name.endswith(".Cu"):
        raise _refuse()


def _check_pad(pad: Tree) -> None:
    if len(pad) > 3 and _is_leaf(pad[3]) and pad[3][1] == "custom":
        raise _refuse()
    if any(_head(item) in _PAD_REFUSED for item in pad):
        raise _refuse()


def _check_nested_layers(tree: Tree) -> None:
    if _is_leaf(tree):
        return
    if _head(tree) in ("layer", "layers"):
        for item in tree[1:]:
            if _is_leaf(item):
                _check_layer_name(item[1])
    for item in tree:
        _check_nested_layers(item)


def _side(tree: Tree) -> Side:
    if _head(tree) != "footprint" or len(tree) < 3:
        raise DevelopmentError("guard_failed")
    layer = _child(tree, "layer")
    if layer is None or len(layer) != 2 or not _is_leaf(layer[1]):
        raise _refuse()
    if layer[1][1] == "F.Cu":
        return "front"
    if layer[1][1] == "B.Cu":
        return "back"
    raise _refuse()


def _check_no_zone(tree: Tree) -> None:
    """A board file stores a footprint's zones in absolute board coordinates, so any move,
    rotation or flip would need them transformed too: refuse rather than misplace a keepout."""
    if any(_head(item) == "zone" for item in tree[2:]):
        raise _refuse()


def _check_content(tree: Tree) -> None:
    """Rotating needs every angle-bearing child known."""
    for item in tree[2:]:
        if _head(item) not in ALLOWED_HEADS:
            raise _refuse()


def _check_mirrorable(tree: Tree) -> None:
    """Flipping also needs every shape to mirror exactly."""
    _check_content(tree)
    for item in tree[2:]:
        if _head(item) == "pad":
            _check_pad(item)
        if _head(item) == "fp_arc" and _child(item, "angle") is not None:
            raise _refuse()
    _check_nested_layers(tree)


# --- pose ---------------------------------------------------------------------------------


def _footprint_rotation(tree: Tree) -> Decimal:
    at = _child(tree, "at")
    if at is None or len(at) not in (3, 4):
        raise DevelopmentError("guard_failed")
    return _angle(_decimal(at[3])) if len(at) == 4 else Decimal(0)


def _with_pose(tree: Tree, x_mm: float, y_mm: float, rotation: int) -> Tree:
    items = [_leaf("at"), _leaf(format_number(x_mm)), _leaf(format_number(y_mm))]
    turned = _signed(Decimal(rotation))
    if turned != 0:
        items.append(_number(turned))
    return _replace(tree, "at", items)


def _map_layer(leaf: Tree) -> Tree:
    return ("str", _FLIPPED.get(leaf[1], leaf[1])) if leaf[0] == "str" else leaf


def _flip_layer_node(node: Tree) -> Tree:
    return [node[0], *[_map_layer(item) for item in node[1:]]]


# --- rotation (no flip) -------------------------------------------------------------------


def _shift_angle(at: Tree, delta: Decimal, keep_zero: bool) -> Tree:
    current = _decimal(at[3]) if len(at) == 4 else Decimal(0)
    turned = _angle(current + delta)
    tail = [_number(turned)] if (turned != 0 or keep_zero) else []
    return [*at[:3], *tail]


def _rotate_child(item: Tree, delta: Decimal) -> Tree:
    name = _head(item)
    if name == "pad":
        return _map(item, "at", lambda at: _shift_angle(at, delta, False))
    if name in ("property", "fp_text"):
        return _map(item, "at", lambda at: _shift_angle(at, delta, True))
    return item


def _rotate(tree: Tree, delta: Decimal) -> Tree:
    return [_rotate_child(item, delta) for item in tree]


# --- flip ---------------------------------------------------------------------------------


def _negate_y(tree: Tree) -> Tree:
    if _is_leaf(tree):
        return tree
    if _head(tree) in _COORDINATE_HEADS and len(tree) == 3:
        return [tree[0], tree[1], _negated(tree[2])]
    return [_negate_y(item) for item in tree]


def _flip_graphic(item: Tree) -> Tree:
    return _map(_negate_y(item), "layer", _flip_layer_node)


def _flip_pad_at(at: Tree) -> Tree:
    current = _decimal(at[3]) if len(at) == 4 else Decimal(0)
    turned = _angle(Decimal(180) - current)
    return [*at[:2], _negated(at[2]), *([_number(turned)] if turned != 0 else [])]


def _flip_drill(drill: Tree) -> Tree:
    return _map(drill, "offset", lambda offset: [offset[0], offset[1], _negated(offset[2])])


def _flip_pad(item: Tree) -> Tree:
    flipped = _map(item, "at", _flip_pad_at)
    flipped = _map(flipped, "layers", _flip_layer_node)
    return _map(flipped, "drill", _flip_drill)


_JUSTIFY_SWAP = {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}


def _justify(effects: Tree, swap: bool, mirror: bool) -> Tree:
    existing = _child(effects, "justify")
    words = [leaf[1] for leaf in (existing[1:] if existing else []) if _is_leaf(leaf)]
    if swap:
        words = [_JUSTIFY_SWAP.get(word, word) for word in words]
    kept = [w for w in words if w != "mirror"]
    kept = [w for w in ("left", "right") if w in kept] + [w for w in ("top", "bottom") if w in kept]
    if mirror:
        kept.append("mirror")
    others = [item for item in effects if _head(item) != "justify"]
    if not kept:
        return others
    return [*others, [_leaf("justify"), *[_leaf(word) for word in kept]]]


def _text_angle(at: Tree) -> tuple[Tree, bool]:
    current = _decimal(at[3]) if len(at) == 4 else Decimal(0)
    turned = _signed(-current)
    swapped = turned > 90 or turned <= -90
    if turned > 90:
        turned -= 180
    elif turned <= -90:
        turned += 180
    return [*at[:2], _negated(at[2]), _number(turned)], swapped


def _flip_text(item: Tree) -> Tree:
    flipped = _map(item, "layer", _flip_layer_node)
    layer = _child(flipped, "layer")
    mirrored = layer is not None and len(layer) == 2 and layer[1][1].startswith("B.")
    at = _child(flipped, "at")
    if at is None:
        raise DevelopmentError("guard_failed")
    new_at, swapped = _text_angle(at)
    flipped = _replace(flipped, "at", new_at)
    effects = _child(flipped, "effects")
    if effects is None:
        return (
            flipped
            if not mirrored
            else [*flipped, [_leaf("effects"), [_leaf("justify"), _leaf("mirror")]]]
        )
    return _replace(flipped, "effects", _justify(effects, swapped, mirrored))


def _flip_child(item: Tree) -> Tree:
    name = _head(item)
    if name == "layer":
        return _flip_layer_node(item)
    if name == "at":
        return item
    if name == "pad":
        return _flip_pad(item)
    if name in ("property", "fp_text"):
        return _flip_text(item)
    if name in _GRAPHICS:
        return _flip_graphic(item)
    return item


def _flip(tree: Tree) -> Tree:
    rotation = _footprint_rotation(tree)
    flipped = [_flip_child(item) if not _is_leaf(item) else item for item in tree]
    at = _child(flipped, "at")
    if at is None:
        raise DevelopmentError("guard_failed")
    turned = _signed(Decimal(180) - rotation)
    return _replace(flipped, "at", [*at[:3], *([_number(turned)] if turned != 0 else [])])


# --- public operations --------------------------------------------------------------------


def place_footprint(data: bytes, x_mm: float, y_mm: float, rotation_deg: int, side: str) -> bytes:
    """The footprint at (x, y) with `(at ... rotation_deg)` on `side`, geometry as KiCad's flip."""
    x, y = coordinate(x_mm), coordinate(y_mm)
    turn = quarter_turn(rotation_deg)
    if side not in ("front", "back"):
        raise DevelopmentError("invalid_geometry")
    tree = parse_tree(data)
    _check_no_zone(tree)
    if _side(tree) != side:
        _check_mirrorable(tree)
        tree = _flip(tree)
    delta = _angle(Decimal(turn) - _footprint_rotation(tree))
    if delta != 0:
        _check_content(tree)
        tree = _rotate(tree, delta)
    return serialize(_with_pose(tree, x, y, turn))


def _set_property(tree: Tree, name: str, plain: str) -> Tree:
    def change(item: Tree) -> Tree:
        if item[1][1] == name and len(item) > 2:
            return [*item[:2], _string(plain), *item[3:]]
        return item

    result = _map(tree, "property", change)
    return _map(result, "fp_text", lambda item: _legacy_text(item, name, plain))


def _legacy_text(item: Tree, name: str, plain: str) -> Tree:
    if len(item) > 2 and item[1][1] == name.lower():
        return [*item[:2], _string(plain), *item[3:]]
    return item


def _with_attribute(tree: Tree, word: str) -> Tree:
    attr = _child(tree, "attr")
    if attr is None:
        return [*tree, [_leaf("attr"), _leaf(word)]]
    if any(_is_leaf(item) and item[1] == word for item in attr):
        return tree
    return _replace(tree, "attr", [*attr, _leaf(word)])


_HIDDEN_FIELD = (
    '(property "{name}" "{value}" (at 0 0 0) (layer "F.Fab") (hide yes)'
    " (effects (font (size 1.27 1.27))))"
)
_MAX_FIELD_NAME = 64
_MAX_FIELD_VALUE = 256


_FIELDS_THAT_REPLACE = frozenset({"Description", "Datasheet"})


def _with_fields(tree: Tree, fields: dict[str, str]) -> Tree:
    present = {item[1][1] for item in tree if _head(item) == "property" and len(item) > 1}
    added = []
    for name, field_value in sorted(fields.items()):
        text(name, _MAX_FIELD_NAME)
        text(field_value, _MAX_FIELD_VALUE, allow_empty=True)
        if name in present and name in _FIELDS_THAT_REPLACE:
            tree = _set_property(tree, name, field_value)
        if name in present:
            continue
        node = parse_tree(
            _HIDDEN_FIELD.format(name=_escape(name), value=_escape(field_value)).encode()
        )
        added.append(node)
    if not added:
        return tree
    last = max(i for i, item in enumerate(tree) if _head(item) == "property")
    return [*tree[: last + 1], *added, *tree[last + 1 :]]


def _with_net(pad: Tree, net: str | None) -> Tree:
    if net is None:
        return pad
    node = [_leaf("net"), _string(net)]
    layers = next((i for i, item in enumerate(pad) if _head(item) == "layers"), len(pad) - 1)
    return [*pad[: layers + 1], node, *pad[layers + 1 :]]


def check_embeddable(definition: FootprintDefinition) -> None:
    """Refuse a library footprint that must be placed on the front and holds no zone."""
    tree = parse_tree(definition.data)
    if _side(tree) != "front":
        raise _refuse()
    _check_no_zone(tree)


def embed_footprint(
    definition: FootprintDefinition,
    *,
    reference: str,
    value: str | None,
    identity: str,
    x_mm: float,
    y_mm: float,
    nets: dict[str, str],
    fields: dict[str, str] | None = None,
    board_only: bool = False,
) -> bytes:
    """The library footprint as a board node on the front, with identity, pose and pad nets.

    `fields` are schematic symbol fields copied in as hidden properties (as KiCad's own update
    does, so schematic parity holds); `board_only` marks a part that has no schematic symbol."""
    ref = board_reference(reference)
    x, y = coordinate(x_mm), coordinate(y_mm)
    uid = _identity(identity)
    pad_nets = {number: net_name(net) for number, net in nets.items()}
    if not set(pad_nets) <= set(definition.pad_numbers):
        raise DevelopmentError("unsupported_value")
    check_embeddable(definition)
    tree = parse_tree(definition.data)
    kept = [i for i in tree[2:] if _head(i) not in _DROPPED_ON_EMBED and _head(i) != "uuid"]
    items = _reseeded(kept, uid)
    layer_at = next(i for i, item in enumerate(items) if _head(item) == "layer")
    pose = [_leaf("at"), _leaf(format_number(x)), _leaf(format_number(y))]
    items = [*items[: layer_at + 1], [_leaf("uuid"), _string(uid)], pose, *items[layer_at + 1 :]]
    items = [
        _with_net(item, pad_nets.get(item[1][1])) if _head(item) == "pad" else item
        for item in items
    ]
    result = [tree[0], _string(definition.library_id), *items]
    result = _with_attribute(result, "board_only") if board_only else result
    result = _with_fields(result, fields or {})
    result = _set_property(result, "Reference", ref)
    if value is not None:
        result = _set_property(result, "Value", text(value, 256))
    return serialize(result)


def _identity(value: str) -> str:
    return identity(value)


def _reseeded(tree: list[Tree], owner: str) -> list[Tree]:
    """Every nested uuid of a library footprint replaced by one derived from the placed
    footprint's identity, so two placements of one part never share an identity."""
    counter = itertools.count()

    def walk(node: Tree) -> Tree:
        if _is_leaf(node):
            return node
        if _head(node) == "uuid" and len(node) == 2:
            derived = uuid.uuid5(uuid.NAMESPACE_URL, f"solus:kicad:child:{owner}:{next(counter)}")
            return [node[0], _string(str(derived))]
        return [walk(item) for item in node]

    return [walk(item) for item in tree]


def pad_extent(definition: FootprintDefinition) -> tuple[float, float, float, float]:
    """(min_x, max_x, min_y, max_y) over the library footprint's pads, in its own frame."""
    xs: list[float] = []
    ys: list[float] = []
    for item in parse_tree(definition.data)[2:]:
        if _head(item) != "pad":
            continue
        at, size = _child(item, "at"), _child(item, "size")
        if at is None or size is None or len(at) < 3 or len(size) < 3:
            continue
        x, y = float(_decimal(at[1])), float(_decimal(at[2]))
        half_w, half_h = float(_decimal(size[1])) / 2, float(_decimal(size[2])) / 2
        xs += [x - half_w, x + half_w]
        ys += [y - half_h, y + half_h]
    return (min(xs), max(xs), min(ys), max(ys)) if xs else (-1.0, 1.0, -1.0, 1.0)
