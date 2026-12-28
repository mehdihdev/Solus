"""KiCad's board pictures, made ready for a page: the clear border is cut off, and a picture is
made smaller when the report would not fit its size limit. The bytes passed the image gate."""

from __future__ import annotations

from io import BytesIO
from typing import Final

from PIL import Image

from solus_api.reports.drawings import DrawingError

#: Four bytes a pixel once opened, inside the layout's memory limit.
MAX_PIXELS: Final = 24_000_000


def prepared(png: bytes, longest: int) -> bytes:
    """`png` cut to what it shows, its longer side at most `longest` pixels."""
    with Image.open(BytesIO(png)) as opened:
        if opened.width * opened.height > MAX_PIXELS:
            raise DrawingError("a picture of the board is too large")
        image = opened.convert("RGBA")
    shown = image.getchannel("A").getbbox()
    if shown is not None:
        image = image.crop(shown)
    image.thumbnail((longest, longest), Image.Resampling.LANCZOS)
    out = BytesIO()
    image.save(out, "PNG")
    return out.getvalue()
