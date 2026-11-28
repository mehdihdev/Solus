"""SOLUSDEV-330 P6: a recording's pictures, camera measures and scans, made ready to store (P6 spec
1.10, 1.11). Pure: bytes and arrays in, values out; no file, no clock, no setting.

No picture from a file reaches the renderer's decoders as the file held it: every picture is
decoded in full by Pillow here (only JPEG and PNG are opened, the declared size is checked against
`IMAGE_MAX_SIDE` and `IMAGE_MAX_PIXELS` before `load()`, Pillow's bomb warning is an error) and
saved again from a fresh image, so no EXIF, ICC or text chunk survives. A raw frame is read by its
encoding after `step x height` is checked against its data. Anything else is one `MediaRefusedError`
whose reason is fixed words, never a Pillow exception or a byte of the input.

The camera measures port the desktop's `frameMeasures.ts` in kind, not to the byte (6.B11).
"""

from __future__ import annotations

import io
import math
import struct
import warnings
from collections import deque
from dataclasses import dataclass
from typing import Any, Final, Literal

import numpy as np
import numpy.typing as npt
from PIL import Image, UnidentifiedImageError

from solus_api.livebench.recordings import import_types as it

MediaReason = Literal[
    "not_a_picture",
    "picture_too_large",
    "picture_unreadable",
    "frame_short",
    "unknown_encoding",
    "stored_too_large",
    "scan_refused",
    "points_refused",
]

#: the codec byte of a stored picture (sensor_segments.IMAGE_CODECS names them)
CODEC_JPEG: Final = 1
CODEC_PNG: Final = 2
#: each camera measure's unit (frameMeasures.FM_UNITS)
MEASURE_UNITS: Final = {
    "frame_rate": "Hz",
    "brightness": "%",
    "scene_change": "%",
    "frame_signature": "id",
}

_CM_FORMATS: Final = ("JPEG", "PNG")
_CM_FALLBACK_QUALITY: Final = 50
_CM_THUMB: Final = (64, 36)
_CM_SIGNATURE_SIDE: Final = 64
_CM_SIGNATURE_MASK: Final = 0x1FFFFFFF
_CM_FNV_OFFSET: Final = 0x811C9DC5
_CM_FNV_PRIME: Final = 0x01000193
_CM_U32: Final = 0xFFFFFFFF
_CM_SECOND_US: Final = 1_000_000
#: an angle a scan states, in radians, at most this far from zero (float32 holds it exactly enough)
_CM_ANGLE_MAX: Final = 1e6
_CM_FLOAT32_MAX: Final = float(np.finfo(np.float32).max)
#: encoding -> (bytes a pixel, the order of its channels as Pillow names them)
_CM_RAW: Final = {
    "mono8": (1, "L"),
    "mono16": (2, "L"),
    "rgb8": (3, "RGB"),
    "bgr8": (3, "BGR"),
    "rgba8": (4, "RGBA"),
    "bgra8": (4, "BGRA"),
}
_CM_GREY_MODES: Final = frozenset({"1", "L", "I", "I;16", "I;16B", "I;16L", "F"})
_CM_BOMB: Final = (Image.DecompressionBombError, Image.DecompressionBombWarning)

#: Pillow's own pixel cap (1.2) is ONE value for a whole process, and the API process imports
#: this module too (`sensor_segments.py` reads `StoredPicture`): so it is never set here. The
#: converter's child lowers it for its own process (`convert_child._cc_main`), where its bomb
#: check in `open()` then holds before ours; `_cm_check_size` enforces the same cap in any process.


class MediaRefusedError(ValueError):
    """A picture, scan or cloud Solus does not store. `reason` is fixed words only."""

    def __init__(self, reason: MediaReason) -> None:
        super().__init__(reason)
        self.reason: MediaReason = reason


@dataclass(frozen=True, slots=True)
class RawFrame:
    """An uncompressed frame as a file holds it: `step` bytes a row, `height` rows."""

    encoding: str
    width: int
    height: int
    step: int
    data: bytes
    big_endian: bool = False


@dataclass(frozen=True, slots=True)
class StoredPicture:
    """A picture as Solus stores it: its codec byte, its bytes (saved here, no metadata) and its
    size; `thumb` the BT.601 luma of a 64 x 36 thumbnail (float32 bytes) and `luma` the 64 x 64
    luma bytes the signature hashes, both of the kept picture."""

    codec: int
    data: bytes
    width: int
    height: int
    thumb: bytes
    luma: bytes


# ── pictures ────────────────────────────────────────────────────────────────────────────────


def _cm_check_size(width: int, height: int) -> None:
    sides = 1 <= width <= it.IMAGE_MAX_SIDE and 1 <= height <= it.IMAGE_MAX_SIDE
    if not sides or width * height > it.IMAGE_MAX_PIXELS:
        raise MediaRefusedError("picture_too_large")


def _cm_opened(data: bytes) -> Image.Image:
    """The compressed picture decoded in full; its size is checked before `load()`."""
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        try:
            image = Image.open(io.BytesIO(data), formats=_CM_FORMATS)
            _cm_check_size(*image.size)
            image.load()
        except MediaRefusedError:
            raise
        except _CM_BOMB:
            raise MediaRefusedError("picture_too_large") from None
        except UnidentifiedImageError:
            raise MediaRefusedError("not_a_picture") from None
        except Exception:  # Pillow raises many types on hostile bytes
            raise MediaRefusedError("picture_unreadable") from None
    return image


def _cm_raw_pixels(frame: RawFrame) -> npt.NDArray[np.uint8]:
    """The frame's pixels as rows x columns (x channels), its row padding left out."""
    layout = _CM_RAW.get(frame.encoding)
    if layout is None:
        raise MediaRefusedError("unknown_encoding")
    _cm_check_size(frame.width, frame.height)
    size, order = layout
    row = frame.width * size
    if frame.step < row or frame.step * frame.height > len(frame.data):
        raise MediaRefusedError("frame_short")
    rows = np.frombuffer(frame.data, np.uint8, count=frame.step * frame.height)
    pixels = rows.reshape(frame.height, frame.step)[:, :row]
    if frame.encoding == "mono16":
        words = np.ascontiguousarray(pixels).view(">u2" if frame.big_endian else "<u2")
        return (words >> 8).astype(np.uint8)
    if size == 1:
        return np.ascontiguousarray(pixels)
    planes = pixels.reshape(frame.height, frame.width, size)
    return np.ascontiguousarray(planes[..., [2, 1, 0, 3][:size]] if order[0] == "B" else planes)


def _cm_plain(image: Image.Image) -> Image.Image:
    """The picture in L, RGB or RGBA, built fresh so nothing of its file's `info` is kept."""
    alpha = "A" in image.mode or "transparency" in image.info
    mode = "RGBA" if alpha else "L" if image.mode in _CM_GREY_MODES else "RGB"
    converted = image if image.mode == mode else image.convert(mode)
    return Image.frombytes(mode, converted.size, converted.tobytes())


def _cm_fitted(image: Image.Image) -> Image.Image:
    """Scaled to fit `IMAGE_OUT_WIDTH x IMAGE_OUT_HEIGHT` when larger, its aspect kept."""
    width, height = image.size
    scale = min(it.IMAGE_OUT_WIDTH / width, it.IMAGE_OUT_HEIGHT / height)
    if scale >= 1:
        return image
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    return image.resize(size, Image.Resampling.BILINEAR, reducing_gap=2.0)


def _cm_saved(image: Image.Image, fmt: str, **options: Any) -> bytes:
    out = io.BytesIO()
    image.save(out, format=fmt, **options)
    return out.getvalue()


def _cm_encoded(image: Image.Image, *, as_png: bool) -> tuple[int, bytes]:
    """The stored codec and bytes: PNG for a PNG, else JPEG; over `IMAGE_MAX_BYTES` a JPEG at
    quality 50, refused when still over."""
    cap = it.IMAGE_MAX_BYTES
    if as_png:
        data = _cm_saved(image, "PNG")
        if len(data) <= cap:
            return CODEC_PNG, data
    rgb = image if image.mode in ("L", "RGB") else image.convert("RGB")
    if not as_png:
        data = _cm_saved(rgb, "JPEG", quality=it.IMAGE_JPEG_QUALITY)
        if len(data) <= cap:
            return CODEC_JPEG, data
    data = _cm_saved(rgb, "JPEG", quality=_CM_FALLBACK_QUALITY)
    if len(data) > cap:
        raise MediaRefusedError("stored_too_large")
    return CODEC_JPEG, data


def _cm_stored(image: Image.Image, *, as_png: bool) -> StoredPicture:
    kept = _cm_fitted(_cm_plain(image))
    codec, data = _cm_encoded(kept, as_png=as_png)
    rgb = np.asarray(kept.convert("RGB").resize(_CM_THUMB, Image.Resampling.BILINEAR), np.float32)
    thumb = rgb @ np.array([0.299, 0.587, 0.114], np.float32)
    side = (_CM_SIGNATURE_SIDE, _CM_SIGNATURE_SIDE)
    luma = kept.convert("L").resize(side, Image.Resampling.BILINEAR).tobytes()
    width, height = kept.size
    return StoredPicture(codec, data, width, height, thumb.astype(np.float32).tobytes(), luma)


def normalise_picture(source: bytes | RawFrame) -> StoredPicture:
    """A file's picture as Solus stores it: compressed bytes (JPEG or PNG) or a raw frame,
    decoded in full, scaled to fit 640 x 360 and saved again with no metadata. Raises
    `MediaRefusedError`."""
    try:
        if isinstance(source, RawFrame):
            return _cm_stored(Image.fromarray(_cm_raw_pixels(source)), as_png=False)
        image = _cm_opened(source)
        return _cm_stored(image, as_png=image.format == "PNG")
    except MediaRefusedError:
        raise
    except Exception:  # an odd mode or palette can still fail after the decode
        raise MediaRefusedError("picture_unreadable") from None


# ── camera measures ─────────────────────────────────────────────────────────────────────────


def _cm_percent(mean_luma: float) -> float:
    return round(mean_luma / 255 * 100, 2)


def _cm_signature(luma: bytes) -> int:
    """FNV-1a 32 over the bytes, masked to 29 bits (frameMeasures.frameSignature)."""
    value = _CM_FNV_OFFSET
    for byte in luma:
        value = ((value ^ byte) * _CM_FNV_PRIME) & _CM_U32
    return value & _CM_SIGNATURE_MASK


def _cm_thumb(picture: StoredPicture) -> npt.NDArray[np.float32]:
    return np.frombuffer(picture.thumb, np.float32)


def frame_measures(
    picture: StoredPicture, *, previous: StoredPicture | None, frame_rate: int | None
) -> dict[str, float]:
    """A camera's measures of one kept picture: `brightness` (mean luma, %), `frame_signature`,
    `scene_change` (mean |change| of luma against `previous`, %; absent with none) and
    `frame_rate` (the camera's messages in the last second; absent when None)."""
    thumb = _cm_thumb(picture)
    values = {
        "brightness": _cm_percent(float(thumb.mean()) if thumb.size else 0.0),
        "frame_signature": float(_cm_signature(picture.luma)),
    }
    if previous is not None and previous.thumb and len(previous.thumb) == len(picture.thumb):
        change = np.abs(thumb - _cm_thumb(previous)).mean() if thumb.size else 0.0
        values = {**values, "scene_change": _cm_percent(float(change))}
    if frame_rate is not None:
        values = {**values, "frame_rate": float(frame_rate)}
    return values


class RateGate:
    """Keeps at most `hz` items a second, one in each 1/`hz` s slot of recorded time, so 30
    pictures a second at a cap of 10 keep every third."""

    def __init__(self, hz: int) -> None:
        if hz < 1:
            raise ValueError("a rate gate keeps at least one item a second")
        self._hz = hz
        self._last: int | None = None

    def admit(self, at_us: int) -> bool:
        """Whether the item at `at_us` (non-decreasing) is kept."""
        slot = at_us * self._hz // _CM_SECOND_US
        if slot == self._last:
            return False
        self._last = slot
        return True


class FrameRateCounter:
    """A camera's messages in the second that ends at each one (framesInLastSecond), at most
    `FRAME_RATE_MAX_COUNT` of them held (the count saturates there)."""

    def __init__(self) -> None:
        self._times: deque[int] = deque(maxlen=it.FRAME_RATE_MAX_COUNT)

    def add(self, at_us: int) -> int:
        """Count the message at `at_us` (non-decreasing) and answer the last second's count."""
        self._times.append(at_us)
        while self._times[0] <= at_us - _CM_SECOND_US:
            self._times.popleft()
        return len(self._times)


# ── scans and clouds ────────────────────────────────────────────────────────────────────────


def _cm_stride(count: int, cap: int) -> int:
    return max(1, math.ceil(count / cap))


def _cm_angle(value: float) -> bool:
    return math.isfinite(value) and abs(value) <= _CM_ANGLE_MAX


def pack_scan(
    angle_min: float,
    angle_increment: float,
    ranges: npt.ArrayLike,
    *,
    range_min: float = 0.0,
    range_max: float = math.inf,
) -> bytes:
    """A polar scan as stored (`solus.scan`): angle_min f32le, angle_increment f32le, count u32le,
    ranges f32le, strided to `SCAN_MAX_POINTS`; a range that is not finite or outside
    `[range_min, range_max]` is NaN (no return)."""
    values = np.asarray(ranges, np.float64).ravel()
    step = _cm_stride(values.size, it.SCAN_MAX_POINTS)
    increment = angle_increment * step
    if not (_cm_angle(angle_min) and _cm_angle(increment)):
        raise MediaRefusedError("scan_refused")
    kept = values[::step]
    with np.errstate(invalid="ignore"):
        valid = np.isfinite(kept) & (kept >= range_min) & (kept <= range_max)
        valid &= np.abs(kept) <= _CM_FLOAT32_MAX
    stored = np.where(valid, kept, np.nan).astype("<f4")
    return struct.pack("<ffI", angle_min, increment, stored.size) + stored.tobytes()


def pack_points(xyz: npt.ArrayLike) -> bytes:
    """A cloud as stored (`solus.points`): count u32le, then x, y, z f32le a point; only finite
    points, strided to `POINTS_MAX_POINTS`."""
    points = np.asarray(xyz, np.float64)
    if points.ndim != 2 or points.shape[1] != 3:
        raise MediaRefusedError("points_refused")
    with np.errstate(invalid="ignore"):
        finite = (np.isfinite(points) & (np.abs(points) <= _CM_FLOAT32_MAX)).all(axis=1)
    kept = points[finite]
    kept = kept[:: _cm_stride(len(kept), it.POINTS_MAX_POINTS)].astype("<f4")
    return struct.pack("<I", len(kept)) + kept.tobytes()


def closest_range(
    values: npt.ArrayLike, *, lower: float = 0.0, upper: float = math.inf
) -> float | None:
    """The least finite range within `[lower, upper]`: of a scan's ranges, or of a cloud's
    points (n x 3) by their distance; None when there is none."""
    array = np.asarray(values, np.float64)
    with np.errstate(over="ignore", invalid="ignore"):
        if array.ndim == 2 and array.shape[1] == 3:
            array = np.sqrt(np.square(array).sum(axis=1))
        array = array.ravel()
        kept = array[np.isfinite(array) & (array >= lower) & (array <= upper)]
    return float(kept.min()) if kept.size else None
