"""SOLUSDEV-326 — a chip read builds commits nobody reviewed, so a path that comes out of
a Git object never leaves the build's own directory (docs/api/code-arduino-development.md,
Chip read). Git is the real pinned binary writing crafted trees into a disposable
repository; no device is involved."""

import subprocess
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from test_arduino_chip import (  # isort: skip
    SOURCE,
    _tree,
    chip,
    chip_bench,  # noqa: F401  (the fixture)
    chip_git,
    chip_repo,
    chip_rows,
    compiler,
    read_now,
    source_image,
)

OID = "a" * 40
_HASH_OBJECT = ("hash-object", "--literally", "-w", "--stdin", "-t")
# What a crafted tree makes `git ls-tree -r` print under the sketch: (mode, entry name).
CRAFTED = {
    "parent_directory": ("40000", b".."),
    "current_directory": ("40000", b"."),
    "slash_in_a_name": ("100644", b"a/../../x.h"),
    "repository_metadata": ("40000", b".git"),
    "control_character": ("100644", b"a\x1bb.h"),
    "backslash": ("100644", b"..\\x.h"),
}


def _object(root: Path, kind: str, body: bytes) -> str:
    """Write one object as given: `--literally` skips the checks a crafted tree would fail."""
    done = subprocess.run(
        ["/usr/bin/git", "-C", str(root), *_HASH_OBJECT, kind],
        input=body,
        capture_output=True,
        check=True,
    )
    return done.stdout.decode().strip()


def _raw_tree(*entries: tuple[str, bytes, str]) -> bytes:
    return b"".join(
        mode.encode() + b" " + name + b"\0" + bytes.fromhex(oid) for mode, name, oid in entries
    )


def _crafted_commit(root: Path, mode: str, name: bytes) -> tuple[str, str]:
    """A commit whose sketch tree carries one crafted entry, then HEAD: the first tree again."""
    first = chip_git(root, "rev-parse", "HEAD")
    offender = _object(root, "blob", b"#define ESCAPED 1\n")
    if mode == "40000":
        offender = _object(root, "tree", _raw_tree(("100644", b"x.h", offender)))
    primary = chip_git(root, "rev-parse", "HEAD:Sensor/Sensor.ino")
    sensor = _object(
        root, "tree", _raw_tree(("100644", b"Sensor.ino", primary), (mode, name, offender))
    )
    ignore = chip_git(root, "rev-parse", "HEAD:.gitignore")
    top = _object(
        root, "tree", _raw_tree(("100644", b".gitignore", ignore), ("40000", b"Sensor", sensor))
    )
    bad = chip_git(root, "commit-tree", top, "-p", first, "-m", "Crafted")
    head = chip_git(root, "commit-tree", first + "^{tree}", "-p", bad, "-m", "Remove the offender")
    chip_git(root, "update-ref", "refs/heads/main", head)
    return bad, head


def _workspace(root: Path) -> dict[str, bytes | None]:
    """Every workspace file outside the Arduino runtime and the repository's own store."""
    return {
        path: body
        for path, body in _tree(root).items()
        if Path(path).relative_to(root).parts[0] not in {".venv", ".git"}
    }


@pytest.mark.parametrize("case", sorted(CRAFTED))
def test_commit_whose_tree_names_a_path_outside_the_sketch_is_never_built(
    chip_bench: Any,  # noqa: F811
    case: str,
) -> None:
    root, runtime, board = chip_bench
    chip_repo(root)
    bad, head = _crafted_commit(root, *CRAFTED[case])
    listing = chip_git(root, "ls-tree", "-r", "-z", bad, "--", "Sensor")
    assert len(listing.split("\0")) == 3  # Git does print the crafted path
    before, workspace = _tree(root), _workspace(root)
    rows = chip_rows(read_now(root, dry_run=True))
    assert rows["Compared with"] == f"HEAD {head[:12]}"
    assert rows["Not comparable"] == f"{bad[:12]} (invalid_sketch)"
    assert _tree(root) == before
    board.flash = source_image(SOURCE)
    result = read_now(root)
    assert result["match"]["commit"] == head and len(result["compared"]) == 1
    assert result["not_compared"] == [
        {"label": bad[:12], "commit": bad, "reason": "invalid_sketch"}
    ]
    # Only HEAD's files were ever laid out for a compiler, and only its build is kept.
    assert board.compiled == [SOURCE]
    builds = [path.name for path in (runtime.root / "builds").iterdir()]
    assert builds == [result["match"]["build_id"]]
    assert sorted(path.name for path in runtime.root.iterdir()) == ["builds", "data", "readbacks"]
    assert _workspace(root) == workspace and len(workspace) == 3  # .gitignore and the sketch


EMPTY_TREE = bytes.fromhex("4b825dc642cb6eb9a060e54bf8d69288fbee4904")


@pytest.mark.parametrize(
    ("sensor", "reason"),
    [
        (b"100644 Sensor.ino", "git_failed"),  # no id after the name
        (b"100644 Sensor.ino\0" + EMPTY_TREE[:7], "git_failed"),  # a short id
        # Directories alone print nothing in `ls-tree -r`, and each is a Git run here.
        (b"".join(b"40000 d%03d\0" % n + EMPTY_TREE for n in range(600)), "output_too_large"),
    ],
    ids=["no_id", "short_id", "directories_only"],
)
def test_sketch_tree_that_is_malformed_or_only_directories_is_refused_not_walked(
    chip_bench: Any,  # noqa: F811
    sensor: bytes,
    reason: str,
) -> None:
    root = chip_bench[0]
    first = chip_repo(root)
    ignore = chip_git(root, "rev-parse", "HEAD:.gitignore")
    crafted = _object(root, "tree", sensor)
    top = _object(
        root, "tree", _raw_tree(("100644", b".gitignore", ignore), ("40000", b"Sensor", crafted))
    )
    head = chip_git(root, "commit-tree", top, "-p", first, "-m", "Crafted")
    with pytest.raises(chip.GitOperationError, match=reason):
        chip.sketch_entries(chip.Repository(root), head, "Sensor")


@pytest.mark.parametrize(
    "path",
    [
        b"Sensor//x.h",  # an empty segment
        b"Sensor/",
        b"Sensor/../x.h",
        b"Sensor/a/../../x.h",
        b"Sensor/./x.h",
        b"Sensor/..",
        b"Sensor/.git/x.h",
        b"Sensor/..\\x.h",
        b"Sensor/a\x1bb.h",
        b"Sensor/\xff.h",  # not UTF-8
        b"Sensor",  # the sketch itself, not a file inside it
        b"Sensorium/x.h",  # a sibling whose name starts with the sketch's
        b"Other/x.h",
        b"/Sensor/x.h",
        b"../Sensor/x.h",
    ],
)
def test_tree_entry_refuses_a_path_that_is_not_a_plain_file_inside_the_sketch(path: bytes) -> None:
    with pytest.raises(chip.ArduinoError, match="invalid_sketch"):
        chip.tree_entry(f"100644 blob {OID}\t".encode() + path, "Sensor")


def test_tree_entry_gives_the_path_inside_the_sketch() -> None:
    entry = f"100644 blob {OID}\tSensor/lib/filter.h".encode()
    assert chip.tree_entry(entry, "Sensor") == ("lib/filter.h", OID)


@pytest.mark.parametrize(
    "path",
    [
        "../escaped.pth",
        "../../../../escaped.pth",
        "lib/../../escaped.pth",
        "/escaped.pth",
        "lib//escaped.pth",
        "./escaped.pth",
        "..",
        "",
        "..\\escaped.pth",
    ],
)
def test_job_refuses_a_snapshot_path_that_leaves_the_sketch_before_it_writes(
    tmp_path: Path, path: str
) -> None:
    """The write site does not depend on whoever built the snapshot."""
    job = tmp_path / "builds/job"
    job.mkdir(parents=True)
    files = {"Sensor.ino": SOURCE.encode(), path: b"import os\n"}
    snapshot = compiler.SketchSnapshot(
        MappingProxyType(files), compiler.snapshot_digest(files), (0, 0, 0, 0)
    )
    before = _tree(tmp_path)
    with pytest.raises(compiler.ArduinoError, match="invalid_sketch"):
        compiler._prepare_job(job, job, "Sensor", snapshot)
    assert _tree(tmp_path) == before
