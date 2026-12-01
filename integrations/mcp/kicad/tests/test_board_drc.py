"""check_board_drc: bounded kicad-cli DRC over a private snapshot; never writes the design."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from board_support import EMPTY_BOARD, install_fake_cli  # isort: skip
from solus.cli_detect import detect_kicad_cli
from solus.development.board_drc import MAX_LISTED, check_board_drc
from solus.development.models import DevelopmentError, fingerprint

BOARD = "proj/b.kicad_pcb"


def item(description: str = "Pad 1 of R1", x: float = 1.0, y: float = 2.0) -> dict[str, Any]:
    return {"description": description, "pos": {"x": x, "y": y}, "uuid": "u"}


def violation(severity: str = "error", kind: str = "clearance", count: int = 1) -> dict[str, Any]:
    return {
        "type": kind,
        "severity": severity,
        "description": f"{kind} problem",
        "items": [item() for _ in range(count)],
    }


def report(**sections: Any) -> str:
    body: dict[str, Any] = {
        "coordinate_units": "mm",
        "included_severities": ["error", "warning"],
        "violations": [],
        "unconnected_items": [],
        "schematic_parity": [],
        **sections,
    }
    return json.dumps(body)


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    ws = tmp_path / "ws"
    (ws / "proj").mkdir(parents=True)
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(ws))
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))
    monkeypatch.delenv("KICAD_CLI_PATH", raising=False)
    detect_kicad_cli.cache_clear()
    (ws / BOARD).write_bytes(EMPTY_BOARD)
    yield ws
    detect_kicad_cli.cache_clear()


def use(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, text: str, mode: str = "noop") -> Path:
    cli, record = install_fake_cli(tmp_path / "bin", mode=mode, report=text)
    monkeypatch.setenv("KICAD_CLI_PATH", str(cli))
    detect_kicad_cli.cache_clear()
    return record


def test_a_clean_board_passes(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use(monkeypatch, tmp_path, report())
    result = check_board_drc(BOARD)
    assert result["checked"] is True and result["passed"] is True
    assert (result["errors"], result["warnings"], result["unconnected"]) == (0, 0, 0)
    assert result["fingerprint"] == fingerprint(EMPTY_BOARD) and result["degraded"] is False


def test_counts_and_a_bounded_violation_list(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use(
        monkeypatch,
        tmp_path,
        report(
            violations=[violation("error"), violation("warning", "silk_overlap")]
            + [violation("error", "hole_clearance")] * 60,
            unconnected_items=[violation("error", "unconnected_items")],
        ),
    )
    result = check_board_drc(BOARD)
    assert result["passed"] is False
    assert (result["errors"], result["warnings"], result["unconnected"]) == (61, 1, 1)
    assert len(result["violations"]) == MAX_LISTED and result["violations_truncated"] is True
    first = result["violations"][0]
    assert first["severity"] == "error" and first["type"] == "clearance"
    assert first["items"] == [{"description": "Pad 1 of R1", "x_mm": 1.0, "y_mm": 2.0}]


def test_unconnected_and_parity_findings_fail_the_check(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use(
        monkeypatch,
        tmp_path,
        report(
            unconnected_items=[violation("error", "unconnected_items")],
            schematic_parity=[violation("warning", "footprint_missing")],
        ),
    )
    result = check_board_drc(BOARD)
    assert result["passed"] is False and result["unconnected"] == 1
    assert result["parity_violations"] == 1


def test_the_argv_is_fixed_never_saves_and_reads_a_private_copy(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (workspace / "proj" / "b.kicad_sch").write_bytes(b'(kicad_sch (uuid "s"))')
    record = use(monkeypatch, tmp_path, report())
    check_board_drc(BOARD)
    argv = json.loads(record.read_text())
    assert argv[:2] == ["pcb", "drc"]
    assert "--refill-zones" in argv and "--schematic-parity" in argv
    assert "--save-board" not in argv and "--format" in argv and "json" in argv
    assert not Path(argv[-1]).is_relative_to(workspace) and Path(argv[-1]).name == "b.kicad_pcb"
    assert (workspace / BOARD).read_bytes() == EMPTY_BOARD


def test_parity_is_only_requested_when_a_schematic_exists(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = use(monkeypatch, tmp_path, report())
    result = check_board_drc(BOARD)
    assert "--schematic-parity" not in json.loads(record.read_text())
    assert result["schematic_parity_checked"] is False


def test_no_cli_is_degraded_never_a_pass(workspace: Path) -> None:
    result = check_board_drc(BOARD)
    assert result["checked"] is False and result["passed"] is None and result["degraded"] is True
    assert result["reason"] == "cli_unavailable"


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        json.dumps({"coordinate_units": "in", "violations": []}),
        report(violations=[{"severity": "bogus", "description": "x", "items": []}]),
        report(violations=[{"severity": "error", "description": "x\n", "items": []}]),
        report(violations=[{"severity": "error", "description": "x", "items": [{"pos": {}}]}]),
        report(violations="many"),
    ],
)
def test_an_unreadable_report_is_degraded(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, text: str
) -> None:
    use(monkeypatch, tmp_path, text)
    result = check_board_drc(BOARD)
    assert result["checked"] is False and result["reason"] == "cli_failed"


def test_a_failing_cli_is_degraded(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use(monkeypatch, tmp_path, report(), mode="fail")
    assert check_board_drc(BOARD)["reason"] == "cli_failed"


def test_a_board_changed_during_the_check_is_stale(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from solus.development import board_drc, board_snapshot

    use(monkeypatch, tmp_path, report())
    real = board_snapshot.run_cli

    def race(cli: str, argv: list[str], timeout: float) -> bool:
        (workspace / BOARD).write_bytes(EMPTY_BOARD + b" ")
        return real(cli, argv, timeout)

    monkeypatch.setattr(board_drc, "run_cli", race)
    assert check_board_drc(BOARD)["reason"] == "stale_plan"


@pytest.mark.parametrize("path", ["../b.kicad_pcb", "proj/b.kicad_sch", "proj/none.kicad_pcb", 3])
def test_paths_are_validated(workspace: Path, path: Any) -> None:
    with pytest.raises(DevelopmentError):
        check_board_drc(path)
