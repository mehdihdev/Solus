"""Ratchet: a finding entity is written in exactly one place, `graph/findings.py` (SOLUSDEV-330
P1-18). A bench tool, a rule or a run that wants a finding goes through the writer, which dedups,
scopes and stamps it; a second `kind=kinds.FINDING` would bypass all three."""

from __future__ import annotations

import re
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[1] / "src" / "solus_api"
ALLOWED = {"graph/findings.py"}
# An assignment, not a comparison: the `=` is not the second half of `==`, `!=`, `<=`, `>=` and
# is not followed by another `=`. The constant under any qualifier or none (`FINDING`,
# `graph_kinds.FINDING`, `solus_api.graph.kinds.FINDING`), and not a longer name (`FINDING_X`).
_PATTERN = re.compile(r"kind\s*(?<![=!<>])=(?!=)\s*(?:(?:\w+\.)*FINDING\b|[\"']finding[\"'])")
_SKIPPED = {"tests", "migrations"}


def finding_writer_offenders(root: Path) -> list[str]:
    return [
        f"{path.relative_to(root).as_posix()}:{match.group(0).strip()}"
        for path in sorted(root.rglob("*.py"))
        if path.relative_to(root).parts[0] not in _SKIPPED
        and path.relative_to(root).as_posix() not in ALLOWED
        for match in _PATTERN.finditer(path.read_text(encoding="utf-8"))
    ]


def test_only_the_finding_writer_constructs_a_finding_entity() -> None:
    assert all((SRC_ROOT / allowed).is_file() for allowed in ALLOWED)
    assert finding_writer_offenders(SRC_ROOT) == []


def test_ratchet_catches_an_injected_construction_and_not_a_comparison(tmp_path: Path) -> None:
    (tmp_path / "graph").mkdir()
    (tmp_path / "graph" / "findings.py").write_text("row = GraphEntity(kind=kinds.FINDING)\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text("row = GraphEntity(kind=kinds.FINDING)\n")
    (tmp_path / "migrations").mkdir()
    (tmp_path / "migrations" / "m.py").write_text("row = GraphEntity(kind='finding')\n")
    (tmp_path / "rogue.py").write_text("row = GraphEntity(kind=kinds.FINDING, name='x')\n")
    (tmp_path / "quoted.py").write_text('row = GraphEntity(kind = "finding")\n')
    # the constant imported bare, through an alias, or fully qualified is the same writer
    (tmp_path / "rogue_bare.py").write_text("row = GraphEntity(kind=FINDING, name='x')\n")
    (tmp_path / "rogue_alias.py").write_text("row = GraphEntity(kind=graph_kinds.FINDING)\n")
    (tmp_path / "rogue_full.py").write_text(
        "row = GraphEntity(kind=solus_api.graph.kinds.FINDING)\n"
    )
    (tmp_path / "reads.py").write_text(
        "a = select(GraphEntity).where(GraphEntity.kind == kinds.FINDING)\n"
        "b = row.kind != 'finding'\n"
        "c = row.kind=='finding'\n"
        "d = GraphEntity(kind=kinds.PART)\n"
        "e = row.kind != FINDING\n"
        "f = GraphEntity(kind=kinds.FINDING_GROUP)\n"
    )
    assert finding_writer_offenders(tmp_path) == [
        'quoted.py:kind = "finding"',
        "rogue.py:kind=kinds.FINDING",
        "rogue_alias.py:kind=graph_kinds.FINDING",
        "rogue_bare.py:kind=FINDING",
        "rogue_full.py:kind=solus_api.graph.kinds.FINDING",
    ]
