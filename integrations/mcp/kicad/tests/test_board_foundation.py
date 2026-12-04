"""Board documents: validated paths, unique identity, insertion and node replacement."""

from pathlib import Path

import pytest

from board_support import EMPTY_BOARD, board_with, footprint  # isort: skip
from solus.development.commit import commit_plan, read_board
from solus.development.models import DevelopmentError, board_path, design_path, fingerprint
from solus.development.plan import MutationPlan
from solus.development.structural import document

from solus.development.board_structural import (  # isort: skip
    board_document,
    insert_board_nodes,
    replace_board_nodes,
)


@pytest.mark.parametrize("path", ["a.kicad_pcb", "d/a.kicad_sch", "d/e/a.kicad_pcb"])
def test_design_path_accepts_sheets_and_boards(path: str) -> None:
    assert design_path(path) == path


@pytest.mark.parametrize(
    "path",
    [
        "../a.kicad_pcb",
        "/a.kicad_pcb",
        "a//b.kicad_pcb",
        "a\\b.kicad_pcb",
        "a.txt",
        "a:b.kicad_pcb",
    ],
)
def test_design_and_board_paths_refuse_escapes(path: str) -> None:
    for validator in (design_path, board_path):
        with pytest.raises(DevelopmentError):
            validator(path)


def test_board_path_refuses_a_schematic() -> None:
    with pytest.raises(DevelopmentError):
        board_path("a.kicad_sch")
    assert board_path("a.kicad_pcb") == "a.kicad_pcb"


def test_board_document_requires_a_board_head() -> None:
    assert board_document(EMPTY_BOARD)
    with pytest.raises(DevelopmentError):
        board_document(b'(kicad_sch (uuid "x"))')


def test_board_document_refuses_duplicate_uuids_and_references() -> None:
    twins = board_with(footprint("R1", "u1"), footprint("R2", "u1"))
    with pytest.raises(DevelopmentError) as raised:
        board_document(twins)
    assert raised.value.reason == "ambiguous_target"
    same_reference = board_with(footprint("R1", "u1"), footprint("R1", "u2"))
    with pytest.raises(DevelopmentError) as raised:
        board_document(same_reference)
    assert raised.value.reason == "ambiguous_target"


def test_schematic_document_still_refuses_a_board() -> None:
    with pytest.raises(DevelopmentError):
        document(EMPTY_BOARD)


def test_insertion_keeps_every_other_byte() -> None:
    addition = b'(gr_line (start 0 0) (end 1 0) (layer "Edge.Cuts") (uuid "e1"))'
    result = insert_board_nodes(EMPTY_BOARD, [addition])
    assert result.replace(b"\t" + addition + b"\n", b"") == EMPTY_BOARD


@pytest.mark.parametrize(
    "addition",
    [
        b") (evil)",
        b'(uuid "x")',
        b'(net "A")',
        b'(gr_line (layer "Edge.Cuts") (uuid "dup"))(gr_line)',
    ],
)
def test_insertion_refuses_malformed_or_disallowed_nodes(addition: bytes) -> None:
    with pytest.raises(DevelopmentError):
        insert_board_nodes(EMPTY_BOARD, [addition])


def test_insertion_refuses_a_uuid_already_on_the_board() -> None:
    original = board_with(footprint("R1", "u1"))
    with pytest.raises(DevelopmentError):
        insert_board_nodes(original, [b'(segment (uuid "u1-p1"))'])


def test_replacement_changes_only_the_named_node_span() -> None:
    original = board_with(footprint("R1", "u1"), footprint("R2", "u2"))
    replacement = footprint("R2", "u2", at="30 30").strip().encode()
    result = replace_board_nodes(original, {"u2": replacement})
    assert result != original
    assert b"(at 30 30)" in result
    head = original[
        : original.index(
            b'\t(footprint "Resistor_SMD:R_0603_1608Metric" (layer "F.Cu") (uuid "u2")'
        )
        + 1
    ]
    assert result.startswith(head)
    assert result.endswith(b"\n)\n")
    assert board_document(result)


def test_replacement_refuses_unknown_targets_and_wrong_heads() -> None:
    original = board_with(footprint("R1", "u1"))
    with pytest.raises(DevelopmentError):
        replace_board_nodes(original, {"missing": b'(footprint "L:X" (uuid "missing"))'})
    with pytest.raises(DevelopmentError):
        replace_board_nodes(original, {"u1": b'(segment (uuid "u1"))'})
    with pytest.raises(DevelopmentError):
        replace_board_nodes(original, {"u1": b'(footprint "L:X" (uuid "other"))'})
    with pytest.raises(DevelopmentError):
        replace_board_nodes(original, {})


def test_board_plan_labels_the_file_as_a_board_and_commits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(tmp_path))
    (tmp_path / "b.kicad_pcb").write_bytes(EMPTY_BOARD)
    proposed = insert_board_nodes(EMPTY_BOARD, [b'(gr_line (layer "Edge.Cuts") (uuid "e1"))'])
    plan = MutationPlan.build(
        "b.kicad_pcb",
        EMPTY_BOARD,
        proposed,
        {"operation": "t"},
        [{"label": "x", "before": None, "after": "y"}],
    )
    labels = [row["label"] for row in plan.preview()]
    assert "Board" in labels and "Schematic" not in labels
    assert commit_plan(tmp_path.resolve(), plan) == fingerprint(proposed)
    assert read_board(tmp_path.resolve(), "b.kicad_pcb") == proposed


def test_plan_refuses_a_proposal_of_the_wrong_document_kind() -> None:
    with pytest.raises(DevelopmentError):
        MutationPlan.build("b.kicad_pcb", EMPTY_BOARD, b'(kicad_sch (uuid "x"))', {}, [])


def test_board_editor_lock_blocks_a_plain_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(tmp_path))
    (tmp_path / "b.kicad_pcb").write_bytes(EMPTY_BOARD)
    (tmp_path / "~b.kicad_pcb.lck").write_text("me")
    proposed = insert_board_nodes(EMPTY_BOARD, [b'(gr_line (layer "Edge.Cuts") (uuid "e1"))'])
    plan = MutationPlan.build("b.kicad_pcb", EMPTY_BOARD, proposed, {}, [])
    with pytest.raises(DevelopmentError) as raised:
        commit_plan(tmp_path.resolve(), plan)
    assert raised.value.reason == "open_in_editor"
