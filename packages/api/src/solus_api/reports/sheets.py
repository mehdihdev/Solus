"""The report's paper: US Letter landscape sheets with a header, a title block, wrapped text and
tables that continue on another sheet. Text is measured and drawn as plain characters; ReportLab's
paragraph markup is never used, so nothing in a design can be read as markup.

A sheet is a list of drawing steps, replayed once every sheet is known: the title block says
"n of N". KiCad's own drawings are only given their place here; `drawings.py` puts them in."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import cache
from importlib.resources import files
from io import BytesIO
from typing import Any, Final, NamedTuple

from reportlab.lib.colors import HexColor  # type: ignore[import-untyped]
from reportlab.lib.utils import ImageReader  # type: ignore[import-untyped]
from reportlab.pdfbase import pdfmetrics  # type: ignore[import-untyped]
from reportlab.pdfbase.ttfonts import TTFont  # type: ignore[import-untyped]
from reportlab.pdfgen.canvas import Canvas  # type: ignore[import-untyped]

WIDTH, HEIGHT = 792.0, 612.0
LEFT, RIGHT = 36.0, 756.0
TOP, BOTTOM = 516.0, 78.0  # a sheet's body, between its heading and its title block
INK, MUTED, FAINT = "#191919", "#555555", "#dedede"
GOOD, WARN, BAD, LINK = "#197a45", "#94600a", "#b3261e", "#2563c9"
RULE: Final = ("#62A9FF", "#E5A43B", "#E87FAE", "#5BCD8C")
SANS, BOLD, MONO = "SolusSans", "SolusSans-SemiBold", "SolusMono"
SIZE, LEADING, PAD = 9.0, 12.0, 8.0
NOT_SET: Final = "Not set"
_FONTS: Final = {
    SANS: "IBMPlexSans-Regular.ttf",
    BOLD: "IBMPlexSans-SemiBold.ttf",
    MONO: "IBMPlexMono-Regular.ttf",
}

type Step = Callable[[Any], None]


class Cell(NamedTuple):
    text: str
    color: str = INK
    bold: bool = False
    #: A mark drawn before the text: "pass", "fail" or "warn". Drawn, so no font has to hold it.
    mark: str | None = None


class Column(NamedTuple):
    title: str
    share: float  # of the table's width


class Place(NamedTuple):
    """Where a page of a KiCad PDF goes: its `window` (left, bottom, right, top, in points of that
    page) fills `box` (x, y, width, height) of the sheet, seen from behind when `mirrored`."""

    source: str
    page: int
    window: tuple[float, float, float, float]
    box: tuple[float, float, float, float]
    mirrored: bool = False


@dataclass(slots=True)
class Sheet:
    section: int
    part: str
    title: str
    steps: list[Step] = field(default_factory=list)
    places: list[Place] = field(default_factory=list)


@cache
def _load_fonts() -> None:
    assets = files("solus_api.reports") / "assets"
    for name, file in _FONTS.items():
        pdfmetrics.registerFont(TTFont(name, BytesIO((assets / file).read_bytes())))


@cache
def _mark_png() -> bytes:
    return (files("solus_api.reports") / "assets" / "mark.png").read_bytes()


def width_of(text: str, font: str = SANS, size: float = SIZE) -> float:
    _load_fonts()
    return float(pdfmetrics.stringWidth(text, font, size))


def _cut(word: str, width: float, font: str, size: float) -> list[str]:
    """A word wider than its column, in pieces that fit it."""
    pieces, piece = [], ""
    for char in word:
        if piece and width_of(piece + char, font, size) > width:
            pieces.append(piece)
            piece = ""
        piece += char
    return [*pieces, piece]


def wrap(text: str, width: float, font: str = SANS, size: float = SIZE) -> list[str]:
    lines, line = [], ""
    for word in text.split():
        joined = f"{line} {word}" if line else word
        if width_of(joined, font, size) <= width:
            line = joined
            continue
        if line:
            lines.append(line)
        *full, line = _cut(word, width, font, size)
        lines += full
    return [*lines, line] if line or not lines else lines


def text_step(
    x: float, y: float, words: str, *, font: str = SANS, size: float = SIZE,
    color: str = INK, align: str = "left",
) -> Step:  # fmt: skip
    def draw(canvas: Any) -> None:
        canvas.setFillColor(HexColor(color))
        canvas.setFont(font, size)
        put = {"left": canvas.drawString, "right": canvas.drawRightString}
        put.get(align, canvas.drawCentredString)(x, y, words)

    return draw


def line_step(
    x1: float, y1: float, x2: float, y2: float, *, color: str = INK, width: float = 0.75,
    dash: tuple[float, float] | None = None,
) -> Step:  # fmt: skip
    def draw(canvas: Any) -> None:
        canvas.setStrokeColor(HexColor(color))
        canvas.setLineWidth(width)
        canvas.setDash(*(dash or ()))
        canvas.line(x1, y1, x2, y2)
        canvas.setDash()

    return draw


def picture_step(png: bytes, x: float, y: float, width: float, height: float) -> Step:
    """A picture as large as the box allows, centred in it."""

    def draw(canvas: Any) -> None:
        canvas.drawImage(
            ImageReader(BytesIO(png)), x, y, width, height,
            mask="auto", preserveAspectRatio=True, anchor="c",
        )  # fmt: skip

    return draw


def _mark_step(kind: str, x: float, y: float) -> Step:
    color = {"pass": GOOD, "fail": BAD}.get(kind, WARN)

    def draw(canvas: Any) -> None:
        canvas.setStrokeColor(HexColor(color))
        canvas.setLineWidth(1.4)
        if kind == "pass":
            canvas.lines([(x, y + 3, x + 2.4, y + 0.6), (x + 2.4, y + 0.6, x + 6.6, y + 6.4)])
        elif kind == "fail":
            canvas.lines([(x, y + 0.4, x + 5.8, y + 6.2), (x, y + 6.2, x + 5.8, y + 0.4)])
        else:
            canvas.lines([(x + 3, y + 2.6, x + 3, y + 6.8), (x + 3, y, x + 3, y + 1.2)])

    return draw


class Paper:
    """The report as it is being written, sheet by sheet."""

    def __init__(self) -> None:
        self.sheets: list[Sheet] = []

    def open(self, section: int, part: str, title: str) -> Sheet:
        sheet = Sheet(section, part, title)
        self.sheets.append(sheet)
        return sheet


class Flow:
    """Words and tables down one column of a sheet, then across the sheets that follow it."""

    def __init__(
        self, paper: Paper, sheet: Sheet, x: float = LEFT, width: float = RIGHT - LEFT,
        y: float = TOP,
    ) -> None:  # fmt: skip
        self.paper, self.sheet = paper, sheet
        self.x, self.width, self.y = x, width, y

    def _room(self, height: float) -> bool:
        """True when a new sheet had to be opened for `height` more points."""
        if self.y - height >= BOTTOM:
            return False
        title = self.sheet.title.removesuffix(" (continued)")
        self.sheet = self.paper.open(self.sheet.section, self.sheet.part, f"{title} (continued)")
        self.x, self.width, self.y = LEFT, RIGHT - LEFT, TOP
        return True

    def space(self, height: float) -> None:
        self.y -= height

    def heading(self, words: str, keep: float = 40) -> None:
        self._room(20 + keep)
        self.y -= 18
        self.sheet.steps.append(text_step(self.x, self.y, words, font=BOLD, size=10))
        self.y -= 6

    @staticmethod
    def height(text: str, width: float) -> float:
        """What `words` at the usual size takes."""
        return len(wrap(text, width)) * LEADING + 4

    def words(
        self, text: str, *, size: float = SIZE, color: str = INK, font: str = SANS
    ) -> None:  # fmt: skip
        leading = size * LEADING / SIZE
        for line in wrap(text, self.width, font, size):
            self._room(leading)
            self.y -= leading
            self.sheet.steps.append(
                text_step(self.x, self.y, line, font=font, size=size, color=color)
            )
        self.y -= 4

    def table(self, columns: Sequence[Column], rows: Sequence[Sequence[Cell | str]]) -> None:
        self._head(columns)
        for row in rows:
            cells = [cell if isinstance(cell, Cell) else Cell(cell) for cell in row]
            wrapped = self._wrapped(columns, cells)
            height = max(len(lines) for lines in wrapped) * LEADING + 6
            if self._room(height):
                self._head(columns)
                wrapped = self._wrapped(columns, cells)
                height = max(len(lines) for lines in wrapped) * LEADING + 6
            self._row(columns, cells, wrapped)
            self.y -= height
            self.sheet.steps.append(
                line_step(self.x, self.y, self.x + self.width, self.y, color=FAINT, width=0.6)
            )
        self.y -= 8

    def pairs(self, rows: Sequence[tuple[str, Cell | str]]) -> None:
        """A table of names and values, without a head."""
        self.table(
            (Column("", 0.44), Column("", 0.56)), [(Cell(name, MUTED), v) for name, v in rows]
        )

    def _wrapped(self, columns: Sequence[Column], cells: Sequence[Cell]) -> list[list[str]]:
        return [
            wrap(
                cell.text,
                column.share * self.width - PAD - (10 if cell.mark else 0),
                BOLD if cell.bold else SANS,
            )
            for column, cell in zip(columns, cells, strict=True)
        ]

    def _head(self, columns: Sequence[Column]) -> None:
        if not any(column.title for column in columns):
            return
        self._room(16 + 2 * LEADING)
        self.y -= 11
        x = self.x
        for column in columns:
            self.sheet.steps.append(
                text_step(x, self.y, column.title, font=MONO, size=7.5, color=MUTED)
            )
            x += column.share * self.width
        self.y -= 5
        self.sheet.steps.append(line_step(self.x, self.y, self.x + self.width, self.y))

    def _row(
        self, columns: Sequence[Column], cells: Sequence[Cell], wrapped: Sequence[Sequence[str]]
    ) -> None:
        x = self.x
        for column, cell, lines in zip(columns, cells, wrapped, strict=True):
            start = x
            if cell.mark:
                self.sheet.steps.append(_mark_step(cell.mark, x, self.y - LEADING))
                start += 10
            font = BOLD if cell.bold else SANS
            for i, line in enumerate(lines):
                y = self.y - LEADING * (i + 1)
                self.sheet.steps.append(text_step(start, y, line, font=font, color=cell.color))
            x += column.share * self.width


def fitted(text: str, width: float, font: str = SANS, size: float = SIZE) -> str:
    """`text` on one line, its end cut with an ellipsis when it is too wide."""
    if width_of(text, font, size) <= width:
        return text
    kept = text
    while kept and width_of(kept + "…", font, size) > width:
        kept = kept[:-1]
    return kept + "…"


def _header(canvas: Any, sheet: Sheet, name: str) -> None:
    canvas.drawImage(ImageReader(BytesIO(_mark_png())), LEFT, 562, 20, 20, mask="auto")
    text_step(LEFT + 27, 568, "Solus", font=BOLD, size=11.5)(canvas)
    text_step(RIGHT, 568, sheet.part, font=MONO, size=8, color=MUTED, align="right")(canvas)
    room = RIGHT - width_of(sheet.part, MONO, 8) - 14
    shown = fitted(name, 380, MONO, 8)
    text_step(room, 568, shown, font=MONO, size=8, align="right")(canvas)
    quarter = (RIGHT - LEFT) / len(RULE)
    for i, color in enumerate(RULE):
        canvas.setFillColor(HexColor(color))
        canvas.rect(LEFT + i * quarter, 553, quarter, 2.4, stroke=0, fill=1)
    text_step(LEFT, 529, f"{sheet.section:02d}", font=MONO, size=8.5, color=LINK)(canvas)
    text_step(LEFT + 20, 527, sheet.title, font=BOLD, size=16)(canvas)


def _title_block(canvas: Any, fields: Sequence[tuple[str, str | None, float]]) -> None:
    canvas.setStrokeColor(HexColor(INK))
    canvas.setLineWidth(0.75)
    canvas.rect(LEFT, 30, RIGHT - LEFT, 31, stroke=1, fill=0)
    x = LEFT
    for i, (label, value, share) in enumerate(fields):
        width = share * (RIGHT - LEFT)
        if i:
            line_step(x, 30, x, 61)(canvas)
        text_step(x + 7, 50, label, font=MONO, size=6.5, color=MUTED)(canvas)
        shown = fitted(value or NOT_SET, width - 12, SANS, 8.5)
        text_step(x + 7, 37, shown, size=8.5, color=INK if value else WARN)(canvas)
        x += width


def printed(
    paper: Paper, *, name: str, revision: str | None, made_on: str, source: str | None
) -> bytes:
    """Every sheet as one PDF, without KiCad's drawings."""
    _load_fonts()
    out = BytesIO()
    canvas = Canvas(out, pagesize=(WIDTH, HEIGHT), pageCompression=1)
    canvas.setTitle(f"{name} design report")
    canvas.setCreator("Solus")
    for number, sheet in enumerate(paper.sheets, 1):
        _header(canvas, sheet, name)
        for step in sheet.steps:
            step(canvas)
        _title_block(
            canvas,
            [
                ("Design", name, 0.2),
                ("Sheet title", sheet.title, 0.22),
                ("Revision", revision, 0.13),
                ("Report made (UTC)", made_on, 0.14),
                ("Units", "mm", 0.07),
                ("Source", source, 0.13),
                ("Sheet", f"{number} of {len(paper.sheets)}", 0.11),
            ],
        )
        canvas.showPage()
    canvas.save()
    return out.getvalue()
