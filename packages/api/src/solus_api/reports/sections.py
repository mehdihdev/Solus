"""The report's eight sections (docs/api/kicad-development.md, "Design report"). Facts only: a
missing value reads "Not set", a section that could not be made says why, a warning is never shown
as a pass, and there is no overall verdict."""

from __future__ import annotations

from collections.abc import Callable
from string import ascii_uppercase
from typing import Any, Final

from solus_api.agent.diagram.waveforms import Check, quantity, wanted
from solus_api.reports.chart import draw_waveforms
from solus_api.reports.drawings import (
    POINTS_PER_MM,
    board_windows,
    fit,
    schematic_windows,
    with_drawings,
)
from solus_api.reports.facts import Board, HoleTool, Report, RuleCheck
from solus_api.reports.sheets import (
    BAD,
    BOTTOM,
    GOOD,
    INK,
    LEFT,
    MONO,
    MUTED,
    NOT_SET,
    RIGHT,
    TOP,
    WARN,
    Cell,
    Column,
    Flow,
    Paper,
    Place,
    Sheet,
    Step,
    line_step,
    picture_step,
    printed,
    text_step,
)

REVIEW, MANUFACTURING = "Part A · Design review", "Part B · Manufacturing"
FRONT, BACK, OUTLINE = 0, 1, 2  # the board drawing's pages
#: Two columns: a drawing on the left, tables on the right.
_SPLIT, _GUTTER = 398.0, 26.0
_SIDE_X, _SIDE_WIDTH = LEFT + _SPLIT + _GUTTER, RIGHT - LEFT - _SPLIT - _GUTTER
#: What a heading takes, and the most room the words under the curves may take from them.
_HEADING, _MOST_BELOW = 30.0, 110.0
_REFERENCES_A_ROW: Final = 60
_MARKED_HOLES: Final = 150  # above this a letter at every hole hides the holes
NOT_CHECKED: Final = (
    "Heat, radio emissions, mechanical fit, part availability and price. A clean rule check covers "
    "the rules set in this KiCad project, not a manufacturer's own limits."
)


def _mm(value: float | None, digits: int = 2) -> Cell:
    if value is None:
        return Cell(NOT_SET, WARN)
    shown = f"{value:.{digits}f}" if round(value, digits) == value else f"{value:.3f}"
    return Cell(f"{shown} mm")


def _stated(value: object) -> Cell:
    return Cell(str(value)) if value not in (None, "") else Cell(NOT_SET, WARN)


def _sentence(words: str) -> str:
    return words[:1].upper() + words[1:]


def _count(number: int, one: str) -> str:
    return f"{number} {one}" if number == 1 else f"{number} {one}s"


_PASS: Final = Cell("Pass", GOOD, True, "pass")


def _fail(words: str) -> Cell:
    return Cell(words, BAD, True, "fail")


def _warn(words: str) -> Cell:
    return Cell(words, WARN, True, "warn")


# --- cover ------------------------------------------------------------------------------------


def _simulation_row(report: Report) -> tuple[Cell | str, Cell]:
    run = report.run
    if run is None or not run.checks:
        return "Circuit simulation", _warn("Not run")
    states = [check.status for check in run.checks]
    met, failed = states.count("pass"), states.count("fail")
    left = len(states) - met - failed
    name = f"Circuit simulation: {met} of {len(states)} limits met"
    if failed:
        return name, _fail(f"{failed} not met")
    return name, _warn(f"{left} not simulated") if left else _PASS


def _rules_row(name: str, check: RuleCheck | None) -> tuple[Cell | str, Cell]:
    if check is None or not check.checked or check.errors is None or check.warnings is None:
        return name, _warn("Not run")
    if check.errors:
        return name, _fail(_count(check.errors, "error"))
    if check.warnings:
        return f"{name}: 0 errors", _warn(_count(check.warnings, "warning"))
    return name, _PASS


def _drc_rows(drc: RuleCheck | None) -> list[tuple[Cell | str, Cell]]:
    ran = drc is not None and drc.checked
    parity = drc.parity_violations if drc and ran and drc.schematic_parity_checked else None
    loose = drc.unconnected if drc and ran else None
    return [
        _rules_row("Board rules (DRC)", drc),
        (
            "Board matches schematic",
            _warn("Not run")
            if parity is None
            else _fail(_count(parity, "difference"))
            if parity
            else _PASS,
        ),
        (
            "Every net connected",
            _warn("Not run") if loose is None else _fail(f"{loose} open") if loose else _PASS,
        ),
    ]


def _summary(report: Report) -> str:
    parts = sum(row.quantity or 0 for row in report.schematic.parts or ())
    counted = _count(parts, "part") if parts else "parts not counted"
    board = report.board
    if board is None:
        return f"Schematic only, {counted}."
    layers = board.build.copper_layers if board.build else 0
    size = board.size
    dims = (
        f"{size.width_mm:g} × {size.height_mm:g} mm, "
        if size.width_mm is not None and size.height_mm is not None
        else ""
    )
    return f"{f'{layers}-layer board' if layers else 'Board'}, {dims}{counted}."


def _cover(paper: Paper, report: Report) -> None:
    sheet = paper.open(1, REVIEW, "Design report")
    isometric = report.pictures.get("isometric")
    if isometric:
        sheet.steps.append(picture_step(isometric, LEFT, BOTTOM + 10, _SPLIT, TOP - BOTTOM - 10))
        flow = Flow(paper, sheet, _SIDE_X, _SIDE_WIDTH, TOP + 8)
    else:
        flow = Flow(paper, sheet)
    block = report.schematic.title_block
    flow.words(report.name, size=19, font="SolusSans-SemiBold")
    if block and block.title and block.title != report.name:
        flow.words(block.title, size=10.5)
    flow.words(_summary(report), size=10.5, color=MUTED)
    flow.space(6)
    rows = [_simulation_row(report), _rules_row("Electrical rules (ERC)", report.erc)]
    if report.has_board:
        rows += _drc_rows(report.drc)
    flow.table((Column("Check", 0.68), Column("Result", 0.32)), rows)
    if report.board:
        flow.pairs(_board_facts(report.board))
    elif report.has_board:
        flow.words(_reason(report, "board"), color=WARN)
    if not isometric and report.has_board:
        flow.words(_reason(report, "pictures"), color=WARN)
    if report.missing:
        flow.words(f"KiCad did not deliver: {', '.join(report.missing)}.", color=WARN)


def _board_facts(board: Board) -> list[tuple[str, Cell | str]]:
    size = board.size
    whole = (
        Cell(f"{size.width_mm:.2f} × {size.height_mm:.2f} mm")
        if size.width_mm is not None and size.height_mm is not None
        else Cell(NOT_SET, WARN)
    )
    layers = board.build.copper_layers if board.build else None
    return [
        ("Size", whole),
        ("Thickness", _mm(size.thickness_mm)),
        ("Copper layers", _stated(layers or None)),
        ("Narrowest track", _mm(size.narrowest_track_mm)),
        ("Smallest track clearance", _mm(size.smallest_clearance_mm)),
        ("Smallest drill", _mm(size.smallest_drill_mm)),
    ]


def _reason(report: Report, section: Any) -> str:
    return report.why.get(section) or "This part of the report could not be made."


# --- part A -----------------------------------------------------------------------------------


def _schematic(paper: Paper, report: Report) -> None:
    windows = schematic_windows(report.schematic_pdf)
    for number, window in enumerate(windows):
        title = "Schematic" if len(windows) == 1 else f"Schematic, sheet {number + 1}"
        sheet = paper.open(2, REVIEW, title)
        if window is None:
            Flow(paper, sheet).words("This sheet is empty.", color=MUTED)
            continue
        box = (LEFT, BOTTOM, RIGHT - LEFT, TOP - BOTTOM)
        sheet.places.append(Place("schematic", number, window, box))


def _pictures(paper: Paper, report: Report) -> None:
    sheet = paper.open(3, REVIEW, "Board")
    if not report.pictures:
        Flow(paper, sheet).words(_reason(report, "pictures"), color=WARN)
        return
    width = (RIGHT - LEFT - _GUTTER) / 2
    for i, (view, caption) in enumerate((("top", "Top"), ("bottom", "Bottom, seen from below"))):
        x = LEFT + i * (width + _GUTTER)
        png = report.pictures.get(view)
        if png:
            box = (x, BOTTOM + 26, width, TOP - BOTTOM - 30)
            sheet.steps.append(picture_step(png, *box))
        words = caption if png else f"{caption}: KiCad could not draw it"
        sheet.steps.append(
            text_step(
                x + width / 2, BOTTOM + 8, words, font=MONO, size=8, color=MUTED, align="middle"
            )
        )


def _limit(check: Check) -> list[Cell | str]:
    result = {"pass": _PASS, "fail": _fail("Not met")}.get(check.status, _warn("Not simulated"))
    value = Cell("–", MUTED) if check.value is None else quantity(check.value, check.unit)
    return [check.name, value, wanted(check).removeprefix("wanted "), result]


def _simulation(paper: Paper, report: Report) -> None:
    sheet = paper.open(4, REVIEW, "Circuit simulation")
    run = report.run
    if run is None:
        Flow(paper, sheet).words(_reason(report, "simulation"), color=WARN)
        return
    drawable = run.trace is not None and run.trace.to_s > run.trace.from_s
    left_out = [(f"No model, so left out: {part.reference}.", WARN) for part in run.not_simulated]
    if run.leaves_out:
        left_out.append((f"{_sentence(run.leaves_out)}.", MUTED))
    # A short list goes under the curves; the tables beside them often need their whole column.
    needed = _HEADING + sum(Flow.height(words, _SPLIT) for words, _ in left_out)
    below = drawable and bool(left_out) and needed <= _MOST_BELOW
    if drawable:
        draw_waveforms(sheet, run, LEFT, _SPLIT, TOP, BOTTOM + 6 + (needed if below else 0))
    if below:
        _not_simulated(Flow(paper, sheet, LEFT, _SPLIT, BOTTOM + needed), left_out)
    flow = Flow(paper, sheet, _SIDE_X, _SIDE_WIDTH) if drawable else Flow(paper, sheet)
    columns = (
        Column("Limit", 0.27), Column("Measured", 0.2), Column("Wanted", 0.27), Column("", 0.26),
    )  # fmt: skip
    flow.table(columns, [_limit(check) for check in run.checks])
    for check in run.checks:
        if check.why and check.status != "pass":
            flow.words(f"{check.name}: {check.why}", color=WARN)
    flow.heading("How it was run")
    flow.pairs([("Simulator", run.engine_name), ("Covers", _sentence(run.scope))])
    if run.conditions:
        flow.heading("What it assumes")
        flow.table((Column("", 1.0),), [(_sentence(line),) for line in run.conditions])
    if left_out and not below:
        _not_simulated(flow, left_out)


def _not_simulated(flow: Flow, left_out: list[tuple[str, str]]) -> None:
    flow.heading("Not simulated", keep=10)
    for words, color in left_out:
        flow.words(words, color=color)


def _findings(label: str, check: RuleCheck | None) -> list[list[Cell | str]]:
    colors = {"error": BAD, "warning": WARN}
    return [
        [
            label,
            Cell(found.severity.capitalize(), colors.get(found.severity, INK)),
            found.description,
            "; ".join(item.description for item in found.items if item.description),
        ]
        for found in (check.violations if check else ())
    ]


def _rules(paper: Paper, report: Report) -> None:
    flow = Flow(paper, paper.open(5, REVIEW, "Rule checks"))
    erc, drc = report.erc, report.drc
    ran = [(name, check) for name, check in (("ERC", erc), ("DRC", drc)) if check and check.checked]
    numbers = []
    for name, check in ran:
        numbers += [(f"{name} errors", check.errors), (f"{name} warnings", check.warnings)]
    if drc and drc.checked:
        numbers.append(("Unconnected nets", drc.unconnected))
        parity = drc.parity_violations if drc.schematic_parity_checked else None
        numbers.append(("Schematic differences", parity))
    if numbers:
        share = 1 / len(numbers)
        flow.table(
            [Column(name, share) for name, _ in numbers],
            [[_stated(value) if value is not None else _warn("Not run") for _, value in numbers]],
        )
    if not (erc and erc.checked):
        flow.words(f"Electrical rules (ERC) not run. {_reason(report, 'erc')}", color=WARN)
    if report.has_board and not (drc and drc.checked):
        flow.words(f"Board rules (DRC) not run. {_reason(report, 'drc')}", color=WARN)
    rows = _findings("ERC", erc) + _findings("DRC", drc)
    flow.space(6)
    _found(flow, rows, [check for _, check in ran])
    _switched_off(flow, ran)
    flow.heading("What this report does not check")
    flow.words(NOT_CHECKED)


def _found(flow: Flow, rows: list[list[Cell | str]], ran: list[RuleCheck]) -> None:
    """The findings. No rows reads as clean only when nothing was counted or left out."""
    counted = sum(
        count or 0
        for check in ran
        for count in (check.errors, check.warnings, check.unconnected, check.parity_violations)
    )
    cut = any(check.violations_truncated for check in ran)
    if rows:
        columns = (
            Column("Check", 0.07), Column("Severity", 0.09), Column("What KiCad found", 0.42),
            Column("Where", 0.42),
        )  # fmt: skip
        flow.table(columns, rows)
    elif ran and not counted and not cut:
        flow.words("KiCad found nothing to report.")
    if cut or (counted and not rows):
        flow.words("KiCad found more than is listed here; the counts are complete.", color=WARN)


def _switched_off(flow: Flow, ran: list[tuple[str, RuleCheck]]) -> None:
    off = [(name, [item.description for item in check.ignored_checks]) for name, check in ran]
    if any(rules for _, rules in off):
        flow.heading("Switched off in this KiCad project")
    for name, rules in off:
        if rules:
            flow.words(f"{name}: {'; '.join(rules)}.")


def _incomplete(flow: Flow, report: Report, name: str) -> None:
    """Said on the sheet itself: a table that was cut must not read as the whole."""
    if f"the rest of the {name}" in report.missing:
        flow.words(f"Incomplete: the {name} went past what a report takes.", color=BAD)


# --- part B -----------------------------------------------------------------------------------


def _parts(paper: Paper, report: Report) -> None:
    flow = Flow(paper, paper.open(6, MANUFACTURING, "Parts list"))
    parts = report.schematic.parts
    if not parts:
        words = "KiCad's parts list could not be read." if parts is None else "No parts."
        flow.words(words, color=WARN)
        return
    columns = (
        Column("Item", 0.05), Column("Qty", 0.05), Column("References", 0.17),
        Column("Value", 0.15), Column("Footprint", 0.32),
        Column("Manufacturer", 0.12), Column("Part number", 0.14),
    )  # fmt: skip
    _incomplete(flow, report, "parts list")
    rows: list[list[Cell | str]] = []
    for number, part in enumerate(parts, 1):
        value = part.value or ""
        references = part.references.split(", ")
        shown = [
            ", ".join(references[i : i + _REFERENCES_A_ROW])
            for i in range(0, len(references), _REFERENCES_A_ROW)
        ]
        rows.append(
            [
                str(number),
                _stated(part.quantity),
                shown[0],
                Cell(f"{value} (not fitted)".strip(), WARN) if part.not_fitted else _stated(value),
                _stated((part.footprint or "").rpartition(":")[2]),
                _stated(part.manufacturer),
                _stated(part.part_number),
            ]
        )
        # A row cannot be taller than a sheet: more references go on in rows of their own.
        rows += [["", "", more, "", "", "", ""] for more in shown[1:]]
    flow.table(columns, rows)
    unnumbered = sum(not part.part_number and not part.not_fitted for part in parts)
    if unnumbered:
        have = "item has" if len(parts) == 1 else "items have"
        flow.words(
            f"{unnumbered} of {len(parts)} {have} no manufacturer part number. Add them in KiCad "
            "before ordering assembly."
        )


type Window = tuple[float, float, float, float]


def _outline(board: Board, page_height: float) -> Window | None:
    """The outline on the drawing's page, when its corner and size are known."""
    corner, size = board.corner_mm, board.size
    if corner is None or size.width_mm is None or size.height_mm is None:
        return None
    left, bottom = corner[0] * POINTS_PER_MM, page_height - corner[1] * POINTS_PER_MM
    return (
        left,
        bottom,
        left + size.width_mm * POINTS_PER_MM,
        bottom + size.height_mm * POINTS_PER_MM,
    )


def _arrow(x: float, y: float, dx: float, dy: float) -> Step:
    """An arrowhead at a dimension line's end, pointing along (dx, dy)."""

    def draw(canvas: Any) -> None:
        path = canvas.beginPath()
        path.moveTo(x, y)
        path.lineTo(x - 7 * dx + 2 * dy, y - 7 * dy + 2 * dx)
        path.lineTo(x - 7 * dx - 2 * dy, y - 7 * dy - 2 * dx)
        path.close()
        canvas.setFillGray(0.1)
        canvas.drawPath(path, stroke=0, fill=1)

    return draw


def _dimensions(box: Window, board: Board) -> list[Step]:
    """The overall width above the outline and its height at its left, in millimetres."""
    left, bottom, right, top = box
    wide, high = f"{board.size.width_mm:.2f}", f"{board.size.height_mm:.2f}"
    y, x = top + 16, left - 16

    def upright(canvas: Any) -> None:
        canvas.saveState()
        canvas.translate(x - 4, (bottom + top) / 2)
        canvas.rotate(90)
        text_step(0, 0, high, align="middle")(canvas)
        canvas.restoreState()

    return [
        *(line_step(at, top + 3, at, y + 5, width=0.5) for at in (left, right)),
        *(line_step(x - 5, at, left - 3, at, width=0.5) for at in (bottom, top)),
        line_step(left, y, right, y, width=0.5),
        line_step(x, bottom, x, top, width=0.5),
        _arrow(left, y, -1, 0), _arrow(right, y, 1, 0),
        _arrow(x, bottom, 0, -1), _arrow(x, top, 0, 1),
        text_step((left + right) / 2, y + 4, wide, align="middle"),
        upright,
    ]  # fmt: skip


def _letter(index: int) -> str:
    return (
        ascii_uppercase[index] if index < 26 else f"{_letter(index // 26 - 1)}{_letter(index % 26)}"
    )


def _hole_marks(
    holes: tuple[HoleTool, ...], at: Callable[[float, float], tuple[float, float]], scale: float
) -> list[Step]:
    lettered = sum(len(tool.hits) for tool in holes) <= _MARKED_HOLES
    steps: list[Step] = []
    for index, tool in enumerate(holes):
        radius = max(tool.diameter_mm * POINTS_PER_MM * scale / 2, 0.6)
        reach = radius + 2.5
        for hit in tool.hits:
            ends = [at(hit[i], hit[i + 1]) for i in range(0, len(hit) - 1, 2)]
            for x, y in ends:
                steps += [_ring(x, y, radius)]
                steps += [line_step(x - reach, y, x + reach, y, width=0.4)]
                steps += [line_step(x, y - reach, x, y + reach, width=0.4)]
            if len(ends) > 1:
                steps.append(line_step(*ends[0], *ends[1], width=0.4))
            if lettered and ends:
                x, y = ends[0]
                steps.append(
                    text_step(x + radius + 1.5, y + radius + 1.5, _letter(index), size=6.5)
                )
    return steps


def _ring(x: float, y: float, radius: float) -> Step:
    def draw(canvas: Any) -> None:
        canvas.setStrokeGray(0.1)
        canvas.setLineWidth(0.7)
        canvas.circle(x, y, radius, stroke=1, fill=0)

    return draw


def _fabrication(paper: Paper, report: Report, board: Board, windows: Any) -> None:
    sheet = paper.open(7, MANUFACTURING, "Fabrication drawing")
    (pages, page_height) = windows
    exact = _outline(board, page_height)
    window = exact or pages[OUTLINE]
    if window is None:
        Flow(paper, sheet, LEFT, _SPLIT).words("This board has no outline.", color=WARN)
    else:
        box = (LEFT + 26, BOTTOM + 6, _SPLIT - 40, TOP - BOTTOM - 36)
        # Half a millimetre of margin, so the outline's own line is not cut in half.
        half = 0.5 * POINTS_PER_MM
        shown = (window[0] - half, window[1] - half, window[2] + half, window[3] + half)
        sheet.places.append(Place("board", OUTLINE, shown, box))
        scale, x0, y0 = fit(shown, box)

        def at(x_mm: float, y_mm: float) -> tuple[float, float]:
            x, y = x_mm * POINTS_PER_MM, page_height - y_mm * POINTS_PER_MM
            return x0 + scale * (x - shown[0]), y0 + scale * (y - shown[1])

        sheet.steps += _hole_marks(board.holes or (), at, scale)
        if exact:
            inset = scale * half
            edge = (
                x0 + inset, y0 + inset,
                x0 + scale * (shown[2] - shown[0]) - inset,
                y0 + scale * (shown[3] - shown[1]) - inset,
            )  # fmt: skip
            sheet.steps += _dimensions(edge, board)
    _fabrication_tables(Flow(paper, sheet, _SIDE_X, _SIDE_WIDTH, TOP + 10), report, board)


def _fabrication_tables(flow: Flow, report: Report, board: Board) -> None:
    flow.heading("Drill table")
    _incomplete(flow, report, "drill table")
    if board.holes is None:
        flow.words("KiCad's drill file could not be read.", color=WARN)
    elif not board.holes:
        flow.words("No holes.")
    else:
        columns = (
            Column("Mark", 0.15), Column("Hole", 0.25), Column("Count", 0.18),
            Column("Plated", 0.2), Column("Used for", 0.22),
        )  # fmt: skip
        plated = {True: "Yes", False: "No"}
        uses = {"via": "Vias", "part": "Part pins"}
        rows: list[list[Cell | str]] = [
            [
                _letter(index),
                _mm(tool.diameter_mm),
                str(len(tool.hits)),
                plated.get(tool.plated, "–") if tool.plated is not None else "–",
                uses.get(tool.used_for or "", "Other"),
            ]
            for index, tool in enumerate(board.holes)
        ]
        flow.table(columns, rows)
    build = board.build
    flow.heading("Layer stack")
    if build and build.stackup:
        layer_columns = (
            Column("Layer", 0.34), Column("Type", 0.3), Column("Thickness", 0.18),
            Column("Material", 0.18),
        )  # fmt: skip
        blank = Cell("–", MUTED)
        flow.table(
            layer_columns,
            [
                [
                    layer.name or blank,
                    layer.type or blank,
                    f"{layer.thickness_mm:g} mm" if layer.thickness_mm else blank,
                    layer.material or blank,
                ]
                for layer in build.stackup
            ],
        )
    else:
        flow.words("Not set: no layer stack is saved in this board.", color=WARN)
    flow.heading("Notes", 60)
    copper = [y.thickness_mm for y in build.stackup if y.type == "copper"] if build else []
    outer = f"{copper[0] * 1000:g} µm (outer)" if copper and copper[0] else None
    colors = {y.type: y.color for y in build.stackup if y.color} if build else {}
    flow.pairs(
        [
            ("Finished thickness", _mm(board.size.thickness_mm)),
            ("Copper layers", _stated((build.copper_layers or None) if build else None)),
            ("Copper thickness", _stated(outer)),
            ("Surface finish", _stated(build.finish if build else None)),
            ("Solder mask colour", _stated(colors.get("Top Solder Mask"))),
            ("Legend colour", _stated(colors.get("Top Silk Screen"))),
        ]
    )
    flow.words(
        "This drawing describes the board. Build it from the Gerber and drill files.", color=MUTED
    )


def _assembly(paper: Paper, report: Report, board: Board, windows: Any) -> None:
    placed = board.placements
    rows = sorted(placed or (), key=lambda part: part.reference or "")
    sides = [side for side in ("top", "bottom") if any(part.side == side for part in rows)]
    first = _assembly_sheet(paper, windows[0], "bottom" if sides == ["bottom"] else "top")
    if len(sides) == 2:
        _assembly_sheet(paper, windows[0], "bottom")
    flow = Flow(paper, first, _SIDE_X, _SIDE_WIDTH)
    if placed is None:
        flow.words("KiCad's part positions could not be read.", color=WARN)
        return
    _incomplete(flow, report, "part positions")
    corner = board.corner_mm
    columns = (
        Column("Ref", 0.14), Column("Value", 0.32), Column("X", 0.14), Column("Y", 0.14),
        Column("Turn", 0.12), Column("Side", 0.14),
    )  # fmt: skip
    flow.table(
        columns,
        [
            [
                _stated(part.reference),
                part.value or "",
                f"{part.x_mm - corner[0]:.2f}" if corner else f"{part.x_mm:.2f}",
                f"{corner[1] - part.y_mm:.2f}" if corner else f"{part.y_mm:.2f}",
                "–" if part.rotation_deg is None else f"{part.rotation_deg:g}°",
                part.side.capitalize(),
            ]
            for part in rows
        ],
    )
    origin = "the board's lower-left corner" if corner else "KiCad's own page origin, Y down"
    flow.words(f"Positions in mm from {origin}. Parts marked not fitted are left out.", color=MUTED)


def _assembly_sheet(paper: Paper, pages: Any, side: str) -> Sheet:
    title = "Assembly drawing" if side == "top" else "Assembly drawing, bottom"
    sheet = paper.open(8, MANUFACTURING, title)
    page = FRONT if side == "top" else BACK
    if pages[page] is None:
        Flow(paper, sheet, LEFT, _SPLIT).words("KiCad drew no part outlines.", color=WARN)
        return sheet
    box = (LEFT, BOTTOM + 22, _SPLIT, TOP - BOTTOM - 26)
    sheet.places.append(Place("board", page, pages[page], box, mirrored=side == "bottom"))
    said = "Top side" if side == "top" else "Bottom side, seen from below"
    sheet.steps.append(
        text_step(
            LEFT + _SPLIT / 2, BOTTOM + 8, said, font=MONO, size=8, color=MUTED, align="middle"
        )
    )
    return sheet


# --- the whole report --------------------------------------------------------------------------


def _source(report: Report) -> str:
    return f"KiCad {report.schematic.kicad_version or ''}".strip()


def build_report(report: Report) -> tuple[bytes, int]:
    """The PDF and how many sheets it has. Runs in `layout.py`'s own process."""
    paper = Paper()
    _cover(paper, report)
    _schematic(paper, report)
    if report.has_board:
        _pictures(paper, report)
    _simulation(paper, report)
    _rules(paper, report)
    _parts(paper, report)
    sources = {"schematic": report.schematic_pdf}
    if report.board is not None and report.board_pdf is not None:
        sources["board"] = report.board_pdf
        windows = board_windows(report.board_pdf)
        _fabrication(paper, report, report.board, windows)
        _assembly(paper, report, report.board, windows)
    elif report.has_board:
        for section, title in ((7, "Fabrication drawing"), (8, "Assembly drawing")):
            sheet = paper.open(section, MANUFACTURING, title)
            Flow(paper, sheet).words(_reason(report, "board"), color=WARN)
    blocks = [report.schematic.title_block]
    if report.board and report.board.build:
        blocks.append(report.board.build.title_block)
    revision = next((block.revision for block in blocks if block and block.revision), None)
    plain = printed(
        paper,
        name=report.name,
        revision=revision,
        made_on=report.made_on.isoformat(),
        source=_source(report),
    )
    return with_drawings(plain, paper.sheets, sources), len(paper.sheets)
