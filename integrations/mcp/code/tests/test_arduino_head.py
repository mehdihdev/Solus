"""SOLUSDEV-326 T35 — a sketch snapshot is a commit's sketch only when its Git blob ids
are the commit's tree listing (docs/api/code-arduino-development.md, Chip read and the
flash card's Commit row). No Git runs here: listings are built by hand."""

import hashlib
from types import MappingProxyType

import pytest

from code_paths import overlay_module  # isort: skip

head = overlay_module("arduino_head")
compiler = overlay_module("arduino_compile")

FILES = {"Sensor.ino": b"void setup() {}\nvoid loop() {}\n", "lib/extra.h": b"#define EXTRA 1\n"}


def _sketch_snapshot(files: dict[str, bytes]) -> object:
    return compiler.SketchSnapshot(
        MappingProxyType(files), compiler.snapshot_digest(files), (0, 0, 0, 0)
    )


def _git_blob_id(body: bytes, algorithm: str) -> str:
    return hashlib.new(algorithm, b"blob %d\0" % len(body) + body).hexdigest()


def _sketch_tree_listing(
    files: dict[str, bytes], algorithm: str, mode: str = "100644"
) -> list[bytes]:
    return [
        f"{mode} blob {_git_blob_id(body, algorithm)}\tSensor/{path}".encode()
        for path, body in files.items()
    ]


@pytest.mark.parametrize(("algorithm", "length"), [("sha1", 40), ("sha256", 64)])
def test_listing_holds_the_snapshot_only_when_every_blob_id_is_equal(
    algorithm: str, length: int
) -> None:
    listing = _sketch_tree_listing(FILES, algorithm)
    assert len(_git_blob_id(b"", algorithm)) == length
    assert head.holds_snapshot(listing, length, "Sensor", _sketch_snapshot(FILES)) is True
    edited = {**FILES, "lib/extra.h": b"#define EXTRA 2\n"}
    assert head.holds_snapshot(listing, length, "Sensor", _sketch_snapshot(edited)) is False
    added = {**FILES, "notes.h": b"// untracked\n"}
    assert head.holds_snapshot(listing, length, "Sensor", _sketch_snapshot(added)) is False
    removed = {"Sensor.ino": FILES["Sensor.ino"]}
    assert head.holds_snapshot(listing, length, "Sensor", _sketch_snapshot(removed)) is False
    # The other format's ids never compare equal.
    other = 104 - length
    assert head.holds_snapshot(listing, other, "Sensor", _sketch_snapshot(FILES)) is False


def test_listing_with_an_entry_the_snapshot_rules_refuse_is_never_equal() -> None:
    executable = _sketch_tree_listing(FILES, "sha1", mode="100755")
    assert head.holds_snapshot(executable, 40, "Sensor", _sketch_snapshot(FILES)) is None
    edited = {**FILES, "lib/extra.h": b"#define EXTRA 2\n"}
    assert head.holds_snapshot(executable, 40, "Sensor", _sketch_snapshot(edited)) is False
