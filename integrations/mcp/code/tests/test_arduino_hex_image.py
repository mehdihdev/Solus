"""`arduino_upload.hex_image`: the one Intel HEX parser. The flash card sizes a build with it
and the chip compare builds its image with it (moved out of test_arduino_chip.py with the
parser, SOLUSDEV-326)."""

import pytest

from test_arduino_chip import (  # isort: skip
    END,
    chip,
    chip_hex,
    chip_record,
    upload,
)


def test_hex_image_lays_records_out_from_address_zero() -> None:
    assert chip.hex_image is upload.hex_image
    assert upload.hex_image(chip_hex(b"abcd") + END, 4) == b"abcd"
    gap = chip_record(0, 4, b"cd") + chip_record(0, 0, b"ab") + END
    assert upload.hex_image(gap, 100) == b"ab\xff\xffcd"
    extended = (
        chip_record(4, 0, b"\x00\x00") + chip_record(2, 0, b"\x00\x01") + chip_record(0, 0, b"z")
    )
    assert upload.hex_image(extended.replace(b"\n", b"\r\n") + END, 100) == b"\xff" * 16 + b"z"
    image = bytes(range(256)) * 120
    assert upload.hex_image(chip_hex(image) + END, 30720) == image


@pytest.mark.parametrize(
    "body",
    [
        b"",
        END,
        chip_hex(b"abcd"),  # no end record
        (chip_hex(b"abcd") + END).replace(b"61626364", b"61626365"),  # bad checksum
        chip_hex(b"abcd") + chip_hex(b"zz", 3) + END,  # overlap
        chip_hex(b"abcd") + chip_hex(b"abcd") + END,  # the same record twice
        chip_hex(b"abcd", 97) + END,  # past the limit
        chip_record(4, 0, b"\x00\x01") + chip_hex(b"abcd") + END,  # past the limit, extended
        chip_hex(b"abcd") + END + chip_hex(b"zz", 8),  # data after the end record
        chip_record(3, 0, b"\x00\x00\x00\x00") + chip_hex(b"abcd") + END,  # start address record
        chip_record(4, 0, b"\x00") + chip_hex(b"abcd") + END,  # malformed extended address
        chip_record(1, 0, b"x"),  # an end record with data
        chip_hex(b"abcd")[1:] + END,  # no leading colon
        b":04zz\n" + END,
        b":00\n" + END,
        chip_hex(b"abcd")[:-3] + b"\n" + END,  # truncated record
    ],
)
def test_hex_image_refuses_what_it_cannot_place(body: bytes) -> None:
    with pytest.raises(upload.ArduinoError, match="integrity_mismatch"):
        upload.hex_image(body, 100)
