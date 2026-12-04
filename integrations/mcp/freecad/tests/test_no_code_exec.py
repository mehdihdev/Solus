"""SOLUSDEV-331 T1 - no code-execution path may exist in the Solus-authored code (ADR-045.3).

Upstream's `server.py` registers `execute_code` the moment it is imported, and its add-on registers
`execute_code`, FEM and parts-library RPC methods. The Solus server and add-on must never import
that module, never name those tools, and the allowlist must never expose them. This test scans
every file under `solus/` (and `bin/`) so a future change cannot slip one in unnoticed.
"""

import ast
from pathlib import Path

import yaml

from .freecad_paths import ALLOWLIST, FORK_DIR, SOLUS_DIR, UPSTREAM_DIR  # isort: skip

FORBIDDEN_NAMES = (
    "execute_code",
    "execute_code_async",
    "run_fem_analysis",
    "insert_part_from_library",
)
#: The only upstream module the Solus server may import: the XML-RPC transport.
ALLOWED_UPSTREAM_MODULES = frozenset({"freecad_mcp.freecad_client", "freecad_mcp.version"})
#: Dynamic-code builtins (bare names) and shell-ish calls (attributes: `os.system`, `os.popen`).
FORBIDDEN_BUILTINS = frozenset({"exec", "eval", "compile", "__import__"})
FORBIDDEN_ATTRIBUTES = frozenset({"system", "popen", "exec", "eval"})


def _solus_files() -> list[Path]:
    return sorted(p for p in SOLUS_DIR.rglob("*") if p.is_file() and "__pycache__" not in p.parts)


def _python_files() -> list[Path]:
    return [p for p in _solus_files() if p.suffix == ".py"]


def _imported_modules(tree: ast.AST) -> list[str]:
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            modules.append(node.module)
            modules.extend(f"{node.module}.{alias.name}" for alias in node.names)
    return modules


def test_the_scan_is_not_vacuous() -> None:
    assert _python_files(), "no Solus-authored python found to scan"
    upstream_server = (UPSTREAM_DIR / "src" / "freecad_mcp" / "server.py").read_text("utf-8")
    assert "def execute_code" in upstream_server, "upstream no longer defines execute_code?"


def test_no_solus_file_names_a_code_execution_tool() -> None:
    for path in _solus_files() + [FORK_DIR / "bin" / "launch"]:
        if path.suffix in {".pyc"}:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for name in FORBIDDEN_NAMES:
            assert name not in text, f"{path.relative_to(FORK_DIR)} references {name}"


def test_no_solus_file_imports_upstream_server_or_its_operations() -> None:
    allowed = ALLOWED_UPSTREAM_MODULES | {"freecad_mcp"}
    for path in _python_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for module in _imported_modules(tree):
            if module.split(".", 1)[0] in {"freecad_mcp", "rpc_server", "FreeCADMCP"}:
                assert module in allowed, f"{path.relative_to(FORK_DIR)} imports upstream {module}"


def test_no_dynamic_code_or_shell_calls_in_solus_python() -> None:
    for path in _python_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else ""
            attribute = func.attr if isinstance(func, ast.Attribute) else ""
            assert name not in FORBIDDEN_BUILTINS and attribute not in FORBIDDEN_ATTRIBUTES, (
                f"{path.relative_to(FORK_DIR)}:{node.lineno} calls {name or attribute}()"
            )
            for keyword in node.keywords:
                value = keyword.value
                is_truthy_shell = (
                    keyword.arg == "shell" and isinstance(value, ast.Constant) and value.value
                )
                assert not is_truthy_shell, (
                    f"{path.relative_to(FORK_DIR)}:{node.lineno} uses shell=True"
                )


def test_the_allowlist_excludes_every_code_execution_tool() -> None:
    names = {tool["name"] for tool in yaml.safe_load(ALLOWLIST.read_text("utf-8"))["tools"]}
    assert not names & set(FORBIDDEN_NAMES)
