"""P7-04: a still made fit for a look (1.7).

`fit_still` is the one gate a still passes before it goes to a vision model: a live still from the
app (untrusted) or a recording's picture. It checks the bytes' header first (`checked_image`),
refuses a picture bigger than a look can need, then decodes, scales down (never up) and re-encodes
as a plain JPEG with no EXIF, ICC or comment. It reads no text in the picture: pixels in, pixels
out. Sync; call it in a worker thread. It never raises: a refusal is `None`, with a fixed reason
word logged (never a byte of the input).
"""

from __future__ import annotations

import io
import logging
from typing import Final

from PIL import Image

from solus_api.bridge.service import ImageRefusedError, checked_image
from solus_api.livebench.looks.look_types import LOOK_JPEG_QUALITY, LookStill

logger = logging.getLogger("solus.agent.vision.look_stills")

#: A header may promise up to this many times the box on each side before the picture is refused:
#: no decode past what a look needs (a P6 picture and the app's own capture are at most the box).
_LS_HEADER_SLACK: Final = 4
#: The second try when a picture stays over its byte bound at `LOOK_JPEG_QUALITY`.
_LS_FALLBACK_QUALITY: Final = 50
_LS_FORMATS: Final = ["JPEG", "PNG"]
#: What Pillow raises for bytes it cannot open or decode.
_LS_PILLOW_ERRORS: Final = (
    OSError,
    ValueError,
    SyntaxError,
    EOFError,
    Image.DecompressionBombError,
)


def _ls_refused(reason: str) -> None:
    logger.info("look still refused: reason=%s", reason)


def _ls_header_ok(raw: bytes, *, max_width: int, max_height: int) -> bool:
    """True when `checked_image` accepts the bytes and the header's size is within the slack."""
    try:
        _, width, height = checked_image(raw)
    except ImageRefusedError:
        _ls_refused("not_an_image")
        return False
    if width * height > (_LS_HEADER_SLACK**2) * max_width * max_height:
        _ls_refused("too_many_pixels")
        return False
    return True


def _ls_decoded(raw: bytes, *, max_width: int, max_height: int) -> Image.Image:
    """The picture as RGB pixels scaled to fit the box, its aspect kept, never enlarged."""
    with Image.open(io.BytesIO(raw), formats=_LS_FORMATS) as opened:
        opened.load()
        rgb = opened.convert("RGB")
    rgb.thumbnail((max_width, max_height), Image.Resampling.LANCZOS)
    # built fresh so nothing of the file's `info` (comment, EXIF, ICC) is carried into the JPEG
    return Image.frombytes("RGB", rgb.size, rgb.tobytes())


def _ls_encoded(image: Image.Image, quality: int) -> bytes:
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=quality)
    return out.getvalue()


def _ls_within(image: Image.Image, max_bytes: int) -> bytes | None:
    """The JPEG at the looks' quality, else at the fallback quality; None when still too big."""
    for quality in (LOOK_JPEG_QUALITY, _LS_FALLBACK_QUALITY):
        data = _ls_encoded(image, quality)
        if len(data) <= max_bytes:
            return data
    return None


def fit_still(
    raw: bytes, *, max_width: int, max_height: int, max_bytes: int, at_us: int = 0
) -> LookStill | None:
    """`raw` checked, scaled to fit `max_width x max_height` and re-encoded as a JPEG of at most
    `max_bytes`, or None (never an exception). `at_us` is the moment the caller knows the still
    for; it is carried, not read from the picture."""
    if not _ls_header_ok(raw, max_width=max_width, max_height=max_height):
        return None
    try:
        image = _ls_decoded(raw, max_width=max_width, max_height=max_height)
        data = _ls_within(image, max_bytes)
    except _LS_PILLOW_ERRORS as error:
        _ls_refused(type(error).__name__)
        return None
    if data is None:
        _ls_refused("over_bytes")
        return None
    width, height = image.size
    return LookStill(at_us=at_us, jpeg=data, width=width, height=height)
