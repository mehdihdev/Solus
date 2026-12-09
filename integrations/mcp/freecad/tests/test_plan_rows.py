"""SOLUSDEV-331 T2 - the plan renders to at most 40 human-readable preview rows with concrete
dimensions (ADR-046.2, `docs/api/freecad-development.md` section 6)."""

import pytest
from solus_contracts.design import models
from solus_contracts.design.rows import (
    Row,
    append_rows,
    clean_text,
    format_number,
    render_plan_rows,
)
from solus_contracts.design.validate import PlanValidationError, parse_plan

from .plan_samples import (
    Plan,
    camera_mount_plan,
    enclosure_plan,
    kitchen_sink_plan,
    so101_edit_plan,
)


def _texts(plan: Plan, *, exists: bool | None = False) -> list[str]:
    return [row.text for row in render_plan_rows(parse_plan(plan), document_exists=exists)]


# --- formatting --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (40.0, "40"),
        (2.5, "2.5"),
        (0.125, "0.125"),
        (3.2, "3.2"),
        (0.0, "0"),
        (-0.0, "0"),
        (-0.0001, "0"),
        (1999.9996, "2000"),
        (1 / 3, "0.333"),
        (-12.5, "-12.5"),
        (1e-9, "0"),
    ],
)
def test_format_number(value: float, text: str) -> None:
    assert format_number(value) == text


def test_clean_text_makes_a_single_bounded_line() -> None:
    assert clean_text("a\nb\r\nc\td", 50) == "a b c d"
    assert clean_text("  spaced   out  ", 50) == "spaced out"
    assert clean_text("x" * 100, 10) == "x" * 9 + "…"
    assert len(clean_text("x" * 100, 10)) == 10
    assert clean_text("ok", 10) == "ok"
    assert clean_text("a‮b​c﻿d e", 50) == "abcd e"
    assert clean_text('say "hi"', 50) == "say 'hi'"
    assert clean_text("", 5) == ""


# --- row structure -----------------------------------------------------------------


def test_rows_are_numbered_from_one_and_typed() -> None:
    rows = render_plan_rows(parse_plan(camera_mount_plan()), document_exists=False)
    assert [row.n for row in rows] == list(range(1, len(rows) + 1))
    assert rows[0].kind == "document" and rows[-1].kind == "save"
    assert {row.kind for row in rows[1:-1]} == {"op"}
    assert all(isinstance(row, Row) for row in rows)


def test_camera_mount_rows_are_exact() -> None:
    assert _texts(camera_mount_plan()) == [
        "New document WristMount",
        'Body "Camera mount"',
        "Sketch on XY plane (rectangle 40 x 30 mm at (0, 0)) then pad 5 mm",
        "Sketch on face (normal 0 0 1 near 20 15 5) (circle diameter 16 mm at (20, 15)) "
        "then pocket through all",
        "Hole diameter 3.2 mm through all at 2 positions on face (normal 0 0 1 near 5 5 5), "
        "counterbore diameter 6 mm depth 2 mm",
        "Fillet radius 2 mm on 1 edge",
        "Save to cad/camera_mount.FCStd",
    ]


def test_existing_document_and_unknown_state_wording() -> None:
    assert _texts(camera_mount_plan(), exists=True)[0] == "Edit document WristMount"
    assert _texts(camera_mount_plan(), exists=None)[0] == "Document WristMount"


def test_enclosure_rows_cover_import_place_chamfer() -> None:
    texts = _texts(enclosure_plan())
    assert texts[1] == 'Import cad/pcb.step as body "PCB"'
    assert texts[2] == 'Body "Box"'
    assert (
        texts[3]
        == "Sketch on XY plane offset -2 mm (rectangle 64 x 44 mm at (-2, -2)) then pad 20 mm"
    )
    assert texts[4] == (
        "Sketch on face (normal 0 0 1 near 30 20 18) (rectangle 60 x 40 mm at (0, 0)) "
        "then pocket 16 mm"
    )
    assert texts[5] == (
        'Place body "PCB" face (normal 0 0 -1 near 30 20 0) onto face (normal 0 0 1 near 30 20 2) '
        "of cavity, offset 0.5 mm, rotate 90 deg"
    )
    assert texts[6] == "Chamfer 1 mm on 1 edge"
    assert len(texts) == 7


def test_so101_edit_rows_save_in_place() -> None:
    texts = _texts(so101_edit_plan(), exists=True)
    assert texts == [
        "Edit document WristEdit",
        'Import cad/so101/wrist.step as body "Wrist"',
        "Sketch on face (normal 0 0 1 near 15 10 12) (slot 12 x 3.5 mm at (15, 10)) "
        "then pocket 4 mm",
        "Save in place",
    ]


def test_kitchen_sink_rows_show_every_dimension() -> None:
    rows = render_plan_rows(parse_plan(kitchen_sink_plan()), document_exists=True)
    joined = "\n".join(row.text for row in rows)
    for fragment in (
        "line (0, 0) to (10, 0)",
        "arc radius 5 mm center (10, 10) from 0 to 90 deg",
        "circle diameter 4 mm at (20, 5)",
        "rectangle 8 x 6 mm at (40, 0)",
        "slot 12 x 4 mm at (60, 5) angle 30 deg",
        "radius c1 = 2 mm",
        "diameter c2 = 4 mm",
        "length l1 = 10 mm",
        "distance_x c1.center to c2.center = 10 mm",
        "angle l1 to l2 = 90 deg",
        "9 geometric constraints",
        "then pad 12.5 mm symmetric taper 3 deg",
        "Pocket 2 mm symmetric",
        "Hole diameter 2 mm depth 6 mm at 1 position",
        "Fillet radius 0.5 mm on 1 edge",
        "Chamfer 0.25 mm on 1 edge",
        'Body "Second"',
        'Place body "Second"',
        "onto XY plane at 3 mm",
        "shift (1, 2, 3)",
        "Save to cad/sink.FCStd",
    ):
        assert fragment in joined, fragment


def test_a_sketch_followed_by_its_pad_is_one_row_and_a_lone_sketch_is_its_own() -> None:
    plan = parse_plan(kitchen_sink_plan())
    rows = render_plan_rows(plan, document_exists=True)
    sketch_rows = [row for row in rows if "Sketch on" in row.text]
    assert sketch_rows and "then pad" in "\n".join(r.text for r in rows)
    lone = camera_mount_plan()
    lone["ops"].insert(
        3,
        {
            "id": "extra",
            "op": "sketch",
            "body": "mount",
            "support": {"plane": "YZ"},
            "geometry": [{"type": "circle", "center": [1, 1], "radius": 1}],
        },
    )
    texts = _texts(lone)
    assert "Sketch on YZ plane (circle diameter 2 mm at (1, 1))" in texts


def test_existing_body_row_says_continue() -> None:
    plan = camera_mount_plan()
    plan["ops"][0]["existing"] = True
    assert _texts(plan)[1] == 'Continue body "Camera mount"'


def test_singular_and_plural() -> None:
    plan = camera_mount_plan()
    plan["ops"][5]["positions"] = [[5, 5, 5]]
    assert "at 1 position on face" in "\n".join(_texts(plan))
    plan = camera_mount_plan()
    plan["ops"][6]["edges"] = [{"near": [0, 0, i]} for i in range(4)]
    assert "Fillet radius 2 mm on 4 edges" in _texts(plan)


def test_labels_are_shown_quoted_and_truncated() -> None:
    plan = camera_mount_plan()
    plan["ops"][2]["label"] = "Base plate"
    plan["ops"][6]["label"] = "L" * 120
    texts = _texts(plan)
    assert texts[3].startswith('"Base plate": ') or texts[2].startswith('"Base plate": ')
    fillet = next(t for t in texts if "Fillet" in t)
    assert fillet.startswith('"' + "L" * 59 + '…": ')
    assert "L" * 61 not in fillet


def test_every_row_fits_the_row_limit() -> None:
    plan = camera_mount_plan()
    plan["ops"][0]["label"] = "z" * 120
    for text in _texts(plan):
        assert len(text) <= models.ROW_TEXT_MAX


def test_long_sketches_wrap_onto_continuation_rows_without_losing_anything() -> None:
    circles = [
        {"type": "circle", "id": f"c{i}", "center": [i * 3, 7.25], "radius": 1.125}
        for i in range(20)
    ]
    plan = {
        "schema_version": 1,
        "title": "t",
        "document": "D",
        "ops": [
            {"id": "b", "op": "body", "name": "B"},
            {
                "id": "s",
                "op": "sketch",
                "body": "b",
                "support": {"plane": "XY"},
                "geometry": circles,
            },
            {"id": "p", "op": "pad", "sketch": "s", "length_mm": 3},
        ],
    }
    rows = render_plan_rows(parse_plan(plan), document_exists=False)
    assert len(rows) > 4
    assert all(len(row.text) <= models.ROW_TEXT_MAX for row in rows)
    joined = "\n".join(row.text for row in rows)
    for i in range(20):
        assert f"at ({format_number(i * 3)}, 7.25)" in joined, i
    assert joined.count("diameter 2.25 mm") == 20
    assert rows[-1].text.endswith("then pad 3 mm")


def test_a_plan_that_cannot_be_reviewed_in_the_budget_fails_loudly() -> None:
    circles = [
        {"type": "circle", "id": f"c{i}", "center": [i, i], "radius": 1.5} for i in range(64)
    ]
    ops: list[dict[str, object]] = [{"id": "b", "op": "body", "name": "B"}]
    for index in range(4):
        ops.append(
            {
                "id": f"s{index}",
                "op": "sketch",
                "body": "b",
                "support": {"plane": "XY"},
                "geometry": circles,
            }
        )
    plan = {"schema_version": 1, "title": "t", "document": "D", "ops": ops}
    with pytest.raises(PlanValidationError) as raised:
        parse_plan(plan)
    assert raised.value.issues[0].code == "preview_too_large"


def test_budget_constants_leave_room_for_result_rows() -> None:
    assert models.MAX_PLAN_ROWS + models.RESULT_ROW_RESERVE == models.MAX_ROWS == 40


def test_a_plan_of_exactly_the_budget_is_accepted() -> None:
    ops: list[dict[str, object]] = [{"id": "b", "op": "body", "name": "B"}]
    ops += [
        {"id": f"f{i}", "op": "fillet", "body": "b", "edges": [{"near": [0, 0, i]}], "radius_mm": 1}
        for i in range(32)
    ]
    plan = {"schema_version": 1, "title": "t", "document": "D", "ops": ops}  # 1 + 1 + 32 = 34 rows
    rows = render_plan_rows(parse_plan(plan), document_exists=False)
    assert len(rows) == models.MAX_PLAN_ROWS
    ops.append(
        {"id": "f99", "op": "fillet", "body": "b", "edges": [{"near": [0, 0, 99]}], "radius_mm": 1}
    )
    with pytest.raises(PlanValidationError):
        parse_plan({"schema_version": 1, "title": "t", "document": "D", "ops": ops})


# --- appending result rows ----------------------------------------------------------


def test_append_rows_numbers_continues_and_enforces_forty() -> None:
    rows = render_plan_rows(parse_plan(camera_mount_plan()), document_exists=False)
    more = append_rows(
        rows,
        [
            ("result", "Bounding box 40 x 30 x 5 mm"),
            ("result", "Volume 5812.4 mm^3"),
            ("warning", "w"),
        ],
    )
    assert len(more) == len(rows) + 3
    assert [row.n for row in more] == list(range(1, len(more) + 1))
    assert more[-1] == Row(n=len(more), kind="warning", text="w")
    assert more[: len(rows)] == rows


def test_append_rows_refuses_to_exceed_forty() -> None:
    rows = tuple(Row(n=i + 1, kind="op", text="x") for i in range(38))
    with pytest.raises(PlanValidationError) as raised:
        append_rows(rows, [("result", "a"), ("result", "b"), ("result", "c")])
    assert raised.value.issues[0].code == "preview_too_large"


def test_append_rows_cleans_text() -> None:
    rows = append_rows((), [("result", "Interference:\nnone " + "x" * 300)])
    assert "\n" not in rows[0].text and len(rows[0].text) <= models.ROW_TEXT_MAX


def test_append_rows_rejects_an_unknown_kind() -> None:
    with pytest.raises(ValueError):
        append_rows((), [("exec", "x")])
