"""SOLUSDEV-326 — a chip read names the working copy as uncommitted only when it really
differs from HEAD, even when HEAD's own snapshot is refused
(docs/api/code-arduino-development.md, Chip read). Git is the real pinned binary in a
disposable repository; the board and the compiler are the bench's fakes."""

# ruff: noqa: F811  (every test takes the imported chip_bench fixture)
from pathlib import Path

import pytest

from test_arduino_chip import (  # isort: skip
    SOURCE,
    Bench,
    chip,
    chip_bench,  # noqa: F401  (the fixture)
    chip_git,
    chip_repo,
    chip_rows,
    commit_all,
    read_now,
    source_image,
)

UNCOMMITTED = "working copy (uncommitted)"
# Over the Git runtime's 256 KiB per-commit output bound, under the 2 MiB file bound.
FONT = "const unsigned char font[] PROGMEM = {\n" + "0x12, " * 50_000 + "};\n"


def _labels(result: dict[str, object], key: str) -> list[tuple[object, object]]:
    entries: list[dict[str, object]] = result[key]  # type: ignore[assignment]
    return [(entry["label"], entry["commit"]) for entry in entries]


def _big_sketch(root: Path) -> None:
    (root / "Sensor/font.h").write_text(FONT)


def test_clean_sketch_over_the_git_output_bound_is_compared_as_head(chip_bench: Bench) -> None:
    root, _, board = chip_bench
    _big_sketch(root)
    head = chip_repo(root)
    rows = chip_rows(read_now(root, dry_run=True))
    assert rows["Compared with"] == f"HEAD {head[:12]}" and "Not comparable" not in rows
    working, candidates = chip.chip_candidates(root, "Sensor", 1e12)
    assert [(c.label, c.commit, c.reason) for c in candidates] == [
        (f"HEAD {head[:12]}", head, None)
    ]
    assert candidates[0].snapshot is not None and candidates[0].snapshot.sha256 == working.sha256
    board.flash = source_image(SOURCE)
    result = read_now(root)
    assert result["match"]["label"] == f"HEAD {head[:12]}" and result["match"]["commit"] == head
    assert _labels(result, "compared") == [(f"HEAD {head[:12]}", head)]
    assert result["not_compared"] == [] and UNCOMMITTED not in str(result)


def test_sha256_repository_compares_a_clean_large_sketch_as_head(chip_bench: Bench) -> None:
    root, _, _ = chip_bench
    _big_sketch(root)
    chip_git(root, "init", "-b", "main", "--object-format=sha256")
    head = chip_repo(root)
    assert len(head) == 64
    _, candidates = chip.chip_candidates(root, "Sensor", 1e12)
    assert [(c.label, c.commit, c.reason) for c in candidates] == [
        (f"HEAD {head[:12]}", head, None)
    ]


@pytest.mark.parametrize("change", ["edit", "add", "remove"])
def test_large_sketch_that_differs_from_head_lists_the_working_copy(
    chip_bench: Bench, change: str
) -> None:
    root, _, board = chip_bench
    _big_sketch(root)
    (root / "Sensor/extra.h").write_text("#define EXTRA 1\n")
    head = chip_repo(root)
    if change == "edit":  # one byte, the size unchanged
        (root / "Sensor/font.h").write_text(FONT.replace("0x12", "0x13", 1))
    elif change == "add":
        (root / "Sensor/more.h").write_text("#define MORE 1\n")
    else:
        (root / "Sensor/extra.h").unlink()
    board.flash = source_image(SOURCE)
    result = read_now(root)
    assert result["match"]["label"] == UNCOMMITTED and result["match"]["commit"] is None
    assert _labels(result, "compared") == [(UNCOMMITTED, None)]
    assert result["not_compared"] == [
        {"label": f"HEAD {head[:12]}", "commit": head, "reason": "output_too_large"}
    ]


def _long_listing(root: Path) -> None:
    """A sketch whose `ls-tree` listing alone is over the Git runtime's output bound."""
    directory = root / "Sensor" / ("a" * 200) / ("b" * 200)
    directory.mkdir(parents=True)
    for index in range(700):
        (directory / f"f{index:03}.h").write_text(f"#define F{index} 1\n")


@pytest.mark.parametrize("edited", [False, True])
def test_refused_listing_never_names_the_working_copy_as_uncommitted(
    chip_bench: Bench, edited: bool
) -> None:
    root, _, board = chip_bench
    _long_listing(root)
    head = chip_repo(root)
    # Out of the index, still on disk: the repository's own inventory stays readable.
    chip_git(root, "rm", "-r", "-q", "--cached", "Sensor/" + "a" * 200)
    if edited:
        (root / "Sensor/Sensor.ino").write_text(SOURCE + "// edited\n")
    rows = chip_rows(read_now(root, dry_run=True))
    assert rows["Compared with"] == ""
    assert rows["Not comparable"] == f"HEAD {head[:12]} (output_too_large)"
    board.flash = source_image(SOURCE)
    result = read_now(root)
    assert result["ok"] and result["match"] is None and result["compared"] == []
    assert _labels(result, "not_compared") == [(f"HEAD {head[:12]}", head)]
    assert UNCOMMITTED not in str(result) and board.compiled == []


def test_head_the_snapshot_rules_refuse_differs_from_any_working_copy_they_accept(
    chip_bench: Bench,
) -> None:
    root, _, _ = chip_bench
    (root / "Sensor/link.h").symlink_to("Sensor.ino")
    head = chip_repo(root)
    # Uncommitted removal: the working copy is a snapshot again, HEAD's tree is not.
    chip_git(root, "rm", "-q", "Sensor/link.h")
    rows = chip_rows(read_now(root, dry_run=True))
    assert rows["Compared with"] == UNCOMMITTED
    assert rows["Not comparable"] == f"HEAD {head[:12]} (invalid_sketch)"


def test_clean_sketch_whose_head_records_an_executable_lists_no_working_copy(
    chip_bench: Bench,
) -> None:
    root, _, board = chip_bench
    (root / "Sensor/util.h").write_text("#define UTIL 1\n")
    chip_git(root, "init", "-b", "main")
    for key, value in (
        ("user.name", "Fixture Author"),
        ("user.email", "fixture@example.invalid"),
        ("core.fileMode", "false"),
    ):
        chip_git(root, "config", key, value)
    (root / ".gitignore").write_text(".venv/\n")
    chip_git(root, "add", "-A")
    # The tree records 100755 for a file that is 0644 on disk; Git calls the tree clean.
    chip_git(root, "update-index", "--chmod=+x", "Sensor/util.h")
    head = commit_all(root, "Executable")
    assert chip_git(root, "status", "--porcelain") == ""
    _, candidates = chip.chip_candidates(root, "Sensor", 1e12)
    assert [(c.label, c.commit, c.reason) for c in candidates] == [
        (f"HEAD {head[:12]}", head, "invalid_sketch")
    ]
    board.flash = source_image(SOURCE)
    result = read_now(root)
    assert result["match"] is None and UNCOMMITTED not in str(result)


@pytest.mark.parametrize("refusal", ["unsafe_config", "unsupported_repository"])
def test_repository_this_server_refuses_makes_no_commit_claim(
    chip_bench: Bench, refusal: str
) -> None:
    root, _, board = chip_bench
    chip_repo(root)
    if refusal == "unsafe_config":  # any local key outside the allowlist
        chip_git(root, "config", "branch.main.rebase", "true")
    else:
        (root / ".git/info/attributes").write_text("*.png binary\n")
    label = f"working copy (Git not read: {refusal})"
    assert chip_rows(read_now(root, dry_run=True))["Compared with"] == label
    board.flash = source_image(SOURCE)
    result = read_now(root)
    assert result["match"] == {
        "label": label,
        "commit": None,
        "build_id": result["match"]["build_id"],
    }
    assert UNCOMMITTED not in str(result)


def test_earlier_commit_is_still_compared_beside_a_large_clean_head(chip_bench: Bench) -> None:
    root, _, board = chip_bench
    first = chip_repo(root)
    _big_sketch(root)
    head = commit_all(root, "Font")
    board.flash = source_image(SOURCE)
    result = read_now(root)
    # Both builds have this primary file; HEAD is listed first and wins.
    assert _labels(result, "compared") == [(f"HEAD {head[:12]}", head), (first[:12], first)]
    assert result["match"]["commit"] == head
