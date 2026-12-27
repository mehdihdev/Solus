"""KiCad's own vector pages, measured and put into the report with pdfium. Only what a page draws
is taken: a form object carries no links, scripts or attachments of the file it came from."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from io import BytesIO
from typing import Any, Final

import pypdfium2 as pdfium  # type: ignore[import-untyped]

from solus_api.reports.sheets import Place, Sheet

#: One millimetre of a KiCad drawing plotted at full scale.
POINTS_PER_MM: Final = 72 / 25.4
MAX_SCHEMATIC_PAGES: Final = 40
_MAX_SIDE: Final = 3400.0  # A0 is 3370 points long
_BLANK_BELOW: Final = 250  # a pixel lighter than this counts as paper


class DrawingError(ValueError):
    """KiCad's drawing cannot be used; the message says why."""


@contextmanager
def opened(data: bytes) -> Iterator[Any]:
    try:
        document = pdfium.PdfDocument(data)
    except pdfium.PdfiumError:
        raise DrawingError("KiCad's drawing could not be opened") from None
    try:
        yield document
    finally:
        document.close()


def ink(page: Any, margin: float = 4.0) -> tuple[float, float, float, float] | None:
    """What a page draws on, in its own points, read off a small picture of it (the bounds pdfium
    states for a stroked path can be hundreds of points wrong). None for an empty page."""
    width, height = page.get_size()
    if not 0 < max(width, height) <= _MAX_SIDE:
        raise DrawingError("KiCad's drawing has an unusable page size")
    scale = min(1.0, 1700 / max(width, height))
    bitmap = page.render(scale=scale, grayscale=True)
    try:
        image = bitmap.to_pil().convert("L").point(lambda level: 0 if level > _BLANK_BELOW else 255)
        box = image.getbbox()
    finally:
        bitmap.close()
    if box is None:
        return None
    left, top, right, bottom = (value / scale for value in box)
    return (
        max(left - margin, 0),
        max(height - bottom - margin, 0),
        min(right + margin, width),
        min(height - top + margin, height),
    )


def schematic_windows(data: bytes) -> list[tuple[float, float, float, float] | None]:
    with opened(data) as document:
        if len(document) > MAX_SCHEMATIC_PAGES:
            raise DrawingError(
                f"the schematic has {len(document)} sheets; a report holds {MAX_SCHEMATIC_PAGES}"
            )
        return [ink(page) for page in document]


def board_windows(
    data: bytes,
) -> tuple[list[tuple[float, float, float, float] | None], float]:
    """Each board page's window, and the page height that turns a board's y into points."""
    with opened(data) as document:
        if len(document) != 3:
            raise DrawingError("KiCad's board drawing does not have its three pages")
        return [ink(page) for page in document], float(document[0].get_height())


def fit(
    window: tuple[float, float, float, float], box: tuple[float, float, float, float]
) -> tuple[float, float, float]:
    """How a window fills a box: the scale, and where the window's lower-left corner lands."""
    left, bottom, right, top = window
    x, y, width, height = box
    scale = min(width / (right - left), height / (top - bottom))
    across, up = scale * (right - left), scale * (top - bottom)
    return scale, x + (width - across) / 2, y + (height - up) / 2


def _put(target: Any, page: Any, source: Any, place: Place) -> None:
    left, bottom, right, top = place.window
    drawn = source[place.page]
    drawn.set_mediabox(left, bottom, right, top)
    drawn.set_cropbox(left, bottom, right, top)
    form = source.page_as_xobject(place.page, target)
    try:
        object_ = form.as_pageobject()
        scale, x0, y0 = fit(place.window, place.box)
        # pdfium's form has the window's own corner at its origin.
        matrix = (
            pdfium.PdfMatrix(-scale, 0, 0, scale, x0 + scale * (right - left), y0)
            if place.mirrored
            else pdfium.PdfMatrix(scale, 0, 0, scale, x0, y0)
        )
        object_.set_matrix(matrix)
        page.insert_obj(object_)
    finally:
        form.close()


def with_drawings(report: bytes, sheets: Sequence[Sheet], sources: Mapping[str, bytes]) -> bytes:
    """The report with every `Place` filled."""
    with opened(report) as target:
        for index, sheet in enumerate(sheets):
            if not sheet.places:
                continue
            page = target[index]
            for place in sheet.places:
                # Opened afresh: a page's box is cut to one place's window.
                with opened(sources[place.source]) as source:
                    _put(target, page, source, place)
            page.gen_content()
        out = BytesIO()
        target.save(out)
        return out.getvalue()
