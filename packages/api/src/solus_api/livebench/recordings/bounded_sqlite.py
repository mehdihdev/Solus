"""SOLUSDEV-330 P6: the hardened SQLite opener (P6 spec 1.8).

A recording file that says SQLite is untrusted bytes, and so is its schema: SQLite runs the SQL
a schema holds (a view's query, a generated column, an expression index, a virtual table's
module) when a statement touches it. `open_bounded` opens the file read-only and immutable (no
journal is read or written beside it), sets the length, statement, depth, attach and trigger
limits first, then the PRAGMAs, and a progress handler that aborts a statement past
`SQLITE_STEPS` VM steps since the last row was taken. Then the shape check runs, by this module's
own fixed statements only and before any statement of a caller: the schema rows hold only plain
tables and indexes; the table set is exactly one accepted shape; no table has a hidden or
generated column or lacks a column the shape names; no index is partial or indexes an
expression. Names reach a statement only as bound parameters. Any `sqlite3.Error` is
`unreadable`, and so is every refusal (a file that is not one of the accepted shapes).

The connection keeps the row factory this module sets (it resets the step budget at each row):
a caller does not replace it.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Collection, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Final

from solus_api.livebench.recordings import import_types

logger = logging.getLogger(__name__)

_BS_MIN_VERSION: Final = (3, 37, 0)  # pragma_table_list
_BS_PROGRESS_EVERY: Final = 1000  # VM steps between two calls of the progress handler
_BS_MASTER_ROWS: Final = 64  # schema rows a file may hold (tables and indexes of one shape)
_BS_INTERNAL: Final = "sqlite_"
_BS_COUNTER_TABLE: Final = "sqlite_sequence"
_BS_TABLE_SQL: Final = "CREATE TABLE "
_BS_EXPRESSION_COLUMN: Final = -2
_BS_PRAGMAS: Final = (
    "PRAGMA query_only=1",
    "PRAGMA trusted_schema=OFF",
    "PRAGMA mmap_size=0",
    "PRAGMA cell_size_check=ON",
)
_BS_MASTER: Final = "SELECT type, name, sql FROM sqlite_master"
_BS_TABLES: Final = "SELECT name, type FROM pragma_table_list WHERE schema = 'main'"
_BS_COLUMNS: Final = "SELECT name, hidden FROM pragma_table_xinfo(?)"
_BS_INDEXES: Final = "SELECT name, partial FROM pragma_index_list(?)"
_BS_INDEX_COLUMNS: Final = "SELECT cid FROM pragma_index_xinfo(?)"


class SqliteRefused(Exception):  # noqa: N818 — name fixed by the P6 spec 1.8 (a refusal, not a bug)
    """A file refused. Its words are fixed: a reason, and the bound for `limit_exceeded`."""

    def __init__(
        self, reason: import_types.ImportReason, limit: import_types.ImportLimit | None = None
    ) -> None:
        super().__init__(reason if limit is None else f"{reason}:{limit}")
        self.reason: import_types.ImportReason = reason
        self.limit: import_types.ImportLimit | None = limit


class _BsSteps:
    """The progress handler's budget: VM steps since the last row was taken."""

    __slots__ = ("budget", "spent")

    def __init__(self, budget: int) -> None:
        self.budget = budget
        self.spent = 0

    def tick(self) -> int:
        self.spent += _BS_PROGRESS_EVERY
        return 1 if self.spent > self.budget else 0

    def row(self, _cursor: sqlite3.Cursor, row: tuple[object, ...]) -> tuple[object, ...]:
        self.spent = 0
        return row


def _bs_need(ok: bool) -> None:
    if not ok:
        raise SqliteRefused("unreadable")


def _bs_master_row(kind: object, name: object, sql: object) -> bool:
    if not isinstance(name, str) or kind not in ("table", "index"):
        return False
    if name.lower().startswith(_BS_INTERNAL) and name != _BS_COUNTER_TABLE:
        return False
    return kind == "index" or (isinstance(sql, str) and sql.startswith(_BS_TABLE_SQL))


def _bs_master_sound(rows: Iterable[Sequence[object]]) -> bool:
    """The schema rows hold only plain tables (a virtual table is listed as type `table`, so its
    SQL is read) and indexes, no internal name but the counter table, and at most 64 rows."""
    for count, (kind, name, sql) in enumerate(rows, start=1):
        if count > _BS_MASTER_ROWS or not _bs_master_row(kind, name, sql):
            return False
    return True


def _bs_table_shape(
    rows: Iterable[Sequence[object]], tables: Collection[Mapping[str, frozenset[str]]]
) -> Mapping[str, frozenset[str]] | None:
    """The accepted shape whose table names are exactly the file's (internal names left out),
    every one an ordinary table; None for any other file."""
    names: set[str] = set()
    for name, kind in rows:
        if not isinstance(name, str):
            return None
        if name.lower().startswith(_BS_INTERNAL):
            continue
        if kind != "table":
            return None
        names.add(name)
    return next((shape for shape in tables if set(shape) == names), None)


def _bs_table_sound(conn: sqlite3.Connection, table: str, columns: frozenset[str]) -> None:
    """No hidden or generated column, the shape's columns present, no partial or expression
    index."""
    found = conn.execute(_BS_COLUMNS, (table,)).fetchall()
    _bs_need(all(hidden == 0 for _name, hidden in found))
    _bs_need(columns <= {name for name, _hidden in found})
    for index, partial in conn.execute(_BS_INDEXES, (table,)).fetchall():
        _bs_need(partial == 0)
        cids = conn.execute(_BS_INDEX_COLUMNS, (index,)).fetchall()
        _bs_need(all(cid != _BS_EXPRESSION_COLUMN for (cid,) in cids))


def _bs_shape_check(
    conn: sqlite3.Connection, tables: Collection[Mapping[str, frozenset[str]]]
) -> None:
    _bs_need(_bs_master_sound(conn.execute(_BS_MASTER)))
    shape = _bs_table_shape(conn.execute(_BS_TABLES).fetchall(), tables)
    _bs_need(shape is not None)
    for table, columns in sorted((shape or {}).items()):
        _bs_table_sound(conn, table, columns)


def _bs_harden(conn: sqlite3.Connection) -> _BsSteps:
    limits = (
        (sqlite3.SQLITE_LIMIT_LENGTH, import_types.MAX_MESSAGE_BYTES),
        (sqlite3.SQLITE_LIMIT_SQL_LENGTH, import_types.SQLITE_SQL_BYTES),
        (sqlite3.SQLITE_LIMIT_EXPR_DEPTH, import_types.SQLITE_EXPR_DEPTH),
        (sqlite3.SQLITE_LIMIT_ATTACHED, 0),
        (sqlite3.SQLITE_LIMIT_TRIGGER_DEPTH, 0),
    )
    for limit, value in limits:
        conn.setlimit(limit, value)
    for pragma in _BS_PRAGMAS:
        conn.execute(pragma)
    steps = _BsSteps(import_types.SQLITE_STEPS)
    conn.set_progress_handler(steps.tick, _BS_PROGRESS_EVERY)
    conn.row_factory = steps.row
    return steps


def _bs_unreadable(exc: sqlite3.Error) -> SqliteRefused:
    logger.info("recording file unreadable: error=%s", type(exc).__name__)
    return SqliteRefused("unreadable")


def open_bounded(
    path: Path, tables: Collection[Mapping[str, frozenset[str]]]
) -> sqlite3.Connection:
    """The file at `path`, read-only, bounded and of one of the accepted shapes (each a table
    name mapped to the columns the caller reads; other plain columns allowed); else
    `SqliteRefused`."""
    _bs_need(sqlite3.sqlite_version_info >= _BS_MIN_VERSION)
    uri = f"{path.absolute().as_uri()}?mode=ro&immutable=1"
    try:
        conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
    except sqlite3.Error as exc:
        raise _bs_unreadable(exc) from None
    try:
        steps = _bs_harden(conn)
        _bs_shape_check(conn, tables)
    except SqliteRefused:
        conn.close()
        raise
    except sqlite3.Error as exc:
        conn.close()
        raise _bs_unreadable(exc) from None
    steps.spent = 0
    return conn
