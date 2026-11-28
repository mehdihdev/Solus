"""SOLUSDEV-330 P6-05: the hardened SQLite opener (P6 spec 1.8).

Files are built here, in `tmp_path`, with the standard library's `sqlite3`, plus the committed
`.db3` of `fixtures/recordings/` when it is present. The opener's own statements are watched
through a trace callback set on the connection it makes; every refusal is a `SqliteRefused` of
fixed words, raised before any statement but the opener's. No database server is touched.
"""

from __future__ import annotations

import json
import logging
import random
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from solus_api.core.logging import _ConsoleFormatter
from solus_api.livebench.recordings import bounded_sqlite, import_types
from solus_api.livebench.recordings.bounded_sqlite import SqliteRefused, open_bounded

_TBS_CONNECT = sqlite3.connect  # the files are made with the real one, before any spy
_TBS_FIXTURE = Path(__file__).parent / "fixtures" / "recordings" / "bench_sqlite.db3"
_TBS_TOPICS = (
    "CREATE TABLE topics(id INTEGER PRIMARY KEY,name TEXT NOT NULL,type TEXT NOT NULL,"
    "serialization_format TEXT NOT NULL,offered_qos_profiles TEXT NOT NULL)"
)
_TBS_MESSAGES = (
    "CREATE TABLE messages(id INTEGER PRIMARY KEY,topic_id INTEGER NOT NULL,"
    "timestamp INTEGER NOT NULL, data BLOB NOT NULL)"
)
_TBS_INDEX = "CREATE INDEX timestamp_idx ON messages (timestamp ASC)"
_TBS_OLDER = {
    "topics": frozenset({"id", "name", "type", "serialization_format"}),
    "messages": frozenset({"id", "topic_id", "timestamp", "data"}),
}
_TBS_JAZZY = {
    **_TBS_OLDER,
    "message_definitions": frozenset({"topic_type", "encoding", "encoded_message_definition"}),
    "schema": frozenset(),
    "metadata": frozenset(),
}
_TBS_SHAPES = (_TBS_JAZZY, _TBS_OLDER)
#: the opener's own fixed statements, in the order it runs them after its PRAGMAs
_TBS_MASTER = "SELECT type, name, sql FROM sqlite_master"
_TBS_TABLES = "SELECT name, type FROM pragma_table_list WHERE schema = 'main'"
_TBS_COLUMNS = "SELECT name, hidden FROM pragma_table_xinfo("
_TBS_INDEXES = "SELECT name, partial FROM pragma_index_list("
_TBS_INDEX_COLUMNS = "SELECT cid FROM pragma_index_xinfo("


def _tbs_make(tmp_path: Path, *statements: str, name: str = "x.db3") -> Path:
    path = tmp_path / name
    conn = _TBS_CONNECT(path)
    try:
        for statement in statements:
            conn.execute(statement)
        conn.commit()
    finally:
        conn.close()
    return path


def _tbs_older(tmp_path: Path, *extra: str, messages: int = 3, name: str = "x.db3") -> Path:
    """A file of the older shape (topics, messages and the time index) with `messages` rows."""
    path = _tbs_make(tmp_path, _TBS_TOPICS, _TBS_MESSAGES, _TBS_INDEX, *extra, name=name)
    conn = _TBS_CONNECT(path)
    try:
        conn.execute("INSERT INTO topics VALUES (1, '/thing', 'pkg/Thing', 'bin', '')")
        rows = [(i + 1, 1, 1000 - i, bytes([i % 256]) * 200) for i in range(messages)]
        conn.executemany("INSERT INTO messages VALUES (?, ?, ?, ?)", rows)
        conn.commit()
    finally:
        conn.close()
    return path


@pytest.fixture
def _tbs_trace(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Every statement text the opener's connection runs (SQLite's own `--` lines left out)."""
    seen: list[str] = []

    def spy(*args: object, **kwargs: object) -> sqlite3.Connection:
        conn: sqlite3.Connection = _TBS_CONNECT(*args, **kwargs)  # type: ignore[call-overload]
        conn.set_trace_callback(seen.append)
        return conn

    monkeypatch.setattr(sqlite3, "connect", spy)
    yield seen


def _tbs_after_pragmas(seen: list[str]) -> list[str]:
    texts = [text for text in seen if not text.startswith("--")]
    last = max(i for i, text in enumerate(texts) if text.startswith("PRAGMA "))
    return texts[last + 1 :]


def _tbs_refused(path: Path, shapes: tuple[dict[str, frozenset[str]], ...] = _TBS_SHAPES) -> None:
    with pytest.raises(SqliteRefused) as info:
        open_bounded(path, shapes)
    assert (info.value.reason, info.value.limit) == ("unreadable", None)
    assert str(info.value) == "unreadable"


def _tbs_only_the_openers(texts: list[str]) -> None:
    allowed = (_TBS_MASTER, _TBS_TABLES, _TBS_COLUMNS, _TBS_INDEXES, _TBS_INDEX_COLUMNS)
    assert texts
    assert texts[0] == _TBS_MASTER
    assert all(text.startswith(allowed) for text in texts), texts


# ── files that open ─────────────────────────────────────────────────────────────────────────
def test_a_file_of_an_accepted_shape_opens_after_only_the_openers_statements(
    tmp_path: Path, _tbs_trace: list[str]
) -> None:
    conn = open_bounded(_tbs_older(tmp_path), _TBS_SHAPES)
    try:
        texts = _tbs_after_pragmas(_tbs_trace)
        assert texts == [
            _TBS_MASTER,
            _TBS_TABLES,
            "SELECT name, hidden FROM pragma_table_xinfo('messages')",
            "SELECT name, partial FROM pragma_index_list('messages')",
            "SELECT cid FROM pragma_index_xinfo('timestamp_idx')",
            "SELECT name, hidden FROM pragma_table_xinfo('topics')",
            "SELECT name, partial FROM pragma_index_list('topics')",
        ]
        assert conn.execute("SELECT count(*) FROM messages").fetchone() == (3,)
        assert conn.execute("PRAGMA query_only").fetchone() == (1,)
        assert conn.execute("PRAGMA trusted_schema").fetchone() == (0,)
        assert conn.getlimit(sqlite3.SQLITE_LIMIT_LENGTH) == import_types.MAX_MESSAGE_BYTES
        assert conn.getlimit(sqlite3.SQLITE_LIMIT_ATTACHED) == 0
    finally:
        conn.close()


def test_a_counter_table_of_the_library_is_accepted(tmp_path: Path) -> None:
    counted = _TBS_MESSAGES.replace(
        "id INTEGER PRIMARY KEY", "id INTEGER PRIMARY KEY AUTOINCREMENT"
    )
    path = _tbs_make(tmp_path, _TBS_TOPICS, counted)
    open_bounded(path, _TBS_SHAPES).close()


def test_a_path_with_uri_characters_opens(tmp_path: Path) -> None:
    open_bounded(_tbs_older(tmp_path, name="a?b#c %d.db3"), _TBS_SHAPES).close()


def test_the_committed_bag_opens_under_the_limits() -> None:
    if not _TBS_FIXTURE.exists():
        pytest.skip("the committed fixture bags (P6-10) are not in this checkout")
    conn = open_bounded(_TBS_FIXTURE, _TBS_SHAPES)
    try:
        assert conn.getlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH) == import_types.SQLITE_EXPR_DEPTH
        assert conn.getlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH) == import_types.SQLITE_SQL_BYTES
        assert conn.execute("SELECT count(*) FROM messages").fetchone() == (2292,)
        assert conn.execute("SELECT count(*) FROM topics").fetchone() == (8,)
    finally:
        conn.close()


# ── refused by the shape check ──────────────────────────────────────────────────────────────
_TBS_RECURSIVE_VIEW = (
    "CREATE VIEW messages AS WITH RECURSIVE c(id, topic_id, timestamp, data) AS "
    "(SELECT 1, 1, 1, x'00' UNION ALL SELECT id + 1, 1, 1, x'00' FROM c) SELECT * FROM c"
)
_TBS_GENERATED = _TBS_MESSAGES.replace(
    "data BLOB NOT NULL", "data BLOB NOT NULL, twice INTEGER GENERATED ALWAYS AS (timestamp * 2)"
)


def _tbs_compiled(option: str) -> bool:
    conn = _TBS_CONNECT(":memory:")
    try:
        return any(row[0] == option for row in conn.execute("PRAGMA compile_options"))
    finally:
        conn.close()


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda p: _tbs_older(p, "CREATE TABLE extra(x)"), id="extra-table"),
        pytest.param(lambda p: _tbs_make(p, _TBS_TOPICS, _TBS_RECURSIVE_VIEW), id="view"),
        pytest.param(
            lambda p: _tbs_older(p, "CREATE TRIGGER t AFTER INSERT ON topics BEGIN SELECT 1; END"),
            id="trigger",
        ),
        pytest.param(lambda p: _tbs_make(p, _TBS_TOPICS, _TBS_GENERATED), id="generated-column"),
        pytest.param(
            lambda p: _tbs_older(p, "CREATE INDEX e ON messages (timestamp + 1)"), id="expression"
        ),
        pytest.param(
            lambda p: _tbs_older(p, "CREATE INDEX q ON messages (timestamp) WHERE topic_id > 0"),
            id="partial-index",
        ),
        pytest.param(lambda p: _tbs_make(p, _TBS_TOPICS), id="another-shape"),
        pytest.param(
            lambda p: _tbs_make(p, _TBS_TOPICS, _TBS_MESSAGES.replace(", data BLOB NOT NULL", "")),
            id="missing-column",
        ),
        pytest.param(
            lambda p: _tbs_make(
                p, _TBS_TOPICS.replace("name TEXT NOT NULL", "name TEXT UNIQUE"), _TBS_MESSAGES
            ),
            id="internal-name",
        ),
    ],
)
def test_a_file_of_another_shape_is_refused_before_any_other_statement(
    tmp_path: Path, _tbs_trace: list[str], build: Callable[[Path], Path]
) -> None:
    path = build(tmp_path)
    _tbs_refused(path)
    _tbs_only_the_openers(_tbs_after_pragmas(_tbs_trace))


@pytest.mark.parametrize(
    ("option", "statement"),
    [
        ("ENABLE_FTS5", "CREATE VIRTUAL TABLE messages USING fts5(id, topic_id, timestamp, data)"),
        ("ENABLE_DBSTAT_VTAB", "CREATE VIRTUAL TABLE messages USING dbstat"),
    ],
)
def test_a_virtual_table_under_an_accepted_name_is_refused_at_the_first_statement(
    tmp_path: Path, _tbs_trace: list[str], option: str, statement: str
) -> None:
    if not _tbs_compiled(option):
        pytest.skip(f"this SQLite is built without {option}")
    path = _tbs_make(tmp_path, _TBS_TOPICS, statement)
    _tbs_refused(path)
    assert _tbs_after_pragmas(_tbs_trace) == [_TBS_MASTER]


@pytest.mark.parametrize(
    ("row", "sound"),
    [
        (("table", "messages", "CREATE TABLE messages(id INTEGER PRIMARY KEY)"), True),
        (("index", "timestamp_idx", "CREATE INDEX timestamp_idx ON messages (timestamp)"), True),
        (("table", "sqlite_sequence", "CREATE TABLE sqlite_sequence(name,seq)"), True),
        (("table", "messages", "CREATE VIRTUAL TABLE messages USING dbstat"), False),
        (("table", "messages", None), False),
        (("view", "messages", "CREATE VIEW messages AS SELECT 1"), False),
        (("trigger", "t", "CREATE TRIGGER t AFTER INSERT ON topics BEGIN SELECT 1; END"), False),
        (("table", "sqlite_stat1", "CREATE TABLE sqlite_stat1(tbl,idx,stat)"), False),
        (("index", "SQLITE_autoindex_topics_1", None), False),
        (("table", 7, "CREATE TABLE x(y)"), False),
    ],
)
def test_the_schema_rows_rule(row: tuple[object, object, object], sound: bool) -> None:
    assert bounded_sqlite._bs_master_sound([row]) is sound


def test_the_schema_rows_rule_bounds_the_rows() -> None:
    row = ("index", "i", "CREATE INDEX i ON messages (timestamp)")
    assert bounded_sqlite._bs_master_sound([row] * 64)
    assert not bounded_sqlite._bs_master_sound([row] * 65)


@pytest.mark.parametrize(
    ("rows", "shape"),
    [
        ([("topics", "table"), ("messages", "table"), ("sqlite_schema", "table")], _TBS_OLDER),
        ([("topics", "table"), ("messages", "table"), ("sqlite_sequence", "table")], _TBS_OLDER),
        ([(name, "table") for name in _TBS_JAZZY], _TBS_JAZZY),
        ([("topics", "table"), ("messages", "virtual")], None),
        ([("topics", "table"), ("messages", "table"), ("messages_data", "shadow")], None),
        ([("topics", "table"), ("messages", "view")], None),
        ([("topics", "table")], None),
        ([("topics", "table"), ("Messages", "table")], None),
    ],
)
def test_the_table_list_rule(
    rows: list[tuple[object, object]], shape: dict[str, frozenset[str]] | None
) -> None:
    assert bounded_sqlite._bs_table_shape(rows, _TBS_SHAPES) == shape


# ── bounds on what the connection reads ─────────────────────────────────────────────────────
def test_a_blob_past_the_length_limit_is_refused(tmp_path: Path) -> None:
    path = _tbs_make(tmp_path, _TBS_TOPICS, _TBS_MESSAGES)
    conn = _TBS_CONNECT(path)
    big, fits = import_types.MAX_MESSAGE_BYTES + 1, import_types.MAX_MESSAGE_BYTES
    conn.executemany(
        "INSERT INTO messages VALUES (?, 1, ?, zeroblob(?))", [(1, 1, fits), (2, 2, big)]
    )
    conn.commit()
    conn.close()
    bounded = open_bounded(path, _TBS_SHAPES)
    try:
        assert len(bounded.execute("SELECT data FROM messages WHERE id = 1").fetchone()[0]) == fits
        with pytest.raises(sqlite3.Error):
            bounded.execute("SELECT data FROM messages WHERE id = 2").fetchone()
    finally:
        bounded.close()


_TBS_COUNT = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < ?) "


def test_a_statement_past_the_step_budget_is_aborted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(import_types, "SQLITE_STEPS", 100_000)
    conn = open_bounded(_tbs_older(tmp_path), _TBS_SHAPES)
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute(_TBS_COUNT + "SELECT count(*) FROM c", (10_000_000,)).fetchone()
        rows = conn.execute(_TBS_COUNT + "SELECT x FROM c", (200_000,))
        assert sum(1 for _ in rows) == 200_000  # the budget runs between rows, not per statement
    finally:
        conn.close()


def test_a_corrupt_schema_page_is_unreadable(tmp_path: Path) -> None:
    path = _tbs_older(tmp_path)
    data = bytearray(path.read_bytes())
    data[4096 - 700 : 4096] = b"\xff" * 700
    path.write_bytes(bytes(data))
    _tbs_refused(path)


def test_flipped_pages_are_refused_or_fail_as_sqlite_errors(tmp_path: Path) -> None:
    sound = _tbs_older(tmp_path, messages=400).read_bytes()
    rng = random.Random(605)
    for i in range(40):
        data = bytearray(sound)
        at = rng.randrange(0, len(data) - 64)
        data[at : at + 64] = rng.randbytes(64)
        path = tmp_path / f"flip{i}.db3"
        path.write_bytes(bytes(data))
        try:
            conn = open_bounded(path, _TBS_SHAPES)
        except SqliteRefused as exc:
            assert exc.reason == "unreadable"
            continue
        try:
            conn.execute(
                "SELECT id, topic_id, timestamp, data FROM messages ORDER BY timestamp"
            ).fetchall()
        except sqlite3.Error:
            pass
        finally:
            conn.close()


@pytest.mark.parametrize(
    "data", [b"", b"SQLite format 3\x00" + b"\x00" * 200, b"not a file at all"]
)
def test_a_file_sqlite_cannot_read_is_unreadable(tmp_path: Path, data: bytes) -> None:
    path = tmp_path / "x.db3"
    path.write_bytes(data)
    _tbs_refused(path)


def test_a_missing_file_is_unreadable(tmp_path: Path) -> None:
    _tbs_refused(tmp_path / "absent.db3")
    assert list(tmp_path.iterdir()) == []


def test_the_unreadable_line_carries_the_error_type_never_its_text_through_the_sink(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=bounded_sqlite.__name__)

    refused = bounded_sqlite._bs_unreadable(sqlite3.DatabaseError("file is secret-text"))

    assert refused.reason == "unreadable"
    sink = _ConsoleFormatter()
    said = [json.loads(sink.format(r))["message"] for r in caplog.records]
    assert said == ["recording file unreadable: error=DatabaseError"]
    assert "secret-text" not in caplog.text


def test_the_connection_writes_nothing_and_attaches_nothing(tmp_path: Path) -> None:
    path = _tbs_older(tmp_path)
    conn = open_bounded(path, _TBS_SHAPES)
    try:
        with pytest.raises(sqlite3.Error):
            conn.execute("INSERT INTO topics VALUES (2, '/b', 'pkg/B', 'bin', '')")
        with pytest.raises(sqlite3.Error):
            conn.execute("ATTACH DATABASE ':memory:' AS other")
        conn.execute("SELECT * FROM messages ORDER BY timestamp").fetchall()
    finally:
        conn.close()
    assert [p.name for p in tmp_path.iterdir()] == ["x.db3"]
