"""Ratchet (SOLUSDEV-330 P6-19): the import path has no part writer.

The rule, in plain words: a recording never creates or changes a part. Only `bench.map_channel`,
a card the person approves, writes an alias. So nothing reachable from the upload, the job runner,
the converter, the filing, the offline judging or the channel mapping may construct a graph
entity, assign an entity's `attrs`, `external_ref`, `deleted_at`, `name` or `version`, or reach any
of the hardware, sourcing, connector or onboarding writers listed below.

The check is a static call graph over `packages/api/src/solus_api` (AST): a reference to a name
defined in the same module, to a name imported with `from x import y` or `import x.y` (function-
level imports included), to `module.attr`, or to `self.method` is an edge; a reference to a class
is an edge to all of its methods; a name re-exported by a package follows the re-export. The walk
stops at the writers of their own rows (`raise_finding`, `store.save`, `store.new_record`) and at
`write_missing_signals`, which P6-20 proves at runtime writes nothing for a recording. It cannot
see a call through an object whose class it cannot know (`obj.method()`): P6-20's runtime proof
covers that gap. An assignment to a field set directly on `self` (`self.name = ...`) is a helper's
own field, not an entity's; an entity the helper holds (`self.row.attrs = ...`) is still flagged.

No exception list: a hit is a hit.
"""

from __future__ import annotations

import ast
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Final

SRC_ROOT: Final = Path(__file__).resolve().parents[1] / "src" / "solus_api"
RECORDINGS: Final = "livebench.recordings"
ENTRY_POINTS: Final = (
    (f"{RECORDINGS}.intake_route", "upload_recording"),
    (f"{RECORDINGS}.import_jobs", "RecordingImports._run_job"),
    (f"{RECORDINGS}.import_jobs", "RecordingImports._rejudge_one"),
    (f"{RECORDINGS}.converter", "run_converter"),
    (f"{RECORDINGS}.import_filing", "file_recording"),
    (f"{RECORDINGS}.import_filing", "refile_mapping"),
    (f"{RECORDINGS}.recording_judge", "judge_recording"),
    (f"{RECORDINGS}.recording_mapping", "*"),  # every function of the module
)
DENIED_MODULES: Final = (
    "hardware.operations",
    "hardware.library_import",
    "sourcing.service",
    "connectors.runtime",
    "hardware.detect",
    "hardware.in_graph",
    "hardware.topology",
    "hardware.ssh_host_release",
    "agent.tools.hardware_update_card",
    "agent.tools.sim_mapping",
    "agent.tools.bench_map_channel",
)
DENIED_FUNCTIONS: Final = (
    ("hardware.store", "attach_part"),
    ("hardware.store", "create_part"),
    ("hardware.store", "put_entity_config"),
    ("hardware.ssh_host_survey", "_upsert"),
    ("hardware.ssh_host_survey", "_merge"),
    ("hardware.ssh_host_survey", "record_survey"),
    ("hardware.ssh_host_devices", "set_via"),
    ("hardware.detection_service", "update_inspected_board"),
    ("livebench.runs.baseline_setting", "apply_baseline"),
)
STOPS: Final = (  # allowed writers of their own rows; the walk neither flags nor enters them
    ("graph.findings", "raise_finding"),
    ("livebench.runs.store", "save"),
    ("livebench.runs.store", "new_record"),
    ("livebench.findings.session_checks", "write_missing_signals"),
)
NOT_BUILT_YET: Final[tuple[str, ...]] = ()  # P6-17's card exists: its module is denied outright
WRITTEN_ATTRS: Final = frozenset({"attrs", "external_ref", "deleted_at", "name", "version"})
MUTATORS: Final = frozenset({"update", "setdefault", "pop", "popitem", "clear"})
ENTITY: Final = "GraphEntity"
OWN_INSTANCE: Final = frozenset({"self", "cls"})
PACKAGE: Final = "solus_api"

Ref = tuple[str, str]  # (module, qualified name); the name "" is the module itself


@dataclass(frozen=True)
class _PwModule:
    name: str
    imports: dict[str, Ref]
    defs: dict[str, ast.AST]  # "func" and "Class.method" -> node
    classes: dict[str, tuple[str, ...]]  # "Class" -> its method names


@dataclass(frozen=True)
class _PwIndex:
    modules: dict[str, _PwModule]
    names: frozenset[str]


def _pw_dotted(root: Path, path: Path) -> tuple[str, bool]:
    parts = list(path.relative_to(root).with_suffix("").parts)
    is_package = bool(parts) and parts[-1] == "__init__"
    if is_package:
        parts.pop()
    return ".".join(parts), is_package


def _pw_below(name: str) -> str | None:
    """A dotted name below the package ("" for the package itself), or None for a foreign one."""
    if name == PACKAGE:
        return ""
    return name.removeprefix(PACKAGE + ".") if name.startswith(PACKAGE + ".") else None


def _pw_from_module(node: ast.ImportFrom, here: str, is_package: bool) -> str | None:
    if not node.level:
        return _pw_below(node.module) if node.module else None
    parts = here.split(".") if here else []
    base = parts if is_package else parts[:-1]
    base = base[: len(base) - (node.level - 1)]
    return ".".join([*base, *([node.module] if node.module else [])])


def _pw_imports(
    node: ast.AST, here: str, is_package: bool, names: frozenset[str]
) -> Iterator[tuple[str, Ref]]:
    """(local name, target) for one import statement; a target naming a module has the name ""."""
    if isinstance(node, ast.Import):
        for alias in node.names:
            below = _pw_below(alias.name)
            if below is not None:
                yield (
                    (alias.asname or alias.name.split(".")[0]),
                    (below if alias.asname else "", ""),
                )
    elif isinstance(node, ast.ImportFrom):
        module = _pw_from_module(node, here, is_package)
        if module is None:
            return
        for alias in node.names:
            child = f"{module}.{alias.name}" if module else alias.name
            target = (child, "") if child in names else (module, alias.name)
            yield (alias.asname or alias.name), target


def _pw_parse(root: Path) -> _PwIndex:
    trees = {}
    for path in sorted(root.rglob("*.py")):
        name, is_package = _pw_dotted(root, path)
        trees[name] = (ast.parse(path.read_text(encoding="utf-8")), is_package)
    names = frozenset(trees)
    modules: dict[str, _PwModule] = {}
    for name, (tree, is_package) in trees.items():
        imports: dict[str, Ref] = {}
        for node in ast.walk(tree):
            imports.update(_pw_imports(node, name, is_package, names))
        defs: dict[str, ast.AST] = {}
        classes: dict[str, tuple[str, ...]] = {}
        for node in tree.body:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                defs[node.name] = node
            elif isinstance(node, ast.ClassDef):
                methods = [
                    m for m in node.body if isinstance(m, ast.FunctionDef | ast.AsyncFunctionDef)
                ]
                classes[node.name] = tuple(m.name for m in methods)
                defs.update({f"{node.name}.{m.name}": m for m in methods})
        modules[name] = _PwModule(name, imports, defs, classes)
    return _PwIndex(modules, names)


def _pw_denied(module: str, name: str) -> bool:
    return any(module == d or module.startswith(d + ".") for d in DENIED_MODULES) or (
        (module, name) in DENIED_FUNCTIONS
    )


def _pw_chain(node: ast.expr) -> list[str] | None:
    """`a.b.c` as ["a", "b", "c"], or None when the base is not a plain name."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    return [node.id, *reversed(parts)]


def _pw_resolve(
    index: _PwIndex, module: _PwModule, owner: str | None, chain: list[str]
) -> list[Ref]:
    """The reference one dotted chain makes, resolved to a (module, name) target."""
    head, rest = chain[0], chain[1:]
    if head in OWN_INSTANCE and owner and rest:
        return [(module.name, f"{owner}.{rest[0]}")]
    if head in module.defs or head in module.classes:
        return [(module.name, f"{head}.{rest[0]}" if rest else head)]
    target = module.imports.get(head)
    if target is None:
        return []
    current, name = target
    for part in rest:
        if name:
            break  # a name defined in a module: what follows is an attribute of it
        child = f"{current}.{part}" if current else part
        if child in index.names:
            current = child
        else:
            name = part
    return [(current, name)]


def _pw_follow(index: _PwIndex, ref: Ref, seen: frozenset[Ref] = frozenset()) -> list[Ref]:
    """The functions a reference reaches: a class is all its methods, a re-export is what it
    re-exports."""
    module_name, name = ref
    module = index.modules.get(module_name)
    if module is None or not name or ref in seen:
        return []
    if name in module.defs:
        return [ref]
    if name in module.classes:
        return [(module_name, f"{name}.{m}") for m in module.classes[name]]
    reexport = module.imports.get(name)
    return _pw_follow(index, reexport, seen | {ref}) if reexport else []


class _PwScan(ast.NodeVisitor):
    """The references and the writes of one function body (annotations are not code)."""

    def __init__(self, index: _PwIndex, module: _PwModule, owner: str | None) -> None:
        self.index, self.module, self.owner = index, module, owner
        self.refs: list[Ref] = []
        self.writes: list[str] = []

    def visit_arg(self, node: ast.arg) -> None:  # the annotation is skipped
        return

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self.visit(node.target)
        if node.value:
            self.visit(node.value)
        self._assigned([node.target])

    def _function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for part in (*node.decorator_list, *node.args.defaults, *node.args.kw_defaults):
            if part:
                self.visit(part)
        for statement in node.body:
            self.visit(statement)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._function(node)

    def _reference(self, node: ast.expr) -> bool:
        chain = _pw_chain(node)
        if chain is not None:
            self.refs.extend(_pw_resolve(self.index, self.module, self.owner, chain))
        return chain is not None

    def visit_Name(self, node: ast.Name) -> None:
        self._reference(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if not self._reference(node):
            self.generic_visit(node)

    def _assigned(self, targets: list[ast.expr]) -> None:
        for target in targets:
            if isinstance(target, ast.Tuple | ast.List):
                self._assigned(list(target.elts))
                continue
            node = target.value if isinstance(target, ast.Subscript) else target
            if isinstance(node, ast.Attribute) and node.attr in WRITTEN_ATTRS:
                chain = _pw_chain(node.value)
                if not (chain and len(chain) == 1 and chain[0] in OWN_INSTANCE):
                    self.writes.append(f"assigns .{node.attr}")

    def visit_Assign(self, node: ast.Assign) -> None:
        self.generic_visit(node)
        self._assigned(node.targets)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        self.generic_visit(node)
        self._assigned([node.target])

    def visit_Call(self, node: ast.Call) -> None:
        self.generic_visit(node)
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
        if name == ENTITY or (name == "insert" and any(_pw_is_entity(a) for a in node.args)):
            self.writes.append(f"constructs {ENTITY}")
        if isinstance(func, ast.Attribute) and func.attr in MUTATORS:
            inner = func.value
            if isinstance(inner, ast.Attribute) and inner.attr in WRITTEN_ATTRS:
                self.writes.append(f"changes .{inner.attr}")
        if name == "setattr" and len(node.args) > 1:
            key = node.args[1]
            if isinstance(key, ast.Constant) and key.value in WRITTEN_ATTRS:
                self.writes.append(f"assigns .{key.value}")


def _pw_is_entity(node: ast.expr) -> bool:
    return (isinstance(node, ast.Name) and node.id == ENTITY) or (
        isinstance(node, ast.Attribute) and node.attr == ENTITY
    )


def _pw_scan(index: _PwIndex, ref: Ref) -> _PwScan:
    module = index.modules[ref[0]]
    owner = ref[1].split(".")[0] if "." in ref[1] else None
    scan = _PwScan(index, module, owner)
    scan.visit(module.defs[ref[1]])
    return scan


def _pw_entries(index: _PwIndex, entry_points: tuple[Ref, ...]) -> list[Ref] | str:
    found: list[Ref] = []
    for module_name, name in entry_points:
        module = index.modules.get(module_name)
        if module is None or (name != "*" and name not in module.defs):
            return f"entry point {module_name}.{name} does not exist"
        found.extend((module_name, n) for n in module.defs if name in ("*", n))
    return found


def part_writer_offenders(root: Path, entry_points: tuple[Ref, ...] = ENTRY_POINTS) -> list[str]:
    """`entry -> ... -> function: what` for every writer the entry points reach."""
    index = _pw_parse(root)
    entries = _pw_entries(index, entry_points)
    if isinstance(entries, str):
        return [entries]
    stops = set(STOPS)
    parents: dict[Ref, Ref | None] = {entry: None for entry in entries}
    queue = deque(entries)
    offenders: list[str] = []

    def path(ref: Ref) -> str:
        names: list[str] = []
        node: Ref | None = ref
        while node is not None:
            names.append(f"{node[0]}.{node[1]}")
            node = parents[node]
        return " -> ".join(reversed(names))

    while queue:
        ref = queue.popleft()
        scan = _pw_scan(index, ref)
        offenders.extend(f"{path(ref)}: {write}" for write in scan.writes)
        for target in scan.refs:
            if _pw_denied(*target):
                offenders.append(f"{path(ref)}: reaches {target[0]}.{target[1] or '*'}")
            for nxt in _pw_follow(index, target):
                if nxt not in parents and nxt not in stops:
                    parents[nxt] = ref
                    queue.append(nxt)
    return sorted(set(offenders))


def test_the_import_path_reaches_no_part_writer() -> None:
    assert part_writer_offenders(SRC_ROOT) == []


def test_every_entry_point_stop_and_deny_name_exists_in_the_tree() -> None:
    """A rename must not switch the ratchet off silently."""
    index = _pw_parse(SRC_ROOT)
    assert not isinstance(_pw_entries(index, ENTRY_POINTS), str)
    for module, name in (*STOPS, *DENIED_FUNCTIONS):
        assert name in index.modules[module].defs, (module, name)
    for denied in DENIED_MODULES:
        assert denied in index.names or denied in NOT_BUILT_YET, denied
    for later in NOT_BUILT_YET:  # the tolerance ends the day the card exists
        assert later not in index.names, f"{later} exists now: drop it from NOT_BUILT_YET"


def test_the_walk_really_crosses_modules_and_methods() -> None:
    """The graph is not empty: the job runner's start reaches its own stages, and those reach
    the filing and the judging (the converter is its own entry point: the runner holds it as an
    injected callable the walk cannot follow)."""
    index = _pw_parse(SRC_ROOT)
    seen = set(_pw_scan(index, (f"{RECORDINGS}.import_jobs", "RecordingImports._run_job")).refs)
    stages = _pw_scan(index, (f"{RECORDINGS}.import_jobs", "RecordingImports._stages")).refs
    assert (f"{RECORDINGS}.import_jobs", "RecordingImports._stages") in seen
    assert (f"{RECORDINGS}.import_filing", "file_recording") in stages
    assert (f"{RECORDINGS}.import_jobs", "RecordingImports._judged") in stages


def _write(root: Path, files: dict[str, str]) -> None:
    for relative, text in files.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)


_ENTRY: Final = (("entry", "go"),)
_HARDWARE: Final = {
    "hardware/__init__.py": "",
    "hardware/store.py": "def attach_part() -> None: ...\ndef read_part() -> None: ...\n",
    "hardware/operations.py": "def run() -> None: ...\n",
}


def test_ratchet_catches_each_planted_writer(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            **_HARDWARE,
            "entry.py": "from solus_api.helper import make\n\ndef go() -> None:\n    make()\n",
            "helper.py": (
                "from solus_api.hardware import store, operations as ops\n"
                "from solus_api.hardware.store import attach_part as attach\n"
                "from solus_api.models import GraphEntity\n\n"
                "def make() -> None:\n"
                "    row = GraphEntity(kind='part')\n"
                "    row.attrs = {}\n"
                "    row.external_ref = 'x'\n"
                "    row.attrs['k'] = 1\n"
                "    row.attrs.update(a=1)\n"
                "    row.name += 'x'\n"
                "    row.deleted_at, other = None, 1\n"
                "    setattr(row, 'version', 2)\n"
                "    store.attach_part()\n"
                "    attach()\n"
                "    ops.run()\n"
            ),
        },
    )
    assert part_writer_offenders(tmp_path, _ENTRY) == [
        "entry.go -> helper.make: assigns .attrs",
        "entry.go -> helper.make: assigns .deleted_at",
        "entry.go -> helper.make: assigns .external_ref",
        "entry.go -> helper.make: assigns .name",
        "entry.go -> helper.make: assigns .version",
        "entry.go -> helper.make: changes .attrs",
        "entry.go -> helper.make: constructs GraphEntity",
        "entry.go -> helper.make: reaches hardware.operations.run",
        "entry.go -> helper.make: reaches hardware.store.attach_part",
    ]


def test_ratchet_follows_function_level_imports_methods_classes_and_reexports(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        {
            **_HARDWARE,
            "pkg/__init__.py": "from .inner import Writer\n",
            "pkg/inner.py": (
                "from solus_api.hardware.store import attach_part\n\n"
                "class Writer:\n"
                "    def __init__(self) -> None:\n"
                "        self.name = 'its own field'\n"
                "    def write(self) -> None:\n"
                "        self.row.attrs = {}\n"
                "        self._deep()\n"
                "    def _deep(self) -> None:\n"
                "        attach_part()\n"
            ),
            "entry.py": (
                "def go() -> None:\n    from solus_api.pkg import Writer\n\n    Writer()\n"
            ),
        },
    )
    assert part_writer_offenders(tmp_path, _ENTRY) == [
        "entry.go -> pkg.inner.Writer._deep: reaches hardware.store.attach_part",
        "entry.go -> pkg.inner.Writer.write: assigns .attrs",
    ]


def test_ratchet_catches_a_module_attribute_call_and_a_plain_import(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            **_HARDWARE,
            "entry.py": (
                "import solus_api.hardware.operations\n"
                "import solus_api.hardware.store as hs\n\n"
                "def go() -> None:\n"
                "    solus_api.hardware.operations.run()\n"
                "    hs.attach_part()\n"
            ),
        },
    )
    assert part_writer_offenders(tmp_path, _ENTRY) == [
        "entry.go: reaches hardware.operations.run",
        "entry.go: reaches hardware.store.attach_part",
    ]


def test_ratchet_ignores_reads_unreached_writers_stops_and_annotations(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            **_HARDWARE,
            "graph/__init__.py": "",
            "graph/findings.py": "def raise_finding() -> None:\n    row = GraphEntity()\n",
            "livebench/__init__.py": "",
            "livebench/runs/__init__.py": "",
            "livebench/runs/store.py": (
                "def save() -> None:\n    row.attrs = {}\n\n"
                "def new_record() -> None:\n    return GraphEntity()\n"
            ),
            "unreached.py": "def other() -> None:\n    GraphEntity()\n",
            "entry.py": (
                "from solus_api.graph.findings import raise_finding\n"
                "from solus_api.hardware.store import read_part\n"
                "from solus_api.hardware.operations import run\n"
                "from solus_api.livebench.runs import store\n\n"
                "def go(row: 'GraphEntity') -> 'GraphEntity':\n"
                "    raise_finding()\n"
                "    store.save()\n"
                "    store.new_record()\n"
                "    read_part()\n"
                "    return row.name\n"
            ),
        },
    )
    assert part_writer_offenders(tmp_path, _ENTRY) == []


def test_ratchet_reports_a_missing_entry_point(tmp_path: Path) -> None:
    _write(tmp_path, {"entry.py": "def other() -> None: ...\n"})
    assert part_writer_offenders(tmp_path, _ENTRY) == ["entry point entry.go does not exist"]
