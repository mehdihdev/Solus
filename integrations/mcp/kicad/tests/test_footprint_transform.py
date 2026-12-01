"""Footprint embed/flip/rotate: geometry must match KiCad's own Flip and rotate."""

from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import pytest

from board_support import FIXTURES  # isort: skip
from solus.development.board_structural import board_document
from solus.development.footprint_library import FootprintResolver
from solus.development.footprint_transform import (
    embed_footprint,
    parse_tree,
    place_footprint,
    serialize,
)
from solus.development.models import DevelopmentError
from solus.development.structural import children, head, value

Tree = Any


def footprint_bytes(path: Path, reference: str = "J1") -> bytes:
    data = path.read_bytes()
    for node in children(board_document(data), "footprint"):
        for prop in children(node, "property"):
            if value(prop) == "Reference" and value(prop, 2) == reference:
                return data[node.start : node.end]
    raise AssertionError("no such footprint")


def _number(text: str) -> str | None:
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    return format(number.normalize(), "f") if number != 0 else "0"


def _is_end(item: Tree) -> bool:
    return isinstance(item, list) and item[0][1] in ("start", "end")


def canonical(tree: Tree, parent: str = "") -> Tree:
    """Comparable form: numbers normalised, angles mod 360, graphics order ignored."""
    if not isinstance(tree, list):
        kind, text = tree
        number = _number(text) if kind == "atom" else None
        return (kind, number if number is not None else text)
    items = [
        canonical(item, tree[0][1] if tree and not isinstance(tree[0], list) else "")
        for item in tree
    ]
    name = tree[0][1] if tree and not isinstance(tree[0], list) else ""
    if name == "at" and parent in ("pad", "property", "fp_text", "footprint"):
        items = (items + [("atom", "0")])[:4] if len(items) == 3 else items
        items[3] = ("atom", str(((Decimal(items[3][1]) % 360) + 360) % 360))
    if name == "pts":
        return items
    if name == "fp_arc":  # KiCad re-saves an arc with its own start/end orientation
        ends = sorted((i[1:] for i in items if _is_end(i)), key=repr)
        items = [i for i in items if not _is_end(i)] + [[("atom", "ends"), *ends]]
    lead = [i for i in items if not isinstance(i, list)]
    rest = sorted((i for i in items if isinstance(i, list)), key=repr)
    return lead + rest


def tree_of(data: bytes) -> Tree:
    return canonical(parse_tree(data))


def assert_same_geometry(mine: bytes, expected: bytes) -> None:
    left, right = tree_of(mine), tree_of(expected)
    if left != right:
        first = (
            next((a, b) for a, b in zip(left[1:], right[1:], strict=False) if a != b)
            if len(left) == len(right)
            else (len(left), len(right))
        )
        raise AssertionError(f"geometry differs from KiCad: {repr(first)[:900]}")


def test_flip_reproduces_kicads_own_flip_of_the_golden_footprint() -> None:
    front = footprint_bytes(FIXTURES / "j1_front.kicad_pcb")
    expected = footprint_bytes(FIXTURES / "j1_back_by_kicad.kicad_pcb")
    assert_same_geometry(place_footprint(front, 116, 88, 0, "back"), expected)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_flip_then_rotate_matches_kicad_on_the_synthetic_footprint(rotation: int) -> None:
    front = footprint_bytes(FIXTURES / "syn_front.kicad_pcb")
    expected = footprint_bytes(FIXTURES / f"syn_back_r{rotation}.kicad_pcb")
    assert_same_geometry(place_footprint(front, 116, 88, rotation, "back"), expected)


@pytest.mark.parametrize("rotation", [90, 180, 270])
def test_front_rotation_matches_kicad(rotation: int) -> None:
    front = footprint_bytes(FIXTURES / "syn_front.kicad_pcb")
    expected = footprint_bytes(FIXTURES / f"syn_front_r{rotation}.kicad_pcb")
    assert_same_geometry(place_footprint(front, 116, 88, rotation, "front"), expected)


def test_flipping_back_to_the_front_matches_kicads_second_flip() -> None:
    back = footprint_bytes(FIXTURES / "j1_back_by_kicad.kicad_pcb")
    expected = footprint_bytes(FIXTURES / "j1_front_by_kicad_reflip.kicad_pcb")
    assert_same_geometry(place_footprint(back, 116, 88, 180, "front"), expected)


def test_a_text_on_a_user_layer_is_not_mirrored_by_a_flip() -> None:
    front = footprint_bytes(FIXTURES / "user_text_front.kicad_pcb")
    expected = footprint_bytes(FIXTURES / "user_text_back_by_kicad.kicad_pcb")
    assert_same_geometry(place_footprint(front, 116, 88, 0, "back"), expected)


def test_move_changes_only_the_position() -> None:
    front = footprint_bytes(FIXTURES / "syn_front.kicad_pcb")
    moved = place_footprint(front, 50.5, 20.25, 180, "front")
    original = canonical(parse_tree(front))
    after = canonical(parse_tree(moved))
    assert after != original
    assert (
        place_footprint(moved, 116, 88, 180, "front")
        and tree_of(place_footprint(moved, 116, 88, 180, "front")) == original
    )


def test_flip_preserves_uuids_and_pad_nets() -> None:
    front = footprint_bytes(FIXTURES / "syn_front.kicad_pcb")
    flipped = place_footprint(front, 116, 88, 0, "back")

    def pairs(data: bytes) -> set[tuple[str, str]]:
        node = children(board_document(b"(kicad_pcb " + data + b")"), "footprint")[0]
        return {
            (
                value(children(p, "uuid")[0]),
                value(children(p, "net")[0]) if children(p, "net") else "",
            )
            for p in children(node, "pad")
        }

    assert pairs(front) == pairs(flipped)


def test_the_model_node_is_untouched_by_a_flip() -> None:
    front = footprint_bytes(FIXTURES / "syn_front.kicad_pcb")
    flipped = place_footprint(front, 116, 88, 90, "back")
    assert b"(xyz 1 2 3)" in b" ".join(flipped.split()) and b"(xyz 10 20 30)" in b" ".join(
        flipped.split()
    )


def test_a_footprint_with_a_keepout_zone_is_never_transformed() -> None:
    """A board file keeps a footprint's zones in absolute coordinates (KiCad reads library-local
    ones as absolute), so moving, rotating or flipping one would misplace its keepout."""
    front = footprint_bytes(FIXTURES / "qfn_front.kicad_pcb", "U1")
    for pose in ((50, 60, 0, "front"), (116, 88, 90, "front"), (116, 88, 0, "back")):
        with pytest.raises(DevelopmentError) as raised:
            place_footprint(front, *pose)
        assert raised.value.reason == "unsupported_symbol"


def test_a_library_footprint_with_a_zone_is_not_embedded(resolver: FootprintResolver) -> None:
    root = resolver.root / "Lib.pretty" / "Z.kicad_mod"
    root.write_bytes(
        FOOTPRINT.replace(b'"R_X"', b'"Z"', 1).replace(b"(embedded_fonts no)", b"(zone (net 0))")
    )
    with pytest.raises(DevelopmentError) as raised:
        embed_footprint(
            resolver.resolve("Lib:Z"), reference="U1", value=None, x_mm=1, y_mm=1, nets={},
            identity="11111111-2222-4333-8444-555555555555",
        )  # fmt: skip
    assert raised.value.reason == "unsupported_symbol"


def test_a_move_needs_no_knowledge_of_the_footprint_content() -> None:
    front = footprint_bytes(FIXTURES / "j1_front.kicad_pcb").replace(
        b'(layer "F.Cu")', b'(layer "F.Cu")\n(group "g")', 1
    )
    assert b"(at 50 60 180)" in place_footprint(front, 50, 60, 180, "front")
    with pytest.raises(DevelopmentError):
        place_footprint(front, 50, 60, 90, "front")


@pytest.mark.parametrize(
    "mutation",
    [
        lambda t: t.replace(
            b'(layer "F.Cu")', b'(layer "F.Cu")\n(fp_text_box "x" (start 0 0) (end 1 1))', 1
        ),
        lambda t: t.replace(b'(layer "F.Fab")', b'(layer "In1.Cu")', 1),
        lambda t: t.replace(b"smd rect", b"smd custom", 1),
        lambda t: t.replace(b"(size 0.3 1.3)", b"(size 0.3 1.3) (rect_delta 0 0.2)", 1),
        lambda t: t.replace(b'(layer "F.Cu")', b'(layer "F.Cu")\n(group "g")', 1),
    ],
)
def test_unsupported_footprint_content_is_refused(mutation: Any) -> None:
    front = footprint_bytes(FIXTURES / "j1_front.kicad_pcb")
    with pytest.raises(DevelopmentError) as raised:
        place_footprint(mutation(front), 116, 88, 0, "back")
    assert raised.value.reason == "unsupported_symbol"


def test_a_legacy_arc_with_an_angle_is_refused_on_flip() -> None:
    front = footprint_bytes(FIXTURES / "syn_front.kicad_pcb").replace(
        b"(mid 2 2)", b"(angle 90)", 1
    )
    with pytest.raises(DevelopmentError):
        place_footprint(front, 116, 88, 0, "back")


@pytest.mark.parametrize("bad", [(1, 2, 45, "front"), (1, 2, 0, "top"), (1e9, 2, 0, "front")])
def test_pose_is_validated(bad: tuple[float, float, int, str]) -> None:
    front = footprint_bytes(FIXTURES / "j1_front.kicad_pcb")
    with pytest.raises(DevelopmentError):
        place_footprint(front, *bad)


def test_serialization_round_trips_and_keeps_escapes_verbatim() -> None:
    source = b'(footprint "L:N" (descr "a \\"quoted\\" \\\\ back") (pad "1" smd rect (at 1 2)))'
    tree = parse_tree(source)
    assert parse_tree(serialize(tree)) == tree
    assert b'\\"quoted\\"' in serialize(tree) and b"\\\\ back" in serialize(tree)


FOOTPRINT = (
    b'(footprint "R_X" (version 20260206) (generator "g") (generator_version "10.0")\n'
    b'\t(layer "F.Cu")\n\t(descr "d")\n'
    b'\t(property "Reference" "REF**" (at 0 -1 0) (layer "F.SilkS") (effects (font (size 1 1))))\n'
    b'\t(property "Value" "R_X" (at 0 1 0) (layer "F.Fab") (effects (font (size 1 1))))\n'
    b'\t(pad "1" smd rect (at -1 0) (size 1 1) (layers "F.Cu" "F.Mask") (roundrect_rratio 0.25))\n'
    b'\t(pad "2" smd rect (at 1 0) (size 1 1) (layers "F.Cu" "F.Mask"))\n'
    b'\t(pad "MP" smd rect (at 3 0) (size 1 1) (layers "F.Cu" "F.Mask"))\n'
    b'\t(pad "MP" smd rect (at -3 0) (size 1 1) (layers "F.Cu" "F.Mask"))\n'
    b"\t(embedded_fonts no)\n)\n"
)


@pytest.fixture
def resolver(tmp_path: Path) -> FootprintResolver:
    (tmp_path / "Lib.pretty").mkdir()
    (tmp_path / "Lib.pretty" / "R_X.kicad_mod").write_bytes(FOOTPRINT)
    return FootprintResolver(tmp_path)


def _embedded(resolver: FootprintResolver, **overrides: Any) -> bytes:
    arguments: dict[str, Any] = {
        "reference": "R7",
        "value": '4.7k "x"',
        "identity": "11111111-2222-4333-8444-555555555555",
        "x_mm": 10.5,
        "y_mm": 20,
        "nets": {"1": "GND", "MP": 'N"1'},
    }
    arguments.update(overrides)
    return embed_footprint(resolver.resolve("Lib:R_X"), **arguments)


def test_embed_sets_identity_pose_texts_and_pad_nets(resolver: FootprintResolver) -> None:
    node = children(board_document(b"(kicad_pcb " + _embedded(resolver) + b")"), "footprint")[0]
    assert value(node) == "Lib:R_X"
    assert [head(c) for c in node.children[:5]] == [None, None, "layer", "uuid", "at"]
    assert not children(node, "version") and not children(node, "generator")
    assert not children(node, "generator_version")
    assert value(children(node, "uuid")[0]) == "11111111-2222-4333-8444-555555555555"
    at = children(node, "at")[0]
    assert (value(at, 1), value(at, 2)) == ("10.5", "20")
    props = {value(p): value(p, 2) for p in children(node, "property")}
    assert props == {"Reference": "R7", "Value": '4.7k "x"'}
    nets = [
        (value(p), value(children(p, "net")[0]) if children(p, "net") else None)
        for p in children(node, "pad")
    ]
    assert nets == [("1", "GND"), ("2", None), ("MP", 'N"1'), ("MP", 'N"1')]


def test_library_footprints_with_child_uuids_embed_with_unique_identities(tmp_path: Path) -> None:
    body = FOOTPRINT.replace(
        b'(layer "F.Cu")\n\t(descr', b'(layer "F.Cu")\n\t(uuid "keepme")\n\t(descr', 1
    ).replace(b'(pad "1" smd rect', b'(pad "1" smd rect (uuid "child-1")', 1)
    (tmp_path / "Lib.pretty").mkdir()
    (tmp_path / "Lib.pretty" / "R_X.kicad_mod").write_bytes(body)
    library = FootprintResolver(tmp_path)
    one = _embedded(library)
    two = _embedded(library, reference="R8", identity="99999999-2222-4333-8444-555555555555")
    board = board_document(b"(kicad_pcb " + one + two + b")")  # refuses a shared uuid
    assert len(children(board, "footprint")) == 2
    assert b"keepme" not in one and b"child-1" not in one
    assert one != two and one.count(b"(uuid") == 2


def test_embed_copies_symbol_fields_as_hidden_properties_and_can_mark_board_only(
    resolver: FootprintResolver,
) -> None:
    node = children(
        board_document(
            b"(kicad_pcb "
            + _embedded(resolver, fields={"MPN": 'RC"0603', "Value": "ignored"}, board_only=True)
            + b")"
        ),
        "footprint",
    )[0]
    props = {value(p): value(p, 2) for p in children(node, "property")}
    assert props["MPN"] == 'RC"0603'
    assert props["Value"] == '4.7k "x"'  # an existing property is never overwritten by a field
    mpn = next(p for p in children(node, "property") if value(p) == "MPN")
    assert children(mpn, "hide") and value(children(mpn, "layer")[0]) == "F.Fab"
    assert [c.value for c in children(node, "attr")[0].children[1:]] == ["board_only"]


def test_embed_default_value_is_kept_when_none_is_given(resolver: FootprintResolver) -> None:
    node = children(
        board_document(b"(kicad_pcb " + _embedded(resolver, value=None) + b")"), "footprint"
    )[0]
    props = {value(p): value(p, 2) for p in children(node, "property")}
    assert props["Value"] == "R_X"


def test_two_embeds_do_not_collide_on_identity(resolver: FootprintResolver) -> None:
    other = _embedded(resolver, reference="R8", identity="99999999-2222-4333-8444-555555555555")
    board = b"(kicad_pcb " + _embedded(resolver) + other + b")"
    assert len(children(board_document(board), "footprint")) == 2


@pytest.mark.parametrize(
    "overrides",
    [
        {"reference": "bad ref"},
        {"reference": ""},
        {"identity": "not-a-uuid"},
        {"x_mm": float("nan")},
        {"y_mm": 1001.0},
        {"nets": {"1": "bad\nnet"}},
        {"nets": {"1": ""}},
        {"nets": {"9": "GND"}},
        {"value": "x\ny"},
        {"fields": {"bad\nname": "x"}},
        {"fields": {"MPN": "x\ny"}},
        {"fields": {"M" * 65: "x"}},
    ],
)
def test_embed_validates_inputs(resolver: FootprintResolver, overrides: dict[str, Any]) -> None:
    with pytest.raises(DevelopmentError):
        _embedded(resolver, **overrides)
