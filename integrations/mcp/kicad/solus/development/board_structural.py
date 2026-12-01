"""Board (.kicad_pcb) structural edits: insertion and named-node replacement, byte-verified.

Existing byte spans are never reserialized. Insertion appends whole top-level nodes before the
root's closing parenthesis; replacement swaps exactly the named top-level node spans. Both verify
that undoing the edit recovers every original byte.
"""

from collections.abc import Mapping, Sequence

from solus.development.models import MAX_SCHEMATIC_BYTES, DevelopmentError
from solus.development.structural import children, head, value
from solus.write.sexpr import Node, SExprSyntaxError, parse

#: Top-level board nodes the tools may add or replace.
EDITABLE_HEADS = frozenset(
    {"footprint", "gr_line", "gr_rect", "gr_arc", "gr_circle", "gr_poly", "segment", "via", "zone"}
)
_PLACEHOLDER_REFERENCE = "REF**"
_MAX_REPLACEMENTS = 64
_MAX_INSERTIONS = 1024


#: The first board format this tool accepts: 20260206, the version KiCad 10.0.1 writes. It is the
#: only KiCad 10 version observed; it is also the format that names nets inline, `(net "GND")`,
#: where older boards carry a net table and `(net 1 "GND")`. Nothing earlier is read or written.
MIN_BOARD_VERSION = 20260206


def require_current_format(data: bytes) -> Node:
    """The parsed board, refused with a stable reason unless it is in KiCad 10's format."""
    root = board_document(data)
    versions = children(root, "version")
    try:
        version = int(value(versions[0])) if len(versions) == 1 else 0
    except ValueError:
        version = 0
    if version < MIN_BOARD_VERSION:
        raise DevelopmentError("unsupported_board_version")
    return root


def footprint_reference(footprint: Node) -> str | None:
    """The KiCad 10 Reference property, or the legacy `(fp_text reference ...)`."""
    for prop in children(footprint, "property"):
        if value(prop) == "Reference":
            return value(prop, 2)
    for text in children(footprint, "fp_text"):
        if value(text) == "reference":
            return value(text, 2)
    return None


def direct_uuid(node: Node) -> str | None:
    found = children(node, "uuid")
    return value(found[0]) if len(found) == 1 else None


def board_document(data: bytes) -> Node:
    if len(data) > MAX_SCHEMATIC_BYTES:
        raise DevelopmentError("file_too_large")
    try:
        root = parse(data)
    except (SExprSyntaxError, UnicodeError) as exc:
        raise DevelopmentError("guard_failed") from exc
    if head(root) != "kicad_pcb":
        raise DevelopmentError("guard_failed")
    _unique_uuids(root)
    _unique_references(root)
    return root


def _unique_uuids(root: Node) -> None:
    seen: set[str] = set()
    stack = [root]
    while stack:
        node = stack.pop()
        if head(node) == "uuid":
            identity = value(node)
            if not identity or identity in seen:
                raise DevelopmentError("ambiguous_target")
            seen.add(identity)
        stack.extend(node.children)


def _unique_references(root: Node) -> None:
    references: set[str] = set()
    for footprint in children(root, "footprint"):
        reference = footprint_reference(footprint)
        if reference is None or not reference:
            raise DevelopmentError("ambiguous_target")
        if reference == _PLACEHOLDER_REFERENCE:
            continue
        if reference in references:
            raise DevelopmentError("ambiguous_target")
        references.add(reference)


def _single_node(data: bytes) -> Node:
    try:
        node = parse(data)
    except (SExprSyntaxError, UnicodeError) as exc:
        raise DevelopmentError("guard_failed") from exc
    if head(node) not in EDITABLE_HEADS:
        raise DevelopmentError("guard_failed")
    return node


def insert_board_nodes(original: bytes, additions: Sequence[bytes]) -> bytes:
    root = board_document(original)
    if not additions or len(additions) > _MAX_INSERTIONS:
        raise DevelopmentError("guard_failed")
    heads = [head(_single_node(addition)) for addition in additions]
    glued = original[root.end - 2 : root.end - 1] == b"\n"
    block = b"".join(b"\t" + item + b"\n" for item in additions)
    block = block if glued else b"\n" + block
    offset = root.end - 1
    result = original[:offset] + block + original[offset:]
    after = board_document(result)
    if result[:offset] != original[:offset] or result[offset + len(block) :] != original[offset:]:
        raise DevelopmentError("guard_failed")
    appended = after.children[len(root.children) :]
    if (
        len(after.children) != len(root.children) + len(additions)
        or [head(node) for node in appended] != heads
    ):
        raise DevelopmentError("guard_failed")
    return result


def replace_board_nodes(original: bytes, replacements: Mapping[str, bytes]) -> bytes:
    """Swap each top-level node whose own uuid is a key; nothing else changes."""
    root = board_document(original)
    if not replacements or len(replacements) > _MAX_REPLACEMENTS:
        raise DevelopmentError("guard_failed")
    spans: list[tuple[int, int, bytes]] = []
    for identity, new in replacements.items():
        targets = [n for n in root.children if direct_uuid(n) == identity]
        if len(targets) != 1 or head(targets[0]) not in EDITABLE_HEADS:
            raise DevelopmentError("ambiguous_target")
        node = _single_node(new)
        if head(node) != head(targets[0]) or direct_uuid(node) != identity:
            raise DevelopmentError("guard_failed")
        spans.append((targets[0].start, targets[0].end, new))
    spans.sort()
    result = original
    for start, end, new in reversed(spans):
        result = result[:start] + new + result[end:]
    board_document(result)
    _verify_replacements(original, result, spans)
    return result


def _verify_replacements(
    original: bytes, result: bytes, spans: list[tuple[int, int, bytes]]
) -> None:
    # Putting each original span back (last first) must recover every original byte.
    positions, shift = [], 0
    for start, end, new in spans:
        positions.append(start + shift)
        shift += len(new) - (end - start)
    recovered = result
    for (start, end, new), at in reversed(list(zip(spans, positions, strict=True))):
        if recovered[at : at + len(new)] != new:
            raise DevelopmentError("guard_failed")
        recovered = recovered[:at] + original[start:end] + recovered[at + len(new) :]
    if recovered != original:
        raise DevelopmentError("guard_failed")
