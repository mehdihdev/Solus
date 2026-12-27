"""SOLUSDEV-341 (ADR-048): `simulate_circuit` as registered, the re-run after an edit, and how
engine output is distrusted."""

import inspect
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import create_model

from board_support import EMPTY_BOARD  # isort: skip
from test_circuit_simulation import breakout, i2c_bench, track, two_resistors  # isort: skip
from test_overlay_support import FakeMCP  # isort: skip

from solus.development.board_outline import set_board_outline
from solus.development.common import finish
from solus.development.models import DevelopmentError, fingerprint
from solus.development.plan import MutationPlan
from solus.development.schematic import create_schematic, get_schematic_geometry
from solus.development_registration import DESCRIPTIONS
from solus.registration import register_allowlisted_tools
from solus.simulation import engines, tool
from solus.simulation.bench import BENCH_SCHEMA, parse_bench
from solus.simulation.netlist import read_netlist

SCHEMATIC = "sensor/sensor.kicad_sch"
BOARD = "sensor/sensor.kicad_pcb"


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(tmp_path))
    monkeypatch.setattr("solus.development.live_kicad.open_sheet_editor", lambda *_: None)
    (tmp_path / "sensor").mkdir()
    create_schematic(SCHEMATIC, "Sensor", True)
    tool.forget()
    yield tmp_path
    tool.forget()


@pytest.fixture
def drawn(monkeypatch: pytest.MonkeyPatch) -> Callable[[bytes], None]:
    """What KiCad would export for the schematic, without running KiCad."""

    def draw(xml: bytes) -> None:
        monkeypatch.setattr(tool, "_netlist", lambda *_: read_netlist(xml))

    return draw


def edit(root: Path, path: str = SCHEMATIC, dry_run: bool = False) -> dict[str, Any]:
    """A real write through the one place every design write ends."""
    original = (root / path).read_bytes()
    proposed = original.rstrip()[:-1] + b"\n)\n"
    return finish(MutationPlan.build(path, original, proposed, {"op": "x"}, []), dry_run, [])


needs_an_engine = pytest.mark.skipif(not engines.installed(), reason="no simulator here")


# ── registration ────────────────────────────────────────────────────────────────────────────


def test_the_cloud_accepts_the_tool() -> None:
    """The bridge refuses a schema with a `$ref` and cuts a description at 500 characters."""
    server = FakeMCP()
    register_allowlisted_tools(server)
    assert "simulate_circuit" in server.tools
    assert len(DESCRIPTIONS["simulate_circuit"]) <= 500
    # As solus/strict_tool.py builds the advertised schema; fastmcp itself is not a test dependency.
    fields: dict[str, Any] = {
        name: (parameter.annotation, ... if name == "schematic_path" else parameter.default)
        for name, parameter in inspect.signature(tool.simulate_circuit).parameters.items()
    }
    model = create_model("Arguments", **fields)
    schema = json.dumps(model.model_json_schema())
    assert "$ref" not in schema and "$defs" not in schema
    assert "supplies" in schema and len(schema) < 32_000


def test_the_schema_and_the_validator_name_the_same_fields() -> None:
    parsed = parse_bench(i2c_bench())
    named = set(BENCH_SCHEMA["properties"])
    assert named == set(parsed.__dataclass_fields__) - {"step_s"}


# ── the tool ────────────────────────────────────────────────────────────────────────────────


def test_a_bench_is_needed_once(workspace: Path, drawn: Callable[[bytes], None]) -> None:
    drawn(breakout("1k"))
    with pytest.raises(DevelopmentError, match="invalid_bench: bench is needed"):
        tool.simulate_circuit(SCHEMATIC)


@pytest.mark.parametrize(
    "path", ["../out.kicad_sch", "/etc/x.kicad_sch", "sensor/sensor.kicad_pcb"]
)
def test_a_path_outside_the_workspace_is_refused(workspace: Path, path: str) -> None:
    with pytest.raises(DevelopmentError, match="path_escapes_workspace"):
        tool.simulate_circuit(path, i2c_bench())


def test_without_kicad_the_schematic_is_not_guessed(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tool, "detect_kicad_cli", lambda: None)
    with pytest.raises(DevelopmentError, match="cli_failed"):
        tool.simulate_circuit(SCHEMATIC, i2c_bench())


@needs_an_engine
def test_the_trace_covers_what_was_checked(workspace: Path, drawn: Callable[[bytes], None]) -> None:
    drawn(breakout("1k"))
    result = tool.simulate_circuit(SCHEMATIC, i2c_bench(), include_trace=True)
    series = {row["label"]: row["points"] for row in result["trace"]["series"]}
    assert set(series) == {"/SDA", "+3V3"}
    assert all(20 < len(points) <= 320 for points in series.values())
    assert max(volts for _, volts in series["/SDA"]) == pytest.approx(3.3, abs=0.05)
    assert min(volts for _, volts in series["/SDA"]) < 0.3
    assert "trace" not in tool.simulate_circuit(SCHEMATIC)


# ── the re-run after an edit ────────────────────────────────────────────────────────────────


@needs_an_engine
def test_an_edit_that_breaks_the_circuit_says_so(
    workspace: Path, drawn: Callable[[bytes], None]
) -> None:
    drawn(breakout("1k"))
    assert "simulation" not in edit(workspace)  # no bench yet
    assert tool.simulate_circuit(SCHEMATIC, i2c_bench())["status"] == "pass"
    drawn(breakout("10k"))
    result = edit(workspace)
    assert next(iter(result)) == "simulation"
    assert result["changed"] is True
    assert result["simulation"]["status"] == "fail"
    failed = [row["name"] for row in result["simulation"]["checks"] if row["status"] == "fail"]
    assert failed == ["SDA rise"]


@needs_an_engine
def test_a_tried_value_is_never_mistaken_for_the_schematics_own(
    workspace: Path, drawn: Callable[[bytes], None]
) -> None:
    """The trial passed, so every later edit reported a pass on a schematic still wrong."""
    drawn(breakout("10k"))
    tried = tool.simulate_circuit(SCHEMATIC, i2c_bench(values={"R1": "1k"}))
    assert (tried["status"], tried["tried_values"]) == ("pass", {"R1": "1k"})
    assert edit(workspace)["simulation"]["status"] == "fail"
    again = tool.simulate_circuit(SCHEMATIC)
    assert again["status"] == "fail" and "tried_values" not in again


def test_a_preview_simulates_nothing(workspace: Path, drawn: Callable[[bytes], None]) -> None:
    drawn(breakout("1k"))
    tool._remember(SCHEMATIC, parse_bench(i2c_bench()), None)
    assert "simulation" not in edit(workspace, dry_run=True)


def test_a_failed_re_run_never_fails_the_edit(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool._remember(SCHEMATIC, parse_bench(i2c_bench()), "ngspice")

    def broken(*_: Any) -> Any:
        raise RuntimeError("secret design text")

    monkeypatch.setattr(tool, "_netlist", broken)
    result = edit(workspace)
    assert result["changed"] is True
    assert result["simulation"]["status"] == "not_simulated"
    assert "secret" not in str(result)


def test_a_board_with_no_traces_is_left_alone(
    workspace: Path, drawn: Callable[[bytes], None]
) -> None:
    drawn(breakout("1k"))
    tool._remember(SCHEMATIC, parse_bench(i2c_bench()), None)
    (workspace / BOARD).write_bytes(EMPTY_BOARD)
    result = set_board_outline(
        board_path=BOARD,
        expected_fingerprint=fingerprint(EMPTY_BOARD),
        origin={"x_mm": 100, "y_mm": 84},
        width_mm=32,
        height_mm=32,
        mounting_holes=[],
    )
    assert result["changed"] is True
    assert "simulation" not in result


@needs_an_engine
def test_a_board_edit_simulates_the_copper(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_circuit_simulation import netlist

    xml = netlist(
        {"R1": "0.001", "R2": "3.3"},
        {"A": [("R1", "1")], "MID": [("R1", "2"), ("R2", "1")], "GND": [("R2", "2")]},
    )
    monkeypatch.setattr(tool, "_netlist", lambda *_: read_netlist(xml))
    bench = {
        "supplies": [{"at": "A", "volts": 3.3, "source_ohm": 0.001}],
        "checks": [{"name": "load", "measure": "voltage_final", "at": "MID", "min": 3.25}],
    }
    assert tool.simulate_circuit(SCHEMATIC, bench)["status"] == "pass"
    (workspace / BOARD).write_bytes(two_resistors(track("10.825 10", "49.175 10", "MID")))
    result = edit(workspace, BOARD)["simulation"]
    assert result["scope"] == "schematic and board copper"


def test_benches_are_kept_per_design_and_bounded(workspace: Path) -> None:
    bench = parse_bench(i2c_bench())
    for index in range(tool.MAX_REMEMBERED + 5):
        tool._remember(f"d{index}/a.kicad_sch", bench, None)
    assert len(tool._remembered) == tool.MAX_REMEMBERED
    assert tool.after_edit("elsewhere/a.kicad_sch") is None


# ── engines ─────────────────────────────────────────────────────────────────────────────────


def test_an_engine_inside_the_workspace_is_never_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    planted = tmp_path / "LTspice"
    planted.write_text("#!/bin/sh\n")
    planted.chmod(0o755)
    assert engines._trusted(planted) == os.path.realpath(planted)
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(tmp_path))
    assert engines._trusted(planted) is None


@needs_an_engine
def test_a_failing_engine_falls_back_and_says_so(
    workspace: Path, drawn: Callable[[bytes], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    works = engines.installed()[-1]

    def broken(*_: Any) -> Any:
        raise engines.EngineError("timed_out")

    monkeypatch.setitem(engines._ENGINES, "ltspice", (lambda: "/x", broken))
    monkeypatch.setattr(engines, "installed", lambda: ("ltspice", works))
    if works == "ltspice":
        pytest.skip("needs a second engine")
    drawn(breakout("1k"))
    result = tool.simulate_circuit(SCHEMATIC, i2c_bench())
    assert (result["engine"], result["status"]) == ("ngspice", "pass")
    assert result["fell_back"] == "LTspice: timed_out"


def test_no_engine_is_never_a_pass(
    workspace: Path, drawn: Callable[[bytes], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(engines, "installed", lambda: ())
    drawn(breakout("1k"))
    result = tool.simulate_circuit(SCHEMATIC, i2c_bench())
    assert result["status"] == "not_simulated"
    assert "install KiCad or LTspice" in result["reason"]


def test_an_engine_gets_a_private_directory_and_a_scrubbed_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    real = subprocess.Popen

    def fake(argv: list[str], **options: Any) -> Any:
        seen.update(options, argv=argv)
        return real([sys.executable, "-c", "raise SystemExit(1)"], **options)

    monkeypatch.setenv("SECRET_TOKEN", "x")
    monkeypatch.setitem(
        engines._ENGINES, "ltspice", (lambda: "/fixed/LTspice", engines._run_ltspice)
    )
    monkeypatch.setattr(subprocess, "Popen", fake)
    with pytest.raises(engines.EngineError, match="did_not_converge"):
        engines.run_deck("ltspice", "x\n.end\n", [("v", "n1")], 5)
    assert seen["argv"][:2] == ["/fixed/LTspice", "-b"]
    assert "SECRET_TOKEN" not in seen["env"]
    assert seen["env"]["HOME"] == str(seen["cwd"])
    assert "shell" not in seen
    assert not Path(seen["cwd"]).exists()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has the wall clock only")
def test_an_engine_that_takes_too_much_memory_is_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(engines, "MAX_MEMORY_BYTES", 150 * 1024 * 1024)
    greedy = "import time; held = b'x' * (400 * 1024 * 1024); time.sleep(20)"
    began = time.monotonic()
    with pytest.raises(engines.EngineError, match="used_too_much_memory"):
        engines._launch([sys.executable, "-c", greedy], tmp_path, 15)
    assert time.monotonic() - began < 8


def test_an_engine_that_never_ends_is_stopped_and_one_that_ends_is_read(tmp_path: Path) -> None:
    with pytest.raises(engines.EngineError, match="timed_out"):
        engines._launch([sys.executable, "-c", "import time; time.sleep(20)"], tmp_path, 0.6)
    slow = "import time; print('a', flush=True); time.sleep(0.6); print('b')"
    assert engines._launch([sys.executable, "-c", slow], tmp_path, 10).split() == [b"a", b"b"]


def raw(header: str, body: bytes = b"") -> bytes:
    return (header + "Binary:\n").encode("utf-16-le") + body


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\xff" * 5000,
        raw("Flags: real\n"),
        raw("Flags: complex\nNo. Variables: 2\nNo. Points: 2\n", b"\0" * 24),
        raw("Flags: real\nNo. Variables: 2\nNo. Points: 999999999\n", b"\0" * 24),
        raw(
            "Flags: real\nNo. Variables: 2\nNo. Points: 9\nVariables:\n\t1\tV(n1)\tvoltage\n", b"\0"
        ),
        raw(
            "Flags: real\nNo. Variables: 2\nNo. Points: 2\nVariables:\n\t7\tV(n1)\tv\n", b"\0" * 24
        ),
    ],
)
def test_hostile_engine_output_is_refused(data: bytes) -> None:
    with pytest.raises(engines.EngineError, match="unreadable_output"):
        engines.parse_raw(data, [("v", "n1")])


# ── opt-in, against the installed KiCad ─────────────────────────────────────────────────────


@pytest.mark.skipif(
    os.environ.get("SOLUS_TEST_INSTALLED_KICAD") != "1" or not engines.installed(),
    reason="set SOLUS_TEST_INSTALLED_KICAD=1 to use the installed KiCad",
)
def test_a_drawn_divider_is_simulated_and_followed(workspace: Path) -> None:
    from solus.development.schematic import add_symbol, get_symbol_definition
    from solus.development.wiring import add_net_label

    def now() -> str:
        return str(get_schematic_geometry(SCHEMATIC)["fingerprint"])

    bench = {
        "supplies": [{"at": {"reference": "R1", "pin": "1"}, "volts": 5}],
        "checks": [
            {"name": "mid", "measure": "voltage_final", "at": "MID", "min": 2.4, "max": 2.6}
        ],
    }
    first = tool.simulate_circuit(SCHEMATIC, bench)
    assert {"R1", "MID", "GND"} <= set(first["waiting_for"])
    definition = get_symbol_definition("Device:R")
    for reference, x in (("R1", 101.6), ("R2", 127)):
        result = add_symbol(
            schematic_path=SCHEMATIC,
            expected_fingerprint=now(),
            library_id="Device:R",
            library_fingerprint=definition["library_fingerprint"],
            reference=reference,
            value="10k",
            at={"x_mm": x, "y_mm": 50.8},
            rotation_deg=0,
        )
    assert "R2" not in result["simulation"].get("waiting_for", [])
    for reference, pin, name in (
        ("R1", "1", "VIN"),
        ("R1", "2", "MID"),
        ("R2", "1", "MID"),
        ("R2", "2", "GND"),
    ):
        result = add_net_label(
            schematic_path=SCHEMATIC,
            expected_fingerprint=now(),
            name=name,
            anchor={"pin": {"reference": reference, "pin_number": pin}},
            rotation_deg=0,
        )
    assert result["simulation"]["status"] == "pass", result["simulation"]
