"""SOLUSDEV-341 (ADR-049): the pages of a design report, read back from the PDF. The fixture is what
the companion answered for a real KiCad 10 board (`bme280-qwiic`), drawings included."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import replace
from datetime import date
from io import BytesIO
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium  # type: ignore[import-untyped]
import pytest
from PIL import Image
from solus_api.agent.diagram.waveforms import Run
from solus_api.reports import drawings, layout
from solus_api.reports.drawings import DrawingError
from solus_api.reports.facts import (
    Board,
    BoardSize,
    Finding,
    PartRow,
    Placement,
    Report,
    RuleCheck,
    Schematic,
    StackLayer,
    TitleBlock,
)
from solus_api.reports.pictures import prepared
from solus_api.reports.sections import build_report
from solus_api.reports.sheets import width_of, wrap

FIXTURES = Path(__file__).parent / "fixtures" / "design_report"
ANSWERS: dict[str, Any] = json.loads((FIXTURES / "bme280.json").read_text())


def png(size: tuple[int, int] = (400, 300), box: tuple[int, int, int, int] = (50, 40, 250, 240)):  # type: ignore[no-untyped-def]
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    image.paste((20, 120, 60, 255), box)
    out = BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


@pytest.fixture
def report() -> Report:
    return Report(
        name="bme280-qwiic",
        made_on=date(2026, 12, 26),
        schematic=Schematic.model_validate(ANSWERS["schematic"]["facts"]),
        schematic_pdf=(FIXTURES / "schematic.pdf").read_bytes(),
        has_board=True,
        board=Board.model_validate(ANSWERS["board"]["facts"]),
        board_pdf=(FIXTURES / "board.pdf").read_bytes(),
        pictures={view: png() for view in ("isometric", "top", "bottom")},
        run=Run.model_validate(ANSWERS["simulation"]),
        erc=RuleCheck.model_validate(ANSWERS["erc"]),
        drc=RuleCheck.model_validate(ANSWERS["drc"]),
    )


def pages(report: Report) -> list[str]:
    data, count = build_report(report)
    document = pdfium.PdfDocument(data)
    texts = [" ".join(page.get_textpage().get_text_bounded().split()) for page in document]
    assert len(texts) == count
    return texts


def test_the_real_board_makes_eight_sheets_with_kicads_own_numbers(report: Report) -> None:
    cover, schematic, board, simulation, rules, parts, fabrication, assembly = pages(report)
    assert "2-layer board, 20 × 20 mm, 6 parts." in cover
    assert "Circuit simulation: 3 of 3 limits met Pass" in cover
    assert "Electrical rules (ERC): 0 errors 1 warning" in cover
    assert "Board rules (DRC): 0 errors 2 warnings" in cover
    assert "20.00 × 20.00 mm" in cover and "0.275 mm" in cover
    assert "BME280" in schematic and "SDA" in schematic  # KiCad's own drawing, still text
    assert "Bottom, seen from below" in board
    assert "SDA rise 279.7 ns at most 300 ns Pass" in simulation
    assert "LTspice" in simulation and "300 pF at SDA" in simulation
    assert "Silkscreen clearance" in rules and "What this report does not check" in rules
    assert "C1, C2 100n C_0603_1608Metric Not set Not set" in parts
    assert "4 of 4 items have no manufacturer part number." in parts
    assert "A 0.30 mm 5 Yes Vias" in fabrication and "B 1.00 mm 4 Yes Part pins" in fabrication
    assert "Surface finish Not set" in fabrication
    assert "U1 BME280 13.00 10.00 0° Top" in assembly
    assert all(f"{n} of 8" in text for n, text in enumerate(pages(report), 1))
    assert all("KiCad 10.0.1" in text and "2026-12-26" in text for text in pages(report))


def test_it_never_claims_a_standard_or_an_overall_verdict(report: Report) -> None:
    whole = " ".join(pages(report)).lower()
    assert "ipc" not in whole and "complian" not in whole and "approved" not in whole


def test_drill_marks_and_the_outline_share_one_place(report: Report) -> None:
    """The outline is KiCad's drawing and the marks are ours: both are measured on the page."""
    data, _ = build_report(report)
    image = pdfium.PdfDocument(data)[6].render(scale=4, grayscale=True).to_pil().convert("L")

    def dark(x: float, y: float) -> bool:
        box = (int(x * 4) - 4, int((612 - y) * 4) - 4, int(x * 4) + 4, int((612 - y) * 4) + 4)
        return image.crop(box).getextrema()[0] < 90

    # J1's first pin is 3 mm from the left edge and 15 mm up a 20 mm board.
    from solus_api.reports import sections

    window = sections._outline(report.board, 2383.92)  # type: ignore[arg-type]
    assert window is not None
    half = 0.5 * drawings.POINTS_PER_MM
    shown = (window[0] - half, window[1] - half, window[2] + half, window[3] + half)
    scale, x0, y0 = drawings.fit(shown, (62, 84, 358, 402))
    per_mm = scale * drawings.POINTS_PER_MM
    assert dark(x0 + 0.5 * per_mm, y0 + 10 * per_mm)  # the outline's left edge
    assert dark(x0 + 20.5 * per_mm, y0 + 10 * per_mm)  # and its right one
    assert dark(x0 + 3.5 * per_mm, y0 + 15.5 * per_mm)  # the pin's hole mark
    assert not dark(x0 + 7 * per_mm, y0 + 3 * per_mm)  # nothing is drawn there


def test_without_a_board_only_the_schematic_sheets_are_made(report: Report) -> None:
    texts = pages(
        replace(report, has_board=False, board=None, board_pdf=None, pictures={}, drc=None)
    )
    titles = ["Design report", "Schematic", "Circuit simulation", "Rule checks", "Parts list"]
    assert len(texts) == 5
    assert all(title in text for title, text in zip(titles, texts, strict=True))
    assert "Schematic only, 6 parts." in texts[0] and "DRC" not in texts[0]


def test_a_part_that_could_not_be_made_keeps_its_sheet_and_says_why(report: Report) -> None:
    why = {
        "simulation": "No bench.",
        "board": "No drawing.",
        "pictures": "No picture.",
        "drc": "D.",
    }
    broken = replace(
        report, run=None, board=None, board_pdf=None, pictures={}, drc=None, why=why,  # type: ignore[arg-type]
    )  # fmt: skip
    texts = pages(broken)
    assert len(texts) == 8
    assert "Circuit simulation Not run" in texts[0] and "Every net connected Not run" in texts[0]
    assert "No picture." in texts[2] and "No bench." in texts[3]
    assert "No drawing." in texts[6] and "No drawing." in texts[7]
    assert "Pass" not in texts[0]


@pytest.mark.parametrize(
    ("changes", "said"),
    [
        ({"errors": 2, "warnings": 1}, "2 errors"),
        ({"errors": 0, "warnings": 1}, "1 warning"),
        ({"checked": False, "errors": None}, "Not run"),
        ({"errors": 0, "warnings": 0, "unconnected": 3}, "3 open"),
        ({"errors": 0, "warnings": 0, "parity_violations": 1}, "1 difference"),
        ({"errors": 0, "warnings": 0, "schematic_parity_checked": False}, "Not run"),
    ],
)
def test_nothing_but_a_clean_check_reads_as_a_pass(
    report: Report, changes: dict[str, Any], said: str
) -> None:
    drc = RuleCheck.model_validate({**ANSWERS["drc"], **changes})
    cover = pages(replace(report, drc=drc))[0]
    rows = cover[cover.index("Board rules (DRC)") : cover.index("Size")]
    assert said in rows


def test_a_failed_or_unsimulated_limit_is_never_a_pass(report: Report) -> None:
    checks = [
        {"name": "a", "status": "fail", "unit": "V", "value": 2.0, "min": 3.0},
        {"name": "b", "status": "not_simulated", "unit": "V", "min": 3.0, "why": "no model of U9"},
    ]
    run = Run.model_validate({**ANSWERS["simulation"], "status": "fail", "checks": checks})
    texts = pages(replace(report, run=run))
    assert "0 of 2 limits met 1 not met" in texts[0]
    assert "a 2 V at least 3 V Not met" in texts[3] and "b: no model of U9" in texts[3]


def test_six_limits_and_their_conditions_stay_on_one_simulation_sheet(report: Report) -> None:
    assert report.run is not None
    checks = [
        check.model_copy(update={"name": f"{check.name} 30-70% design target {n}"})
        for n in (1, 2)
        for check in report.run.checks
    ]
    conditions = [f"Condition {n}" for n in range(6)]
    run = report.run.model_copy(update={"checks": checks, "conditions": conditions})
    texts = pages(replace(report, run=run))
    assert len(texts) == 8 and "Not simulated Temperature" in texts[3]


def test_design_text_is_drawn_as_text_and_never_as_markup(report: Report) -> None:
    hostile = '<a href="javascript:x">R1</a><img src="file:///etc/passwd"/>\x00\x1b[31m&amp; Ω µ'
    rows = (PartRow(references=hostile, quantity=1, value="%PDF-(\\) Tj", footprint="x" * 5000),)
    schematic = Schematic(title_block=TitleBlock(title=hostile, revision=hostile), parts=rows)
    data, _ = build_report(replace(report, name=hostile[:60], schematic=schematic))
    for secret in (b"/URI", b"/JavaScript", b"/JS", b"/Annot", b"/Launch", b"/EmbeddedFile"):
        assert secret not in data
    text = " ".join(pdfium.PdfDocument(data)[5].get_textpage().get_text_bounded().split())
    assert '<a href="javascript:x">' in text.replace(" ", "").replace("<ahref", "<a href")
    assert "%PDF-(\\) Tj" in text and "\x1b" not in text


def test_a_long_parts_list_continues_under_its_own_head(report: Report) -> None:
    rows = tuple(PartRow(references=f"R{n}", quantity=1, value="1k") for n in range(90))
    texts = pages(replace(report, schematic=Schematic(parts=rows)))
    lists = [text for text in texts if "Parts list" in text]
    assert len(lists) > 1 and all("Part number" in text for text in lists)
    assert "Parts list (continued)" in lists[1]
    assert all(any(f" R{n} " in text for text in lists) for n in range(90))


def test_parts_on_both_sides_get_a_drawing_each(report: Report) -> None:
    assert report.board is not None
    below = Placement(reference="C9", x_mm=105, y_mm=110, side="bottom")
    placements = (*(report.board.placements or ()), below)
    texts = pages(replace(report, board=report.board.model_copy(update={"placements": placements})))
    assert len(texts) == 9
    assert "Top side" in texts[7] and "C9 5.00 10.00" in texts[7]
    assert "Bottom side, seen from below" in texts[8]


def test_an_outline_without_a_known_corner_has_no_dimensions(report: Report) -> None:
    assert report.board is not None
    board = report.board.model_copy(update={"corner_mm": None, "size": BoardSize()})
    texts = pages(replace(report, board=board))
    assert "Size Not set" in texts[0] and "20.00" not in texts[6]
    assert "KiCad's own page origin, Y down" in texts[7]


def test_a_saved_layer_stack_is_stated(report: Report) -> None:
    assert report.board is not None and report.board.build is not None
    stack = (
        StackLayer(name="F.Mask", type="Top Solder Mask", color="Purple"),
        StackLayer(name="F.Cu", type="copper", thickness_mm=0.035),
        StackLayer(name="dielectric 1", type="core", thickness_mm=1.51, material="FR4"),
    )
    build = report.board.build.model_copy(update={"stackup": stack, "finish": "ENIG"})
    fabrication = pages(replace(report, board=report.board.model_copy(update={"build": build})))[6]
    assert "dielectric 1 core 1.51 mm FR4" in fabrication
    assert "Copper thickness 35 µm (outer)" in fabrication
    assert "Surface finish ENIG" in fabrication and "Solder mask colour Purple" in fabrication


def test_more_findings_than_listed_are_owned_up_to(report: Report) -> None:
    found = tuple(Finding(severity="warning", description=f"finding {n}") for n in range(120))
    drc = RuleCheck(
        checked=True, errors=0, warnings=400, unconnected=0, violations=found,
        violations_truncated=True,
    )  # fmt: skip
    whole = " ".join(pages(replace(report, drc=drc)))
    assert "finding 119" in whole and "KiCad found more than is listed here" in whole


def test_a_schematic_with_too_many_sheets_is_refused(
    report: Report, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(drawings, "MAX_SCHEMATIC_PAGES", 0)
    with pytest.raises(DrawingError, match="the schematic has 1 sheets"):
        build_report(report)


@pytest.mark.parametrize("data", [b"%PDF-1.7 nonsense", b"%PDF-"])
def test_an_unreadable_drawing_is_a_plain_refusal(report: Report, data: bytes) -> None:
    with pytest.raises(DrawingError):
        build_report(replace(report, schematic_pdf=data))


def test_words_wrap_and_a_word_wider_than_its_column_is_cut() -> None:
    lines = wrap("one " + "W" * 200 + " two", 60)
    assert "".join(lines).replace(" ", "") == "one" + "W" * 200 + "two"
    assert all(width_of(line) <= 60 for line in lines)


def test_a_picture_is_cut_to_the_board_and_made_smaller() -> None:
    with Image.open(BytesIO(prepared(png(), 100))) as image:
        assert image.size == (100, 100)


def test_a_report_too_large_shrinks_its_pictures_then_gives_up(
    report: Report, monkeypatch: pytest.MonkeyPatch
) -> None:
    tried: list[int] = []
    monkeypatch.setattr(layout, "prepared", lambda data, side: (tried.append(side), data)[1])
    monkeypatch.setattr(layout, "MAX_REPORT_BYTES", 10)
    with pytest.raises(DrawingError, match="larger than 8 MB"):
        layout.lay_out(report)
    assert sorted(set(tried), reverse=True) == [1600, 900, 500]


async def test_the_layout_runs_in_its_own_process_and_answers_the_same(report: Report) -> None:
    pdf, sheets = await layout.lay_out_isolated(report)
    assert sheets == 8 and len(pdfium.PdfDocument(pdf)) == 8


async def test_a_refusal_crosses_back_from_the_process(report: Report) -> None:
    with pytest.raises(DrawingError):
        await layout.lay_out_isolated(replace(report, schematic_pdf=b"%PDF-1.7 nonsense"))


async def test_a_stalled_layout_is_killed_and_the_app_keeps_running(
    report: Report, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(layout, "TIMEOUT_SECONDS", 0.05)
    started = time.monotonic()
    ticked = asyncio.create_task(asyncio.sleep(0.01))
    with pytest.raises(DrawingError, match="too complex or damaged"):
        await layout.lay_out_isolated(report)
    assert ticked.done() and time.monotonic() - started < 5


async def test_only_so_many_layouts_run_at_once_and_a_wait_has_an_end(
    report: Report, monkeypatch: pytest.MonkeyPatch
) -> None:
    running = most = 0
    hold = asyncio.Event()

    async def child(_: Report) -> tuple[bytes, int]:
        nonlocal running, most
        running += 1
        most = max(most, running)
        await hold.wait()
        running -= 1
        return b"%PDF-", 1

    monkeypatch.setattr(layout, "_in_child", child)
    monkeypatch.setattr(layout, "WAIT_SECONDS", 0.05)
    held = [asyncio.create_task(layout.lay_out_isolated(report)) for _ in range(2)]
    await asyncio.sleep(0.01)
    with pytest.raises(DrawingError, match="busy"):
        await layout.lay_out_isolated(report)
    hold.set()
    assert await asyncio.gather(*held) == [(b"%PDF-", 1)] * 2 and most == 2
    assert await layout.lay_out_isolated(report) == (b"%PDF-", 1)


def test_the_process_sees_no_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOLUS_ANTHROPIC_API_KEY", "not-a-real-key")
    monkeypatch.setenv("PYTHONPATH", "/x")
    assert set(layout._child_env()) <= {
        "PATH", "LANG", "LC_ALL", "PYTHONPATH", "VIRTUAL_ENV", "LD_LIBRARY_PATH",
    }  # fmt: skip
