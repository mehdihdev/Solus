"""SOLUSDEV-330 P7-15 (P7 spec 1.21): the look layer's ratchets, an AST walk over the source.

SOL's looks (`livebench/looks/`, the look function and its answer and stills in `agent/vision/`,
the two tools) judge no signal and run no tool: none imports the rules, the window evaluator or
`SIGNAL_RULES` (no second detector), none calls `.invoke(` (the scheduler calls the look function,
never a tool) and none calls `annotate_finding` (a model's words never reach a finding row). The
look's one model call is the only call under `solus_api/` with `purpose="look"`. No module under
`solus_api/` imports PyAV, and outside the one argv module (`livebench/looks/decode_argv.py`) none
names the decoder's binary in an identifier or a string that is not a docstring. No module under
`livebench/findings/` imports a look module (the rules and the evaluator stay P7-free).

Every check is a function of the files it reads; each has a self-test that writes an offender
into `tmp_path` and sees it caught. No allowlist: a hit is a failure.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Final

import pytest
import solus_api

SRC_ROOT: Final = Path(solus_api.__file__).resolve().parent
LOOK_LAYER: Final = (
    "livebench/looks/*.py",
    "agent/vision/bench_look.py",
    "agent/vision/look_answer.py",
    "agent/vision/look_stills.py",
    "agent/tools/bench_look_tools.py",
)
_TLLR_DETECTOR_MODULES: Final = ("solus_api.livebench.findings.rules",)
_TLLR_DETECTOR_NAMES: Final = frozenset({"window_evaluator", "rules"})
_TLLR_LOOK_CALL_HOME: Final = "agent/vision/bench_look.py"
_TLLR_ARGV_HOME: Final = "livebench/looks/decode_argv.py"
_TLLR_BINARY: Final = "ffmpeg"
_TLLR_P7_MODULES: Final = ("solus_api.livebench.looks", "solus_api.agent.vision.bench_look")


def _tllr_files(root: Path, patterns: Iterable[str]) -> list[Path]:
    return sorted({path for pattern in patterns for path in root.glob(pattern)})


def _tllr_all(root: Path) -> list[Path]:
    return sorted(path for path in root.rglob("*.py") if "__pycache__" not in path.parts)


def _tllr_tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _tllr_name(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def _tllr_imports(tree: ast.Module) -> Iterator[tuple[str, str | None]]:
    """(module, imported name) of every import; the name is None for `import x`."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from ((alias.name, None) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            yield from ((node.module, alias.name) for alias in node.names)


def _tllr_called(tree: ast.Module) -> Iterator[tuple[ast.Call, str]]:
    """Each call with the name it calls: a bare name or an attribute's last part."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
        yield node, name


def _tllr_detector(module: str, name: str | None) -> bool:
    """The rules package or a rule, the window evaluator, or `SIGNAL_RULES` from anywhere."""
    if name == "SIGNAL_RULES" or module.rsplit(".", 1)[-1] == "window_evaluator":
        return True
    package = module == "solus_api.livebench.findings" and name in _TLLR_DETECTOR_NAMES
    return package or module.startswith(_TLLR_DETECTOR_MODULES)


def detector_imports(root: Path, paths: Iterable[Path]) -> list[str]:
    """Imports of the rules, the window evaluator or `SIGNAL_RULES`."""
    return [
        f"{_tllr_name(root, path)}: {module}{'' if name is None else '.' + name}"
        for path in paths
        for module, name in _tllr_imports(_tllr_tree(path))
        if _tllr_detector(module, name)
    ]


def calls_named(root: Path, paths: Iterable[Path], *names: str) -> list[str]:
    """Calls of `names` (`x.invoke(...)`, `annotate_finding(...)`), and imports of them."""
    found = [
        f"{_tllr_name(root, path)}:{call.lineno}: {name}("
        for path in paths
        for call, name in _tllr_called(_tllr_tree(path))
        if name in names
    ]
    imported = [
        f"{_tllr_name(root, path)}: import {name}"
        for path in paths
        for _, name in _tllr_imports(_tllr_tree(path))
        if name in names
    ]
    return found + imported


def _tllr_look_purpose(call: ast.Call) -> bool:
    return any(
        kw.arg == "purpose" and isinstance(kw.value, ast.Constant) and kw.value.value == "look"
        for kw in call.keywords
    )


def look_purpose_homes(root: Path, paths: Iterable[Path]) -> set[str]:
    """The files holding a call with `purpose="look"`."""
    return {
        _tllr_name(root, path)
        for path in paths
        if any(_tllr_look_purpose(call) for call, _ in _tllr_called(_tllr_tree(path)))
    }


def av_imports(root: Path, paths: Iterable[Path]) -> list[str]:
    """Imports of PyAV (`import av`, `from av import ...`, `import av.x`)."""
    return [
        f"{_tllr_name(root, path)}: {module}"
        for path in paths
        for module, _ in _tllr_imports(_tllr_tree(path))
        if module == "av" or module.startswith("av.")
    ]


def _tllr_docstrings(tree: ast.Module) -> set[int]:
    """The ids of the docstring constants of the module, its classes and its functions."""
    holders = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    return {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, holders)
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
    }


def _tllr_words(node: ast.AST) -> Iterator[str]:
    """The identifiers a node names, and its text when it is a string constant."""
    if isinstance(node, ast.Name):
        yield node.id
    elif isinstance(node, ast.Attribute):
        yield node.attr
    elif isinstance(node, ast.arg):
        yield node.arg
    elif isinstance(node, ast.alias):
        yield from (node.name, node.asname or "")
    elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        yield node.name
    elif isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.value


def binary_named(root: Path, paths: Iterable[Path]) -> list[str]:
    """Identifiers and non-docstring strings naming the decoder's binary, outside its home."""
    found: list[str] = []
    for path in paths:
        if _tllr_name(root, path) == _TLLR_ARGV_HOME:
            continue
        tree = _tllr_tree(path)
        docs = _tllr_docstrings(tree)
        for node in ast.walk(tree):
            if id(node) in docs:
                continue
            if any(_TLLR_BINARY in word.lower() for word in _tllr_words(node)):
                found.append(f"{_tllr_name(root, path)}:{getattr(node, 'lineno', 0)}")
    return found


def look_imports_in(root: Path, paths: Iterable[Path]) -> list[str]:
    """Imports of a look module (the scheduler's package, the look function)."""
    return [
        f"{_tllr_name(root, path)}: {module}"
        for path in paths
        for module, name in _tllr_imports(_tllr_tree(path))
        if module.startswith(_TLLR_P7_MODULES)
        or (module == "solus_api.livebench" and name == "looks")
    ]


# --------------------------------------------------------------------------- the real tree


def test_the_look_layer_is_where_the_spec_puts_it() -> None:
    names = {_tllr_name(SRC_ROOT, path) for path in _tllr_files(SRC_ROOT, LOOK_LAYER)}
    assert {
        "livebench/looks/look_scheduler.py",
        "livebench/looks/look_evidence.py",
        "livebench/looks/look_live.py",
        "agent/vision/bench_look.py",
        "agent/tools/bench_look_tools.py",
    } <= names


def test_no_look_module_imports_a_detector() -> None:
    assert detector_imports(SRC_ROOT, _tllr_files(SRC_ROOT, LOOK_LAYER)) == []


def test_no_look_module_runs_a_tool_or_annotates_a_finding() -> None:
    layer = _tllr_files(SRC_ROOT, LOOK_LAYER)
    assert calls_named(SRC_ROOT, layer, "invoke", "invoke_stored", "annotate_finding") == []


def test_the_only_call_with_the_look_purpose_is_the_look_functions() -> None:
    assert look_purpose_homes(SRC_ROOT, _tllr_all(SRC_ROOT)) == {_TLLR_LOOK_CALL_HOME}


def test_no_module_imports_pyav_and_the_binary_is_named_in_its_argv_module_only() -> None:
    every = _tllr_all(SRC_ROOT)
    assert av_imports(SRC_ROOT, every) == []
    assert binary_named(SRC_ROOT, every) == []


def test_the_rules_and_the_evaluator_import_nothing_of_the_looks() -> None:
    findings = _tllr_all(SRC_ROOT / "livebench" / "findings")
    assert findings and look_imports_in(SRC_ROOT, findings) == []


# --------------------------------------------------------------------------- self-tests


def _tllr_offender(tmp_path: Path, relative: str, source: str) -> Path:
    path = tmp_path / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "source",
    [
        "from solus_api.livebench.findings.rules import stall\n",
        "from solus_api.livebench.findings.rules.stall import StallRule\n",
        "from solus_api.livebench.findings.window_evaluator import WindowEvaluator\n",
        "import solus_api.livebench.findings.window_evaluator as we\n",
        "from solus_api.livebench.findings import rules\n",
        "from solus_api.livebench.findings.rules import SIGNAL_RULES\n",
    ],
    ids=[
        "a_rule",
        "a_rule_module",
        "the_evaluator",
        "the_evaluator_imported",
        "the_rules",
        "signal_rules",
    ],  # fmt: skip
)
def test_a_detector_import_is_caught(tmp_path: Path, source: str) -> None:
    path = _tllr_offender(tmp_path, "livebench/looks/second.py", source)
    assert len(detector_imports(tmp_path, [path])) == 1


def test_a_tool_run_and_an_annotation_are_caught(tmp_path: Path) -> None:
    path = _tllr_offender(
        tmp_path,
        "livebench/looks/runs_tools.py",
        "from solus_api.graph.findings import annotate_finding\n"
        "async def f(registry, call, db):\n"
        "    await registry.invoke(call)\n"
        "    await annotate_finding(db, 1, 'words')\n",
    )
    found = calls_named(tmp_path, [path], "invoke", "invoke_stored", "annotate_finding")
    assert found == [
        "livebench/looks/runs_tools.py:3: invoke(",
        "livebench/looks/runs_tools.py:4: annotate_finding(",
        "livebench/looks/runs_tools.py: import annotate_finding",
    ]


def test_a_second_look_purpose_call_is_caught(tmp_path: Path) -> None:
    home = _tllr_offender(tmp_path, _TLLR_LOOK_CALL_HOME, "complete('q', purpose='look')\n")
    other = _tllr_offender(
        tmp_path, "livebench/looks/again.py", "gateway.complete('q', purpose='look')\n"
    )
    quiet = _tllr_offender(tmp_path, "agent/x.py", "complete('q', purpose='answer')\n")
    homes = look_purpose_homes(tmp_path, [home, other, quiet])
    assert homes == {_TLLR_LOOK_CALL_HOME, "livebench/looks/again.py"}


@pytest.mark.parametrize(
    "source",
    ["import av\n", "from av import open as av_open\n", "import av.container\n"],
    ids=["import", "from_import", "submodule"],
)
def test_a_pyav_import_is_caught(tmp_path: Path, source: str) -> None:
    path = _tllr_offender(tmp_path, "agent/vision/decode.py", source)
    assert len(av_imports(tmp_path, [path])) == 1


@pytest.mark.parametrize(
    "source",
    [
        "FFMPEG_BIN = '/usr/bin/x'\n",
        "BIN = '/usr/local/bin/ffmpeg'\n",
        "def run_ffmpeg() -> None: ...\n",
        "class FfmpegChild: ...\n",
        "import ffmpeg\n",
        "x = settings.ffmpeg_path\n",
        "def f(ffmpeg_bin: str) -> str: return f'{ffmpeg_bin} -i'\n",
    ],
    ids=["constant_name", "string", "function", "class", "import", "attribute", "argument"],
)
def test_the_binary_named_outside_its_module_is_caught(tmp_path: Path, source: str) -> None:
    path = _tllr_offender(tmp_path, "livebench/looks/still_decoder.py", source)
    assert binary_named(tmp_path, [path]) != []


def test_a_docstring_and_the_argv_module_may_name_the_binary(tmp_path: Path) -> None:
    documented = _tllr_offender(
        tmp_path,
        "livebench/looks/still_decoder.py",
        '"""Runs the ffmpeg child."""\n'
        "class Child:\n"
        '    """The ffmpeg build, decode only."""\n'
        "    def run(self) -> None:\n"
        '        """Starts ffmpeg."""\n',
    )
    home = _tllr_offender(tmp_path, _TLLR_ARGV_HOME, "ARGV = ('ffmpeg', '-hide_banner')\n")
    assert binary_named(tmp_path, [documented, home]) == []


@pytest.mark.parametrize(
    "source",
    [
        "from solus_api.livebench.looks.look_scheduler import LookScheduler\n",
        "from solus_api.livebench import looks\n",
        "import solus_api.agent.vision.bench_look\n",
    ],
    ids=["the_scheduler", "the_package", "the_look_function"],
)
def test_a_look_import_in_the_findings_is_caught(tmp_path: Path, source: str) -> None:
    path = _tllr_offender(tmp_path, "livebench/findings/rules/peek.py", source)
    assert len(look_imports_in(tmp_path, [path])) == 1
