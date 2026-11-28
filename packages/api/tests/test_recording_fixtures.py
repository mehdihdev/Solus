"""SOLUSDEV-330 P6-10: the committed fixture bags (`tests/fixtures/recordings/`).

Four small ROS 2 jazzy recordings of one synthetic publisher, made on a machine with ROS by
`scripts/bench-fixtures/record_bags.sh` and committed, so no test and no CI job needs ROS. This
file holds them to what the later cards rely on: their size, their first bytes, their
container's structure, and the per-topic counts and types `fixtures/recordings/README.md`
states (the README is the one place those counts are written; the readers' tests take them
from it). Standard library and `mcap` only: no ROS, no database.
"""

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from mcap.reader import make_reader

_TRF_ROOT = Path(__file__).resolve().parents[3]
_TRF_DIR = Path(__file__).resolve().parent / "fixtures" / "recordings"
_TRF_RECIPE = _TRF_ROOT / "scripts" / "bench-fixtures" / "record_bags.sh"
_TRF_README = _TRF_DIR / "README.md"

MCAP_PLAIN = "bench_mcap_plain.mcap"
MCAP_ZSTD = "bench_mcap_zstd.mcap"
SQLITE = "bench_sqlite.db3"
SQLITE_FILE_ZSTD = "bench_sqlite_filezstd.db3.zstd"
FILES = (MCAP_PLAIN, MCAP_ZSTD, SQLITE, SQLITE_FILE_ZSTD)

#: Q16(a): "at most about 2 MiB" a file; the four together at most 4.5 MiB.
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 4 * 1024 * 1024 + 512 * 1024

MCAP_MAGIC = b"\x89MCAP0\r\n"
SQLITE_MAGIC = b"SQLite format 3\x00"
ZSTD_FRAME_MAGIC = bytes.fromhex("28b52ffd")
MAGIC = {MCAP_PLAIN: MCAP_MAGIC, MCAP_ZSTD: MCAP_MAGIC, SQLITE: SQLITE_MAGIC}
MAGIC[SQLITE_FILE_ZSTD] = ZSTD_FRAME_MAGIC

#: The jazzy storage plugin's five tables (the probe's `sqlite_master`, facts.md C).
JAZZY_TABLES = frozenset({"schema", "metadata", "topics", "message_definitions", "messages"})

#: The publisher's eight topics and their types: the only topics the recipe records.
PUBLISHED = {
    "/battery/voltage": "std_msgs/msg/Float64",
    "/camera/image/compressed": "sensor_msgs/msg/CompressedImage",
    "/camera/image_raw": "sensor_msgs/msg/Image",
    "/cmd_vel": "geometry_msgs/msg/Twist",
    "/diagnostics": "diagnostic_msgs/msg/DiagnosticArray",
    "/imu/data": "sensor_msgs/msg/Imu",
    "/joint_states": "sensor_msgs/msg/JointState",
    "/scan": "sensor_msgs/msg/LaserScan",
}

Counts = dict[str, tuple[str, int]]  # topic -> (type, messages)


def _trf_cells(line: str) -> list[str]:
    return [cell.strip().strip("`") for cell in line.strip().strip("|").split("|")]


def _trf_table(header: str) -> list[list[str]]:
    """The rows of the README table whose first header cell is `header` (separator skipped)."""
    lines = _TRF_README.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if _trf_cells(line)[0] == header)
    rows: list[list[str]] = [_trf_cells(lines[start])]
    for line in lines[start + 2 :]:
        if not line.startswith("|"):
            break
        rows.append(_trf_cells(line))
    return rows


def _trf_readme_counts(file: str) -> Counts:
    head, *rows = _trf_table("topic")
    column = head.index(file)
    return {row[0]: (row[1], int(row[column])) for row in rows}


def _trf_readme_files() -> dict[str, tuple[str, int]]:
    """file -> (the recipe's line that made it, its message total)."""
    _head, *rows = _trf_table("file")
    return {row[0]: (row[1], int(row[2])) for row in rows}


def _trf_summary(file: str) -> tuple[Any, Any]:
    """The file's Header and Summary records (`mcap` is untyped here: mypy skips it)."""
    with (_TRF_DIR / file).open("rb") as stream:
        reader = make_reader(stream)
        return reader.get_header(), reader.get_summary()


def _trf_mcap_counts(file: str) -> Counts:
    _header, summary = _trf_summary(file)
    stats = summary.statistics.channel_message_counts
    return {
        channel.topic: (summary.schemas[channel.schema_id].name, stats.get(channel_id, 0))
        for channel_id, channel in summary.channels.items()
    }


def _trf_sqlite(file: str) -> sqlite3.Connection:
    uri = f"file:{_TRF_DIR / file}?mode=ro&immutable=1"
    return sqlite3.connect(uri, uri=True)


def _trf_sqlite_counts(file: str) -> Counts:
    statement = (
        "SELECT t.name, t.type, COUNT(m.id) FROM topics t"
        " LEFT JOIN messages m ON m.topic_id = t.id GROUP BY t.id"
    )
    with _trf_sqlite(file) as conn:
        return {name: (kind, count) for name, kind, count in conn.execute(statement)}


def test_each_file_is_present_and_small_and_the_four_fit_the_total() -> None:
    sizes = {file: (_TRF_DIR / file).stat().st_size for file in FILES}
    assert all(0 < size <= MAX_FILE_BYTES for size in sizes.values()), sizes
    assert sum(sizes.values()) <= MAX_TOTAL_BYTES, sizes
    assert sorted(p.name for p in _TRF_DIR.iterdir()) == sorted([*FILES, "README.md"])


@pytest.mark.parametrize("file", FILES)
def test_each_file_starts_with_its_magic(file: str) -> None:
    magic = MAGIC[file]
    assert (_TRF_DIR / file).read_bytes()[: len(magic)] == magic


@pytest.mark.parametrize(("file", "compression"), [(MCAP_PLAIN, ""), (MCAP_ZSTD, "zstd")])
def test_the_mcap_files_are_ros2_with_their_chunk_compression(file: str, compression: str) -> None:
    header, summary = _trf_summary(file)
    assert header.profile == "ros2"
    assert summary.chunk_indexes, "every message is in a chunk"
    assert {index.compression for index in summary.chunk_indexes} == {compression}


def test_the_sqlite_file_lists_the_five_jazzy_tables() -> None:
    with _trf_sqlite(SQLITE) as conn:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    assert {name for (name,) in rows} == JAZZY_TABLES


def test_the_readme_names_the_recipe_line_and_the_total_of_each_file() -> None:
    recipe = _TRF_RECIPE.read_text(encoding="utf-8")
    files = _trf_readme_files()
    assert sorted(files) == sorted(FILES)
    for file, (command, total) in files.items():
        assert command.startswith("record_bag ") and command in recipe, file
        assert total == sum(count for _type, count in _trf_readme_counts(file).values()), file


@pytest.mark.parametrize("file", FILES)
def test_the_readme_counts_name_only_the_published_topics(file: str) -> None:
    counts = _trf_readme_counts(file)
    assert {topic: kind for topic, (kind, _count) in counts.items()} == PUBLISHED
    assert all(count > 0 for _kind, count in counts.values()), counts


@pytest.mark.parametrize("file", [MCAP_PLAIN, MCAP_ZSTD])
def test_the_readme_counts_are_the_mcap_files_counts(file: str) -> None:
    assert _trf_mcap_counts(file) == _trf_readme_counts(file)


def test_the_readme_counts_are_the_sqlite_files_counts() -> None:
    assert _trf_sqlite_counts(SQLITE) == _trf_readme_counts(SQLITE)


def test_the_readme_says_ci_needs_no_ros_and_how_to_make_the_files_again() -> None:
    text = _TRF_README.read_text(encoding="utf-8")
    assert "CI needs no ROS" in text
    assert "scripts/bench-fixtures/record_bags.sh" in text
