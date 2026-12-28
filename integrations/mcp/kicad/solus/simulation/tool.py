"""`simulate_circuit`, and the re-run that follows every design edit (ADR-048 items 1 and 6).

The bench is kept in this process only, one per design folder. After an edit it runs again, and
the verdict rides on the edit's own result. An edit is already written by then, so nothing here
may make it look failed: every problem becomes a status.
"""

from collections import OrderedDict
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Annotated, Any

from pydantic import Field, WithJsonSchema

from solus.cli_detect import detect_kicad_cli
from solus.development.commit import read_board
from solus.development.common import workspace
from solus.development.models import DevelopmentError
from solus.development.models import schematic_path as valid_schematic_path
from solus.netlist_export import _cli_export, _schematic_snapshot
from solus.simulation import engines
from solus.simulation.bench import BENCH_SCHEMA, Bench, parse_bench
from solus.simulation.copper import has_copper
from solus.simulation.netlist import Netlist, read_netlist
from solus.simulation.run import simulate

MAX_REMEMBERED = 16
#: An edit waits this long for its re-run, well inside the tool call's own time.
RERUN_EXPORT_S = 8.0
RERUN_ENGINE_S = 6.0
NO_CLI = "a native kicad-cli is needed to read the schematic's wiring"


@dataclass(frozen=True)
class _Remembered:
    schematic: str
    bench: Bench
    engine: str | None


_remembered: "OrderedDict[str, _Remembered]" = OrderedDict()


def _key(relative: str) -> str:
    """One bench per design folder of one workspace: a sheet or board beside it is its design."""
    return str(workspace() / PurePosixPath(relative).parent)


def _board_of(schematic: str) -> str:
    """KiCad pairs a design's sheet and board by name."""
    return str(PurePosixPath(schematic).with_suffix(".kicad_pcb"))


def _remember(schematic: str, bench: Bench, engine: str | None) -> None:
    key = _key(schematic)
    _remembered[key] = _Remembered(schematic, bench, engine)
    _remembered.move_to_end(key)
    while len(_remembered) > MAX_REMEMBERED:
        _remembered.popitem(last=False)


def forget() -> None:
    _remembered.clear()


def _netlist(schematic: str, timeout: float = 30.0) -> Netlist:
    cli = detect_kicad_cli()
    if cli is None:
        raise DevelopmentError("cli_failed")
    with _schematic_snapshot(Path(schematic)) as snapshot:
        exported = _cli_export(cli, snapshot, "simulation.xml", timeout)
    if exported is None:
        raise DevelopmentError("cli_failed")
    return read_netlist(exported)


def simulate_circuit(
    schematic_path: str,
    bench: Annotated[dict[str, Any], WithJsonSchema(BENCH_SCHEMA)] | None = None,
    include_board: Annotated[
        bool, Field(description="Add the trace resistance of the board beside the schematic.")
    ] = False,
    include_trace: bool = False,
) -> dict[str, Any]:
    schematic = valid_schematic_path(schematic_path)
    if bench is not None:
        parsed = parse_bench(bench)
    else:
        kept = _remembered.get(_key(schematic))
        if kept is None:
            raise DevelopmentError("invalid_bench: bench is needed: none was run on this design")
        parsed = kept.bench
    copper = read_board(workspace(), _board_of(schematic)) if include_board else None
    result = simulate(_netlist(schematic), parsed, copper, include_trace=include_trace)
    # A tried value is this run's alone: kept, it would go on passing a schematic that is wrong.
    _remember(schematic, replace(parsed, values={}), result["engine"])
    tried = {"tried_values": parsed.values} if parsed.values else {}
    return {"schematic_path": schematic, **tried, **result}


def _board_beside(schematic: str, edited: str) -> bytes | None:
    """The design's board once it has traces; before that it changes nothing."""
    board = _board_of(schematic)
    try:
        data = read_board(workspace(), board)
        return data if has_copper(data) else None
    except DevelopmentError:
        if edited == board:
            raise
        return None  # no board yet, or one in an older format


def _compact(result: dict[str, Any], schematic: str) -> dict[str, Any]:
    """What an edit's result carries: the verdicts, and only the lists that say something."""
    keys = ("name", "status", "value", "unit", "why")
    brief: dict[str, Any] = {
        "status": result["status"],
        "schematic_path": schematic,
        "scope": result["scope"],
        "checks": [
            {key: str(row[key])[:160] if key == "why" else row[key] for key in keys if key in row}
            for row in result["checks"]
        ],
    }
    left_out = [row["reference"] for row in result["not_simulated"]]
    extra = {
        "not_simulated": left_out,
        "waiting_for": result["waiting_for"],
        "unrouted_nets": result["unrouted_nets"],
        "reason": result.get("reason"),
    }
    return brief | {name: value for name, value in extra.items() if value}


def after_edit(edited: str) -> dict[str, Any] | None:
    """The last bench's verdict on the design `edited` belongs to; None when none was ever run, or
    when a board edit cannot have changed it."""
    kept = _remembered.get(_key(edited))
    if kept is None:
        return None
    try:
        board = _board_beside(kept.schematic, edited)
        if edited.endswith(".kicad_pcb") and board is None:
            return None
        engine = kept.engine or next(iter(engines.installed()), None)
        result = simulate(
            _netlist(kept.schematic, RERUN_EXPORT_S),
            kept.bench,
            board,
            order=() if engine is None else (engine,),
            timeout=RERUN_ENGINE_S,
        )
        return _compact(result, kept.schematic)
    except Exception:  # noqa: BLE001 - the edit is written: a failed re-run is only a status
        return {"status": "not_simulated", "reason": "the re-run failed; run simulate_circuit"}
