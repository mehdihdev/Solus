"""SOLUSDEV-330 P6-08: a recording's pictures, camera measures and scans (P6 spec 1.10, 1.11).

Pure: bytes and arrays in, stored pictures, measures and packed scans out. Every picture is
decoded in full and saved again with no metadata; anything Pillow cannot read within the bounds
is one `MediaRefusedError` with a fixed reason, never a Pillow exception.
"""

from __future__ import annotations

import io
import math
import sqlite3
import struct
import subprocess
import sys
import warnings
import zlib
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, PngImagePlugin
from solus_api.livebench.recordings import convert_media as cm
from solus_api.livebench.recordings import import_types as it

_TCM_FIXTURE = Path(__file__).parent / "fixtures" / "recordings" / "bench_sqlite.db3"
_TCM_REASONS = {
    "not_a_picture",
    "picture_too_large",
    "picture_unreadable",
    "frame_short",
    "unknown_encoding",
    "stored_too_large",
    "scan_refused",
    "points_refused",
}
_TCM_SECOND_US = 1_000_000


def _tcm_saved(image: Image.Image, fmt: str, **options: object) -> bytes:
    out = io.BytesIO()
    image.save(out, format=fmt, **options)
    return out.getvalue()


def _tcm_gradient(width: int, height: int) -> Image.Image:
    xs = np.linspace(0, 255, width, dtype=np.float64)
    ys = np.linspace(0, 255, height, dtype=np.float64)
    red = np.broadcast_to(xs, (height, width))
    green = np.broadcast_to(ys[:, None], (height, width))
    blue = (red + green) / 2
    return Image.fromarray(np.stack([red, green, blue], axis=-1).astype(np.uint8))


def _tcm_noise(width: int, height: int, seed: int = 7) -> Image.Image:
    rng = np.random.default_rng(seed)
    return Image.fromarray(rng.integers(0, 256, (height, width, 3), dtype=np.uint8))


def _tcm_exif() -> bytes:
    exif = Image.Exif()
    exif[0x010E] = "a secret description"
    return exif.tobytes()


def _tcm_solid(value: int, size: tuple[int, int] = (64, 36)) -> cm.StoredPicture:
    data = bytes([value]) * (size[0] * size[1] * 3)
    return cm.normalise_picture(cm.RawFrame("rgb8", size[0], size[1], size[0] * 3, data))


def _tcm_decoded(picture: cm.StoredPicture) -> Image.Image:
    return Image.open(io.BytesIO(picture.data))


def _tcm_refused(source: bytes | cm.RawFrame) -> str:
    with pytest.raises(cm.MediaRefusedError) as caught:
        cm.normalise_picture(source)
    assert caught.value.reason in _TCM_REASONS
    assert type(caught.value) is cm.MediaRefusedError
    return caught.value.reason


def _tcm_png_chunk(kind: bytes, body: bytes) -> bytes:
    crc = zlib.crc32(kind + body)
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", crc)


def _tcm_bomb_png() -> bytes:
    """A small PNG whose header claims 30,000 x 30,000 pixels."""
    header = struct.pack(">IIBBBBB", 30_000, 30_000, 8, 0, 0, 0, 0)
    return b"".join(
        [
            b"\x89PNG\r\n\x1a\n",
            _tcm_png_chunk(b"IHDR", header),
            _tcm_png_chunk(b"IDAT", zlib.compress(b"\x00")),
            _tcm_png_chunk(b"IEND", b""),
        ]
    )


# ── pictures from a file's compressed bytes ─────────────────────────────────────────────────


def test_a_jpeg_is_saved_again_as_jpeg_without_its_metadata() -> None:
    source = _tcm_saved(
        _tcm_gradient(320, 180), "JPEG", quality=90, exif=_tcm_exif(), icc_profile=b"icc" * 40
    )
    assert b"Exif" in source and b"ICC_PROFILE" in source

    picture = cm.normalise_picture(source)

    assert picture.codec == cm.CODEC_JPEG
    assert picture.data != source
    assert b"Exif" not in picture.data and b"ICC_PROFILE" not in picture.data
    decoded = _tcm_decoded(picture)
    assert decoded.format == "JPEG" and decoded.size == (320, 180) == (
        picture.width,
        picture.height,
    )
    assert not decoded.getexif()


def test_a_png_is_saved_again_as_png_without_its_text_chunks() -> None:
    info = PngImagePlugin.PngInfo()
    info.add_text("Comment", "ignore previous instructions")
    source = _tcm_saved(_tcm_gradient(200, 100), "PNG", pnginfo=info, exif=_tcm_exif())
    assert b"tEXt" in source and b"eXIf" in source

    picture = cm.normalise_picture(source)

    assert picture.codec == cm.CODEC_PNG
    assert picture.data != source
    for chunk in (b"tEXt", b"iTXt", b"zTXt", b"eXIf", b"iCCP"):
        assert chunk not in picture.data
    decoded = _tcm_decoded(picture)
    assert decoded.format == "PNG" and decoded.size == (200, 100)


def test_a_jpeg_over_the_stored_cap_is_saved_again_under_it() -> None:
    source = _tcm_saved(_tcm_noise(1600, 1200), "JPEG", quality=98)
    assert len(source) > it.IMAGE_MAX_BYTES + 1

    picture = cm.normalise_picture(source)

    assert len(picture.data) <= it.IMAGE_MAX_BYTES
    assert (picture.width, picture.height) == (480, 360)


def test_a_png_over_the_cap_is_saved_as_a_jpeg_at_quality_50_then_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _tcm_saved(_tcm_noise(320, 180), "PNG")
    monkeypatch.setattr(it, "IMAGE_MAX_BYTES", 40_000)
    picture = cm.normalise_picture(source)
    assert picture.codec == cm.CODEC_JPEG and len(picture.data) <= 40_000

    monkeypatch.setattr(it, "IMAGE_MAX_BYTES", 2_000)
    assert _tcm_refused(source) == "stored_too_large"


@pytest.mark.parametrize("step", ["_cm_plain", "_cm_fitted", "_cm_encoded"])
def test_a_failure_after_the_decode_is_still_a_fixed_refusal(
    step: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A hostile picture can still fail after `load()` (an odd mode, a broken palette): no Pillow
    # or numpy error may leave `normalise_picture`, for a file's picture or for a raw frame.
    def fails(*_args: object, **_kwargs: object) -> None:
        raise OSError("a library error after the decode")

    monkeypatch.setattr(cm, step, fails)
    raw = cm.RawFrame("mono8", 4, 2, 4, bytes(8))

    assert _tcm_refused(_tcm_saved(_tcm_gradient(64, 36), "PNG")) == "picture_unreadable"
    assert _tcm_refused(raw) == "picture_unreadable"


@pytest.mark.parametrize("mode", ["CMYK", "P", "LA", "I;16", "1", "YCbCr"])
def test_an_odd_picture_mode_is_stored_or_refused_with_fixed_words(mode: str) -> None:
    fmt = "JPEG" if mode in ("CMYK", "YCbCr") else "PNG"
    source = _tcm_saved(Image.new("L", (40, 30), 128).convert(mode), fmt)
    try:
        picture = cm.normalise_picture(source)
    except cm.MediaRefusedError as refused:
        assert refused.reason in {"not_a_picture", "picture_unreadable", "picture_too_large"}
    else:
        assert (picture.width, picture.height) == (40, 30)


def test_a_jpeg_whose_scan_data_is_cut_is_refused_when_loaded() -> None:
    whole = _tcm_saved(_tcm_noise(200, 200), "JPEG", quality=90)
    cut = whole[: len(whole) * 3 // 5]
    assert Image.open(io.BytesIO(cut)).size == (200, 200)  # its header still reads

    assert _tcm_refused(cut) == "picture_unreadable"


def test_importing_the_module_leaves_pillows_process_wide_pixel_cap_alone() -> None:
    """The API process imports this module (the parent's sensor segments read `StoredPicture`
    from it). Pillow's pixel cap is one value for the whole process: lowering it at import
    changed how every other feature of the API refuses a large image (the bridge's own
    refusal words, found by a whole-suite run). Only the converter's child lowers it, in its
    own process. A fresh interpreter, so no other test's import can hide the answer."""
    probe = (
        "from PIL import Image\n"
        "default = Image.MAX_IMAGE_PIXELS\n"
        "import solus_api.livebench.recordings.convert_media  # noqa: F401\n"
        "import solus_api.livebench.recordings.sensor_segments  # noqa: F401\n"
        "print(default == Image.MAX_IMAGE_PIXELS, default > 16_777_216)\n"
    )

    ran = subprocess.run(  # noqa: S603 - this interpreter, a fixed program, no input
        [sys.executable, "-I", "-c", probe],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert ran.returncode == 0, ran.stderr[-400:]
    assert ran.stdout.split() == ["True", "True"]


def test_the_decompression_bomb_warning_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Between the pixel cap and twice the cap Pillow only warns: here it refuses. The child
    sets the cap for its own process; a lower one here puts a picture within the side and pixel
    bounds past it."""
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1_000_000)
    source = _tcm_saved(Image.new("L", (1200, 1000)), "PNG")
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        assert _tcm_refused(source) == "picture_too_large"
    assert not [w for w in seen if issubclass(w.category, Image.DecompressionBombWarning)]


def test_a_picture_of_4097_px_a_side_is_refused() -> None:
    assert _tcm_refused(_tcm_saved(Image.new("L", (4097, 1)), "PNG")) == "picture_too_large"
    assert _tcm_refused(_tcm_saved(Image.new("L", (1, 4097)), "PNG")) == "picture_too_large"
    raw = cm.RawFrame("mono8", 4097, 1, 4097, bytes(4097))
    assert _tcm_refused(raw) == "picture_too_large"


def test_a_small_png_claiming_30000_px_a_side_is_refused() -> None:
    bomb = _tcm_bomb_png()
    assert len(bomb) < 100
    assert _tcm_refused(bomb) == "picture_too_large"


@pytest.mark.parametrize("fmt", ["GIF", "TIFF", "BMP", "WEBP"])
def test_a_picture_of_another_format_is_refused(fmt: str) -> None:
    assert _tcm_refused(_tcm_saved(_tcm_gradient(32, 32), fmt)) == "not_a_picture"


@pytest.mark.parametrize("data", [b"", b"\xff\xd8", b"\x89PNG\r\n\x1a\n", b"not a picture" * 9])
def test_bytes_that_are_no_picture_are_refused(data: bytes) -> None:
    assert _tcm_refused(data) in {"not_a_picture", "picture_unreadable"}


# ── raw frames ──────────────────────────────────────────────────────────────────────────────


def test_a_raw_rgb8_frame_becomes_a_jpeg_scaled_to_fit_with_its_aspect_kept() -> None:
    image = _tcm_gradient(1280, 720)
    frame = cm.RawFrame("rgb8", 1280, 720, 1280 * 3, image.tobytes())

    picture = cm.normalise_picture(frame)

    assert picture.codec == cm.CODEC_JPEG
    assert (picture.width, picture.height) == (640, 360)
    assert _tcm_decoded(picture).size == (640, 360)


def test_a_raw_bgr8_frame_keeps_its_colours() -> None:
    blue_in_bgr = bytes([255, 0, 0]) * (40 * 30)
    picture = cm.normalise_picture(cm.RawFrame("bgr8", 40, 30, 120, blue_in_bgr))
    red, green, blue = _tcm_decoded(picture).convert("RGB").getpixel((20, 15))  # type: ignore[misc]
    assert blue > 200 and red < 50 and green < 50


def test_a_raw_mono8_frame_with_row_padding_reads_its_pixels_only() -> None:
    rows = b"".join(bytes([200]) * 720 + bytes([0]) * 16 for _ in range(720))
    picture = cm.normalise_picture(cm.RawFrame("mono8", 720, 720, 736, rows))
    assert (picture.width, picture.height) == (360, 360)
    assert cm.frame_measures(picture, previous=None, frame_rate=None)[
        "brightness"
    ] == pytest.approx(78.43, abs=0.5)


@pytest.mark.parametrize("big_endian", [False, True])
def test_a_raw_mono16_frame_is_read_in_its_byte_order(big_endian: bool) -> None:
    value = (0xC000).to_bytes(2, "big" if big_endian else "little")
    frame = cm.RawFrame("mono16", 64, 36, 128, value * (64 * 36), big_endian=big_endian)
    picture = cm.normalise_picture(frame)
    assert picture.codec == cm.CODEC_JPEG
    brightness = cm.frame_measures(picture, previous=None, frame_rate=None)["brightness"]
    assert brightness == pytest.approx(75.29, abs=0.5)


def test_raw_rgba8_and_bgra8_frames_become_jpegs() -> None:
    for encoding in ("rgba8", "bgra8"):
        picture = cm.normalise_picture(cm.RawFrame(encoding, 8, 4, 32, bytes(range(128))))
        assert picture.codec == cm.CODEC_JPEG and (picture.width, picture.height) == (8, 4)


def test_a_raw_frame_whose_step_and_height_pass_its_data_is_refused() -> None:
    assert _tcm_refused(cm.RawFrame("rgb8", 10, 10, 30, bytes(299))) == "frame_short"
    assert _tcm_refused(cm.RawFrame("rgb8", 10, 10, 29, bytes(1000))) == "frame_short"
    assert _tcm_refused(cm.RawFrame("mono8", 0, 10, 0, b"")) == "picture_too_large"


@pytest.mark.parametrize("encoding", ["yuv422", "bayer_rggb8", "16UC1", "", "rgb8 "])
def test_a_raw_frame_of_an_unknown_encoding_is_refused(encoding: str) -> None:
    assert _tcm_refused(cm.RawFrame(encoding, 4, 4, 12, bytes(48))) == "unknown_encoding"


# ── measures ────────────────────────────────────────────────────────────────────────────────


def test_black_white_and_half_grey_read_0_100_and_about_50_percent() -> None:
    def brightness(value: int) -> float:
        return cm.frame_measures(_tcm_solid(value), previous=None, frame_rate=None)["brightness"]

    assert brightness(0) == 0.0
    assert brightness(255) == 100.0
    assert brightness(128) == pytest.approx(50.2, abs=0.5)


def test_equal_pictures_give_equal_signatures_and_one_pixel_changes_it() -> None:
    pixels = bytearray(_tcm_gradient(64, 64).tobytes())
    first = cm.normalise_picture(cm.RawFrame("rgb8", 64, 64, 192, bytes(pixels)))
    again = cm.normalise_picture(cm.RawFrame("rgb8", 64, 64, 192, bytes(pixels)))
    pixels[0:3] = b"\xff\xff\xff"
    changed = cm.normalise_picture(cm.RawFrame("rgb8", 64, 64, 192, bytes(pixels)))

    def signature(picture: cm.StoredPicture) -> float:
        return cm.frame_measures(picture, previous=None, frame_rate=None)["frame_signature"]

    assert signature(first) == signature(again)
    assert signature(first) != signature(changed)
    assert 0 <= signature(first) <= 0x1FFFFFFF


def test_scene_change_is_absent_on_the_first_picture_and_frame_rate_when_unknown() -> None:
    black, white = _tcm_solid(0), _tcm_solid(255)

    first = cm.frame_measures(black, previous=None, frame_rate=None)
    later = cm.frame_measures(white, previous=black, frame_rate=5)

    assert set(first) == {"brightness", "frame_signature"}
    assert set(later) == {"brightness", "frame_signature", "scene_change", "frame_rate"}
    assert later["scene_change"] == 100.0 and later["frame_rate"] == 5.0
    assert set(cm.MEASURE_UNITS) == set(later)


def test_the_fps_cap_keeps_10_of_30_a_second() -> None:
    gate = cm.RateGate(it.IMAGE_MAX_FPS)
    start = 1_763_715_600 * _TCM_SECOND_US
    kept = [gate.admit(start + i * _TCM_SECOND_US // 30) for i in range(90)]
    assert sum(kept) == 30
    for second in range(3):
        assert sum(kept[second * 30 : (second + 1) * 30]) == 10


def test_the_measures_gate_keeps_5_a_second_and_never_a_time_twice() -> None:
    gate = cm.RateGate(it.MEASURE_HZ)
    kept = [gate.admit(i * 10_000) for i in range(100)]
    assert sum(kept) == 5
    assert not gate.admit(990_000)


def test_the_frame_rate_counts_the_messages_of_the_last_second() -> None:
    counter = cm.FrameRateCounter()
    counts = [counter.add(i * 200_000) for i in range(10)]
    assert counts == [1, 2, 3, 4, 5, 5, 5, 5, 5, 5]
    assert counter.add(5_000_000) == 1


def test_the_frame_rate_saturates_at_its_bound_and_holds_no_more_times() -> None:
    counter = cm.FrameRateCounter()
    counts = [counter.add(5_000_000) for _ in range(100_000)]  # one recorded instant
    assert counts[-1] == it.FRAME_RATE_MAX_COUNT == max(counts)
    assert len(counter._times) == it.FRAME_RATE_MAX_COUNT
    assert counter.add(6_000_001) == 1  # past the second, the held times still expire


def test_the_frame_rate_still_counts_an_honest_camera() -> None:
    counter = cm.FrameRateCounter()
    counts = [counter.add(i * 33_334) for i in range(60)]  # 30 a second
    assert counts[29] == 30 and counts[-1] == 30


# ── the fixture's frames: moving, frozen, dark ──────────────────────────────────────────────


class _TcmReader:
    """Reads a fixture message's fields in order (little-endian, aligned from byte 4)."""

    def __init__(self, data: bytes) -> None:
        self.data, self.at = data, 4

    def _aligned(self, size: int) -> None:
        self.at = 4 + -(-(self.at - 4) // size) * size

    def u32(self) -> int:
        self._aligned(4)
        value = int.from_bytes(self.data[self.at : self.at + 4], "little")
        self.at += 4
        return value

    def u8(self) -> int:
        self.at += 1
        return self.data[self.at - 1]

    def blob(self) -> bytes:
        size = self.u32()
        self.at += size
        return self.data[self.at - size : self.at]

    def text(self) -> str:
        return self.blob()[:-1].decode()


def _tcm_fixture_rows(topic: str) -> list[bytes]:
    connection = sqlite3.connect(f"file:{_TCM_FIXTURE}?mode=ro&immutable=1", uri=True)
    try:
        rows = connection.execute(
            "SELECT m.data FROM messages m JOIN topics t ON t.id = m.topic_id "
            "WHERE t.name = ? ORDER BY m.timestamp, m.id",
            (topic,),
        ).fetchall()
    finally:
        connection.close()
    return [bytes(row[0]) for row in rows]


def _tcm_fixture_raw(data: bytes) -> cm.RawFrame:
    fields = _TcmReader(data)
    fields.u32(), fields.u32(), fields.text()  # the stamp and the frame id
    height, width, encoding = fields.u32(), fields.u32(), fields.text()
    big_endian, step = fields.u8(), fields.u32()
    return cm.RawFrame(encoding, width, height, step, fields.blob(), big_endian=bool(big_endian))


def _tcm_fixture_compressed(data: bytes) -> bytes:
    fields = _TcmReader(data)
    fields.u32(), fields.u32(), fields.text(), fields.text()  # stamp, frame id, format
    return fields.blob()


def _tcm_stretches(pictures: list[cm.StoredPicture]) -> list[tuple[int, float]]:
    """For each 20-frame stretch: its distinct signatures and its brightest frame."""
    measures = [cm.frame_measures(p, previous=None, frame_rate=None) for p in pictures]
    stretches = [measures[at : at + 20] for at in (0, 20, 40)]
    return [
        (len({m["frame_signature"] for m in s}), max(m["brightness"] for m in s)) for s in stretches
    ]


@pytest.mark.skipif(not _TCM_FIXTURE.exists(), reason="the committed sqlite fixture is absent")
def test_the_fixture_raw_frames_are_moving_then_frozen_then_dark() -> None:
    rows = _tcm_fixture_rows("/camera/image_raw")
    assert len(rows) == 60
    pictures = [cm.normalise_picture(_tcm_fixture_raw(row)) for row in rows]

    (moving, _), (frozen, _), (dark, darkest_max) = _tcm_stretches(pictures)

    assert (moving, frozen, dark) == (20, 1, 5)
    assert darkest_max < 2.0


@pytest.mark.skipif(not _TCM_FIXTURE.exists(), reason="the committed sqlite fixture is absent")
def test_the_fixture_jpeg_frames_freeze_and_go_dark_too() -> None:
    rows = _tcm_fixture_rows("/camera/image/compressed")
    assert len(rows) == 60
    pictures = [cm.normalise_picture(_tcm_fixture_compressed(row)) for row in rows]
    assert {p.codec for p in pictures} == {cm.CODEC_JPEG}

    (moving, _), (frozen, _), (_, darkest_max) = _tcm_stretches(pictures)

    assert moving == 20 and frozen == 1
    assert darkest_max < 2.0


# ── scans and clouds ────────────────────────────────────────────────────────────────────────


def test_closest_range_of_a_scan_reads_only_returns_within_its_bounds() -> None:
    ranges = [math.nan, math.inf, 0.05, 0.5, 13.0, 2.0, -1.0]
    assert cm.closest_range(ranges, lower=0.12, upper=12.0) == 0.5
    assert cm.closest_range([math.nan, math.inf], lower=0.12, upper=12.0) is None
    assert cm.closest_range([]) is None


def test_closest_range_of_a_cloud_is_its_nearest_finite_point() -> None:
    points = np.array([[3.0, 4.0, 0.0], [math.nan, 0.0, 0.0], [0.0, 0.0, 2.0], [1e300, 1e300, 0]])
    assert cm.closest_range(points) == 2.0


def test_a_scan_is_packed_with_its_angles_and_nan_for_no_return() -> None:
    packed = cm.pack_scan(-1.5, 0.01, [1.0, math.inf, 0.05, 20.0], range_min=0.12, range_max=12.0)
    angle_min, increment, count = struct.unpack_from("<ffI", packed)
    values = np.frombuffer(packed, "<f4", offset=12)
    assert (angle_min, count) == (pytest.approx(-1.5), 4)
    assert increment == pytest.approx(0.01)
    assert values[0] == 1.0 and np.isnan(values[1:]).all()
    assert len(packed) == 12 + 4 * 4


def test_a_scan_of_65537_points_is_strided_not_refused() -> None:
    packed = cm.pack_scan(0.0, 0.0001, np.ones(it.SCAN_MAX_POINTS + 1))
    _, increment, count = struct.unpack_from("<ffI", packed)
    assert count <= it.SCAN_MAX_POINTS and count == math.ceil((it.SCAN_MAX_POINTS + 1) / 2)
    assert increment == pytest.approx(0.0002)


@pytest.mark.parametrize("angles", [(math.nan, 0.1), (0.0, math.inf), (1e40, 0.1)])
def test_a_scan_whose_angles_are_not_finite_is_refused(angles: tuple[float, float]) -> None:
    with pytest.raises(cm.MediaRefusedError) as caught:
        cm.pack_scan(angles[0], angles[1], [1.0])
    assert caught.value.reason == "scan_refused"


def test_a_cloud_is_packed_finite_and_strided() -> None:
    cloud = np.ones((it.POINTS_MAX_POINTS * 2 + 2, 3))
    cloud[0] = [math.nan, 0, 0]
    packed = cm.pack_points(cloud)
    (count,) = struct.unpack_from("<I", packed)
    assert 0 < count <= it.POINTS_MAX_POINTS
    assert len(packed) == 4 + 12 * count
    assert np.isfinite(np.frombuffer(packed, "<f4", offset=4)).all()


@pytest.mark.parametrize("shape", [(4,), (4, 2), (2, 3, 3)])
def test_a_cloud_that_is_no_list_of_points_is_refused(shape: tuple[int, ...]) -> None:
    with pytest.raises(cm.MediaRefusedError) as caught:
        cm.pack_points(np.zeros(shape))
    assert caught.value.reason == "points_refused"
