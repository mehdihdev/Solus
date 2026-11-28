"""The ARQ worker entrypoint builds a valid WorkerSettings (functions + cron), and its log prints
each line once.

C3a (review round 2, findings 6 and 7): the module configures logging and guards its process at
import, so it is imported only in a child process the test starts and ends (the pytest process's
logging and dumpable flag stay as they were). Each child is given obviously fake settings and
reads no `.env` file.

C4a (review round 3, finding 6): a before/after look at the pytest process's logging around a
child cannot fail; what can is a sweep of every test file for an import of the module in the
test process itself. It parses each file: an `import` or `from` statement, or a call of
`import_module` or `__import__` with the name as a literal, is an import in-process; the same
words inside a string (the source a child is handed) are a string constant, not a statement.
C5a (review round 4, finding 1): so is a call that imports its string target (`mock.patch`,
monkeypatch's `setattr`, `importorskip`, `run_module`, `resolve_name`: `_TWM_IMPORTERS`), but only
through its first argument or target keyword; a string anywhere else is still not counted."""

import ast
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import cast

import pytest

_TWM_MODULE = "solus_api.worker_main"
# calls that import the module their first argument names, by their last attribute name, each
# with the keyword that argument goes by (C6b: only that one is read). C5a added the string
# targets: `patch` and its `object`, `dict`, `multiple`; monkeypatch's `setattr`, `delattr`;
# `importorskip`, `run_module`, `resolve_name`. `patch.dict`'s first argument (`in_dict`), when a
# string, is a dotted path to a module's dict, imported to find it, so it is a target too.
# `find_spec` is not one: it finds the module without running it; nor are `setitem`/`delitem`
# (C6a): they import nothing.
_TWM_IMPORTERS = {
    "import_module": "name", "__import__": "name", "patch": "target", "object": "target",
    "dict": "in_dict", "multiple": "target", "setattr": "target", "delattr": "target",
    "importorskip": "modname", "run_module": "mod_name", "resolve_name": "name",
}  # fmt: skip
_TWM_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
_TWM_W = "_W = 'solus_api.worker_main'\n"  # a module-level constant naming it, for the cases

_TWM_WAIT_SECONDS = 60
_TWM_FAKE_ENV = {
    "SOLUS_SUPABASE_JWT_SECRET": "x-dummy-not-a-secret",
    "SOLUS_DATABASE_URL": "postgresql+asyncpg://dummy:dummy@127.0.0.1:1/dummy",
    "SOLUS_REDIS_URL": "redis://127.0.0.1:1/0",
}
_TWM_NO_ENV_FILE = (
    "from solus_api.core import config\nconfig.Settings.model_config['env_file'] = None\n"
)
_TWM_SETTINGS_PROBE = _TWM_NO_ENV_FILE + (
    "import json\n"
    "from solus_api import worker_main\n"
    "settings = worker_main.WorkerSettings\n"
    "print(json.dumps({'functions': len(settings.functions), 'crons': len(settings.cron_jobs)}))\n"
)
# arq's CLI imports the settings module, then applies its default log config (arq/cli.py)
_TWM_LOG_PROBE = _TWM_NO_ENV_FILE + (
    "import logging, logging.config\n"
    "import solus_api.worker_main\n"
    "from arq.logs import default_log_config\n"
    "logging.config.dictConfig(default_log_config(False))\n"
    "logging.getLogger('arq.worker').info('twm-arq-mark')\n"
    "logging.getLogger('solus_api.twm').warning('twm-solus-mark')\n"
)


def _twm_child(source: str) -> subprocess.CompletedProcess[str]:
    done = subprocess.run(
        [sys.executable, "-I", "-c", source],
        env={"PATH": os.environ.get("PATH", ""), **_TWM_FAKE_ENV},
        capture_output=True, text=True, timeout=_TWM_WAIT_SECONDS, check=False,
        cwd=Path(__file__).parent, stdin=subprocess.DEVNULL,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr[-500:]
    return done


def _twm_names_the_worker(name: str) -> bool:
    return name == _TWM_MODULE or name.startswith(f"{_TWM_MODULE}.")


def _twm_imports(node: ast.AST, constants: dict[str, str]) -> bool:
    """Whether `node` imports the worker module in the process that runs it."""
    if isinstance(node, ast.Import):
        return any(_twm_names_the_worker(alias.name) for alias in node.names)
    if isinstance(node, ast.ImportFrom) and node.module and not node.level:
        named = (f"{node.module}.{alias.name}" for alias in node.names)
        return _twm_names_the_worker(node.module) or any(map(_twm_names_the_worker, named))
    return isinstance(node, ast.Call) and _twm_call_imports(node, constants)


def _twm_stored(node: ast.AST) -> set[str]:
    """Every name `node` binds anywhere in it: assigned, imported, defined, or a parameter."""
    names: set[str] = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) or isinstance(n, ast.arg):
            names.add(n.id if isinstance(n, ast.Name) else n.arg)
        elif isinstance(n, ast.alias):
            names.add((n.asname or n.name).split(".")[0])
        elif isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.add(n.name)
    return names


def _twm_pairs(
    target: ast.expr, value: ast.expr | None, constants: dict[str, str]
) -> list[tuple[str, str | None]]:
    """Each name `target` binds with the text it gets (`_twm_text`), None when unreadable."""
    if isinstance(target, ast.Name):
        return [(target.id, None if value is None else _twm_text(value, constants))]
    if (
        isinstance(target, ast.Tuple | ast.List)
        and isinstance(value, ast.Tuple | ast.List)
        and len(target.elts) == len(value.elts)
        and not any(isinstance(e, ast.Starred) for e in (*target.elts, *value.elts))
    ):
        pairs = zip(target.elts, value.elts, strict=True)
        return [p for t, v in pairs for p in _twm_pairs(t, v, constants)]
    return [(name, None) for name in _twm_stored(target)]


def _twm_bind(stmt: ast.stmt, constants: dict[str, str]) -> dict[str, str]:
    """The module's constants after `stmt`, in source order: a name it binds to a text
    `_twm_text` reads (from the constants before it) is kept; any other it binds is forgotten."""
    if isinstance(stmt, ast.Assign):
        pairs = [p for t in stmt.targets for p in _twm_pairs(t, stmt.value, constants)]
    elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
        pairs = _twm_pairs(stmt.target, stmt.value, constants)
    else:  # `+=`, an import, a def, a loop, a with: none of these is read
        pairs = [(name, None) for name in _twm_stored(stmt)]
    texts = dict(pairs)
    kept = {k: v for k, v in constants.items() if k not in texts}
    return kept | {k: v for k, v in texts.items() if v is not None}


def _twm_text(node: ast.expr, constants: dict[str, str]) -> str | None:
    """A target's text: a string literal, a module-level constant (`_twm_bind`) the scope does
    not shadow, an f-string of those with no conversion or format, or a `+` of those; None for
    anything else: `'%s.X' % W`, `'.'.join(...)`, a call, an attribute, a shadowed name."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    if isinstance(node, ast.FormattedValue):
        plain = node.conversion == -1 and node.format_spec is None
        return _twm_text(node.value, constants) if plain else None
    if isinstance(node, ast.JoinedStr):
        pieces = [_twm_text(piece, constants) for piece in node.values]
        return None if None in pieces else "".join(p for p in pieces if p is not None)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _twm_text(node.left, constants), _twm_text(node.right, constants)
        return None if left is None or right is None else left + right
    return None


def _twm_call_imports(call: ast.Call, constants: dict[str, str]) -> bool:
    """A call one of the importers by its last name, whose first positional argument (or that
    call's own target keyword, `_TWM_IMPORTERS`) names the worker module, dotted or with a colon.
    C6a (review round 5, finding 2): the target is resolved by `_twm_text`; one it cannot
    resolve (a function's parameter or local, an attribute, a call) is NOT counted."""
    callee = call.func
    called = callee.attr if isinstance(callee, ast.Attribute) else getattr(callee, "id", "")
    if called not in _TWM_IMPORTERS:
        return False
    keyword = _TWM_IMPORTERS[called]
    named = [*call.args[:1], *(k.value for k in call.keywords if k.arg == keyword)]
    texts = (_twm_text(n, constants) for n in named)
    return any(t is not None and _twm_names_the_worker(t.split(":")[0]) for t in texts)


def _twm_lines(node: ast.AST, constants: dict[str, str]) -> list[int]:
    """The lines under `node` that import the worker module. C6b (review round 6): in a function
    or lambda's body, its parameters and every name bound anywhere in it (a nested function's
    too) shadow the module constants, and so do its enclosing ones'; its decorators and defaults
    are read in the outer scope."""
    counted = isinstance(node, ast.stmt | ast.expr) and _twm_imports(node, constants)
    found = [cast(ast.stmt | ast.expr, node).lineno] if counted else []
    inner = constants
    if isinstance(node, _TWM_SCOPES):
        shadowed = _twm_stored(node.args) | {n for s in _twm_body(node) for n in _twm_stored(s)}
        inner = {k: v for k, v in constants.items() if k not in shadowed}
    body = _twm_body(node) if isinstance(node, _TWM_SCOPES) else []
    for child in ast.iter_child_nodes(node):
        found += _twm_lines(child, inner if any(child is b for b in body) else constants)
    return found


def _twm_body(scope: ast.AST) -> list[ast.AST]:
    """A function's statements, or a lambda's one expression."""
    body = getattr(scope, "body", [])
    return list(body) if isinstance(body, list) else [body]


def _twm_in_process_imports(source: str) -> list[int]:
    """The lines of `source` that import the worker module in-process (a string never counts).
    Each module-level statement is read with the constants bound before it (`_twm_bind`)."""
    constants: dict[str, str] = {}
    found: list[int] = []
    for stmt in ast.parse(source).body:
        found += _twm_lines(stmt, constants)
        constants = _twm_bind(stmt, constants)
    return found


def test_worker_settings_builds_with_functions_and_cron() -> None:
    built = json.loads(_twm_child(_TWM_SETTINGS_PROBE).stdout.strip().splitlines()[-1])
    assert built["functions"] > 0 and built["crons"] > 0


@pytest.mark.parametrize(
    ("source", "found"),
    [
        ("import solus_api.worker_main\n", 1),
        ("import os, solus_api.worker_main as w\n", 1),
        ("from solus_api import worker_main\n", 1),
        ("from solus_api.worker_main import WorkerSettings\n", 1),
        ("def f():\n    import solus_api.worker_main.sub\n", 1),
        ("import importlib\nimportlib.import_module('solus_api.worker_main')\n", 1),
        ("__import__('solus_api.worker_main')\n", 1),
        ("SOURCE = 'import solus_api.worker_main'\n", 0),
        ('SOURCE = """\nfrom solus_api import worker_main\n"""\n', 0),
        ("import solus_api.worker_mainline\nfrom solus_api import worker\n", 0),
        # C5a (review round 4, finding 1): a string target the call resolves by importing it
        ("@mock.patch('solus_api.worker_main.guard_process')\ndef test_x(g): ...\n", 1),
        ("with patch(target='solus_api.worker_main.X'): ...\n", 1),
        ("patch.object('solus_api.worker_main', 'X', None)\n", 1),
        ("patch.dict('solus_api.worker_main.TABLE', {})\n", 1),
        ("mock.patch.multiple('solus_api.worker_main', X=1)\n", 1),
        ("monkeypatch.setattr('solus_api.worker_main.guard_process', None)\n", 1),
        ("mp.delattr('solus_api.worker_main.X')\n", 1),
        ("pytest.importorskip('solus_api.worker_main')\n", 1),
        ("importorskip(modname='solus_api.worker_main')\n", 1),
        ("runpy.run_module('solus_api.worker_main')\n", 1),
        ("run_module(mod_name='solus_api.worker_main.sub')\n", 1),
        ("pkgutil.resolve_name('solus_api.worker_main:WorkerSettings')\n", 1),
        # near misses: another module, a later argument, a non-importing call, a plain string
        ("patch('solus_api.worker')\npatch('solus_api.worker_mainline.X')\n", 0),
        ("monkeypatch.setattr(obj, 'solus_api.worker_main')\n", 0),
        ("importlib.util.find_spec('solus_api.worker_main')\n", 0),
        ("run(['python', '-c', 'import solus_api.worker_main'])\n", 0),
        ("assert ok, 'solus_api.worker_main'\nprint('solus_api.worker_main:X')\n", 0),
        # C6a (review round 5, finding 2): a target built from module-level string constants
        (f"{_TWM_W}monkeypatch.setattr(f'{{_W}}.guard_process', None)\n", 1),
        (f"{_TWM_W}patch(_W)\n", 1),
        (f"{_TWM_W}mock.patch(_W + '.X')\n", 1),
        ("_W: str = 'solus_api.worker_main'\npatch.object(_W, 'X', None)\n", 1),
        ("patch(f'solus_api.worker_main.X')\n", 1),
        ("_P = 'solus_api'\npatch(f'{_P}.worker' + '_main' + '.X')\n", 1),
        # unresolvable (a parameter, an attribute, a call, a name bound in a function), another
        # module, and setitem/delitem, which import nothing (C5a's false positive)
        ("def f(w):\n    patch(f'{w}.X')\n", 0),
        ("patch(f'{cfg.W}.X')\npatch(name() + '.X')\n", 0),
        ("def f():\n    _W = 'solus_api.worker_main'\n    patch(_W)\n", 0),
        ("_O = 'solus_api.livebench.bounds'\nmonkeypatch.setattr(f'{_O}.T', 1)\n", 0),
        (f"{_TWM_W}monkeypatch.setattr(_W + 'line.X', 1)\n", 0),
        ("monkeypatch.setitem('solus_api.worker_main', 'k', 1)\n", 0),
        (f"{_TWM_W}monkeypatch.delitem(_W, 'k')\n", 0),
        # C6b (review round 6): constants in source order, each built by the same resolver
        ("_P = 'solus_api'\n_W = f'{_P}.worker_main'\nmonkeypatch.setattr(f'{_W}.g', None)\n", 1),
        ("_P = 'solus_api'\n_W = _P + '.worker_main'\npatch(_W)\n", 1),
        ("_W, _N = 'solus_api.worker_main', 1\npatch(_W)\n", 1),
        ("_A = _W = 'solus_api.worker_main'\npatch(_W)\n", 1),
        (f"{_TWM_W}patch(_W)\n_W = make()\npatch(_W)\n", 1),  # counted before the rebind only
        (f"{_TWM_W}_W = _W.replace('a', 'b')\npatch(_W)\n", 0),
        (f"{_TWM_W}_W = cfg.W\npatch(_W)\n", 0),
        (f"{_TWM_W}_W, _N = make()\npatch(_W)\n", 0),
        (f"{_TWM_W}import os as _W\npatch(_W)\n", 0),
        # a function's own name (a parameter, its own or an enclosing one's, or a local) is not
        # the module constant; a function that does not rebind it still sees it
        (f"{_TWM_W}def f(_W='solus_api.other'):\n    patch(_W)\n", 0),
        (f"{_TWM_W}def f(_W):\n    def g():\n        patch(_W)\n", 0),
        (f"{_TWM_W}def f():\n    _W = make()\n    patch(f'{{_W}}.X')\n", 0),
        (f"{_TWM_W}g = lambda _W: patch(_W)\n", 0),
        (f"{_TWM_W}def f(w):\n    patch(_W)\n", 1),
        (f"{_TWM_W}@patch(_W + '.X')\ndef t(_W): ...\n", 1),  # a decorator is the outer scope's
        # only the call's own target keyword: `dict` and `name=` are not `patch.dict`'s `in_dict`
        (f"{_TWM_W}dict(name=_W)\npatch.dict(os.environ, name=_W)\n", 0),
        ("monkeypatch.setattr(obj, name='solus_api.worker_main')\n", 0),
        ("patch.dict(in_dict='solus_api.worker_main.TABLE')\n", 1),
        # unresolved by design: `%` formatting and `str.join`
        (f"{_TWM_W}patch('%s.X' % _W)\n", 0),
        ("_P = 'solus_api'\npatch('.'.join((_P, 'worker_main')))\n", 0),
    ],
)
def test_the_sweep_tells_an_in_process_import_from_a_child_s_source(
    source: str, found: int
) -> None:
    assert len(_twm_in_process_imports(source)) == found


def test_no_test_file_imports_the_worker_module_in_process() -> None:
    """Finding 6 (round 3): the worker module configures logging and guards its process at
    import, so a test may import it only in a child's source (a string), never itself."""
    tests = Path(__file__).parent
    found = {
        str(path.relative_to(tests)): lines
        for path in sorted(tests.rglob("*.py"))
        if (lines := _twm_in_process_imports(path.read_text(encoding="utf-8")))
    }
    assert found == {}


def test_an_arq_line_and_a_solus_line_each_print_once() -> None:
    """arq's handler prints arq's records; the root console sink prints the worker's own."""
    lines = _twm_child(_TWM_LOG_PROBE).stderr.splitlines()
    arq = [line for line in lines if "twm-arq-mark" in line]
    solus = [line for line in lines if "twm-solus-mark" in line]
    assert len(arq) == 1, arq
    assert len(solus) == 1, solus
    assert json.loads(solus[0])["logger"] == "solus_api.twm"
