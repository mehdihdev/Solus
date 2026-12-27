"""KiCad's board pictures, made ready for a page: the clear border is cut off, and a picture is
made smaller when the report would not fit its size limit. The bytes passed the image gate."""

from __future__ import annotations

from io import BytesIO

from PIL import Image


def prepared(png: bytes, longest: int) -> bytes:
    """`png` cut to what it shows, its longer side at most `longest` pixels."""
    with Image.open(BytesIO(png)) as opened:
        image = opened.convert("RGBA")
    shown = image.getchannel("A").getbbox()
    if shown is not None:
        image = image.crop(shown)
    image.thumbnail((longest, longest), Image.Resampling.LANCZOS)
    out = BytesIO()
    image.save(out, "PNG")
    return out.getvalue()
