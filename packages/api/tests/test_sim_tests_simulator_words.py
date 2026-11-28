"""SOLUSDEV-330 P9-13: P9's server files name no simulator.

A provider is a word that comes from the ledger row or from `sim.available`'s rows, never a
literal in shared code (the P9 spec's "Vendor names stay out of shared code"). Word-bounded,
case-insensitive, NO allowlist: every hit is reported.

Not swept, by name and reason: `routers/bench_simulation.py`, the one P9 server file allowed to
name the companion's tools (6.B15), as `routers/isaac_connection.py` does. The hardware vendor
words stay with `test_vendor_hygiene_api.py`, which sweeps `livebench/sim_tests/` too.
"""

import re
from pathlib import Path
from typing import Final

import solus_api

SRC_ROOT: Final = Path(solus_api.__file__).resolve().parent
SWEPT: Final = (
    "livebench/sim_tests/*.py",
    "livebench/sim_scenes.py",
    "livebench/sim_panel_types.py",
    "routers/sol_bench_scene.py",
    "agent/tools/bench_save_card.py",
    "agent/tools/bench_test_tools.py",
)
NOT_SWEPT: Final = "routers/bench_simulation.py"  # names the companion's tools (6.B15)
SIMULATOR_WORDS: Final = re.compile(r"\b(gazebo|isaac|mujoco|gz)\b", re.IGNORECASE)


def _tstsw_files() -> list[Path]:
    return [path for pattern in SWEPT for path in sorted(SRC_ROOT.glob(pattern))]


def _tstsw_offenders(paths: list[Path], root: Path) -> list[str]:
    return [
        f"{path.relative_to(root).as_posix()}:{index}: [{match.group(0)}]"
        for path in paths
        for index, line in enumerate(path.read_text().splitlines(), 1)
        if (match := SIMULATOR_WORDS.search(line))
    ]


def test_p9s_shared_server_files_name_no_simulator() -> None:
    offenders = _tstsw_offenders(_tstsw_files(), SRC_ROOT)
    assert not offenders, (
        "A provider comes from the ledger row or sim.available, never a literal in P9's "
        "shared code. Offenders:\n" + "\n".join(offenders)
    )


def test_every_p9_server_file_named_is_swept() -> None:
    swept = {path.relative_to(SRC_ROOT).as_posix() for path in _tstsw_files()}
    assert {
        "livebench/sim_tests/__init__.py",
        "livebench/sim_tests/sim_test_types.py",
        "livebench/sim_tests/sim_test_verdict.py",
        "livebench/sim_tests/sim_test_edit.py",
        "livebench/sim_tests/sim_test_store.py",
        "livebench/sim_tests/sim_test_runner.py",
        "livebench/sim_tests/look_cadence.py",
        "livebench/sim_scenes.py",
        "livebench/sim_panel_types.py",
        "routers/sol_bench_scene.py",
        "agent/tools/bench_save_card.py",
        "agent/tools/bench_test_tools.py",
    } <= swept


def test_the_read_route_is_the_one_file_left_out_and_it_exists() -> None:
    assert (SRC_ROOT / NOT_SWEPT).is_file()
    swept = {path.relative_to(SRC_ROOT).as_posix() for path in _tstsw_files()}
    assert NOT_SWEPT not in swept


def test_the_sweep_catches_a_simulator_word_written_in(tmp_path: Path) -> None:
    offender = tmp_path / "runner.py"
    offender.write_text('ok = "gzip"\nTOOL = "Gazebo.run_routine"\nCMD = ("gz", "topic")\n')
    clean = tmp_path / "clean.py"
    clean.write_text('ROUTINE_TOOL = "{target}.run_routine"\n')
    assert _tstsw_offenders([offender, clean], tmp_path) == [
        "runner.py:2: [Gazebo]",
        "runner.py:3: [gz]",
    ]
