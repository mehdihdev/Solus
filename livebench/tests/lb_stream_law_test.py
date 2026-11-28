"""The streamer's law (P10-03; spec 1.20): what each module of the robot's streamer may do.

The streamer runs on the robot's own Python, 3.8 or later, with its standard library only (and
the computer's own `cryptography`, imported inside `wire.py`'s loader alone). This test holds
the WHOLE per-module table of 1.20 over every `livebench/stream/robot/*.py` that exists (a
module of the table not written yet is skipped, so P10-04 to P10-07 never edit this file):
which module may start a child and with which argv[0], which may open a socket and of what
kind, which may write files and where; nowhere `ctypes`, `shell=True`, eval or an import
machinery, a send on a CAN socket, a ROS word outside `ros_reader.py`, or an encoder's name.
Each rule is proved by an injected offender, and the shapes later cards need by an allowed one.
"""

from __future__ import annotations

import ast
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

import livebench

ROBOT_PYTHON = (3, 8)  # the oldest Python the streamer runs on
ROBOT_DIR = Path(livebench.__file__).resolve().parent / "stream" / "robot"
# standard-library modules no robot module imports (a C bridge, import machinery, code loading)
FORBIDDEN_MODULES = frozenset(
    {"ctypes", "importlib", "pickle", "marshal", "multiprocessing", "pty", "code", "runpy"}
)
NEWER_THAN_ROBOT = frozenset({"graphlib", "zoneinfo", "tomllib"})  # not in Python 3.8
ROS_WORDS = re.compile(r"rclpy|sensor_msgs|compressedimage|rosbag2|ros2msg|\bcdr\b", re.I)
ENCODER_NAMES = re.compile(r"x264enc|libx264|libvpx|gst-launch|gst-inspect|ffmpeg", re.I)
TTY_WORDS = re.compile(r"/dev/(tty|serial|cu\.)")  # the streamer opens no serial device (6.1)


@dataclass(frozen=True)
class _LawRow:
    subprocess: str | None = None  # "sh", "encoders" or "definitions": whose argv[0]
    socket: str | None = None  # "udp" or "local" (UDP on 127.0.0.1, CAN receive)
    writes: str | None = None  # "recordings", "run_folder", "install" or "tempdir"


LAW_TABLE = {
    "children.py": _LawRow(subprocess="sh"),
    "encoders.py": _LawRow(subprocess="encoders"),
    "link.py": _LawRow(socket="udp"),
    "sources.py": _LawRow(socket="local"),
    "recorder.py": _LawRow(writes="recordings"),
    "recordings.py": _LawRow(writes="recordings"),
    "streamer.py": _LawRow(writes="run_folder"),
    "install.py": _LawRow(writes="install"),
    "probe.py": _LawRow(subprocess="definitions", writes="tempdir"),
    "entry.py": _LawRow(),
    "wire.py": _LawRow(),
    "ros_reader.py": _LawRow(),
    "__init__.py": _LawRow(),
}
_LAW_SUBPROCESS_CALLS = frozenset({"Popen", "run", "call", "check_call", "check_output"})
_LAW_OS_CHILDREN = re.compile(r"system|popen|exec\w*|spawn\w*|posix_spawn\w*|fork\w*")
_LAW_OS_WRITES = frozenset({
    "mkdir", "makedirs", "rename", "renames", "replace", "remove", "unlink", "rmdir",
    "removedirs", "symlink", "link", "chmod", "chown", "lchown", "truncate", "ftruncate",
    "mkfifo", "mknod", "utime",
})  # fmt: skip
_LAW_PATH_WRITES = frozenset({
    "write_text", "write_bytes", "touch", "symlink_to", "hardlink_to", "rmdir",
})  # fmt: skip
_LAW_WRITE_FLAGS = frozenset({"O_WRONLY", "O_RDWR", "O_CREAT", "O_TRUNC", "O_APPEND"})
_LAW_GENERICS = frozenset({"list", "dict", "set", "tuple", "frozenset", "type"})


class _LawModule:
    """One module's source, its tree, a parent map and its module-level name bindings."""

    def __init__(self, name: str, text: str) -> None:
        self.name, self.text = name, text
        self.tree = ast.parse(text)
        self.parents = {id(c): p for p in ast.walk(self.tree) for c in ast.iter_child_nodes(p)}
        self.bound: dict[str, ast.AST] = {}
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        self.bound[target.id] = node.value

    def ancestors(self, node: ast.AST) -> list[ast.AST]:
        out = []
        while id(node) in self.parents:
            node = self.parents[id(node)]
            out.append(node)
        return out

    def function_name(self, node: ast.AST) -> str:
        for up in self.ancestors(node):
            if isinstance(up, ast.FunctionDef | ast.AsyncFunctionDef):
                return up.name
        return ""

    def calls(self) -> list[ast.Call]:
        return [n for n in ast.walk(self.tree) if isinstance(n, ast.Call)]

    def resolve(self, node: ast.AST) -> ast.AST:
        """A name bound once at module level stands for its value (one step)."""
        if isinstance(node, ast.Name) and node.id in self.bound:
            return self.bound[node.id]
        return node


def _law_dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_law_dotted(node.value)}.{node.attr}"
    return ""


# --- the rules: each returns the module's violations, as short words -----------------------


def _law_py38(mod: _LawModule) -> list[str]:
    try:
        ast.parse(mod.text, feature_version=ROBOT_PYTHON)
    except SyntaxError:
        return ["py38: syntax"]
    bad = []
    annotated: set[int] = set()
    for node in ast.walk(mod.tree):
        notes = [getattr(node, "annotation", None), getattr(node, "returns", None)]
        annotated |= {id(n) for note in notes if note is not None for n in ast.walk(note)}
    for node in ast.walk(mod.tree):
        if isinstance(node, ast.Subscript) and id(node) not in annotated:
            if isinstance(node.value, ast.Name) and node.value.id in _LAW_GENERICS:
                bad.append("py38: a builtin generic at run time")
        if isinstance(node, ast.Attribute) and node.attr in {"removeprefix", "removesuffix"}:
            bad.append("py38: a 3.9 string method")
        if isinstance(node, ast.keyword) and node.arg == "strict":
            bad.append("py38: zip(strict=)")
    future = any(
        isinstance(n, ast.ImportFrom) and n.module == "__future__"
        and any(a.name == "annotations" for a in n.names)
        for n in mod.tree.body
    )  # fmt: skip
    if annotated and not future:
        bad.append("py38: annotations without the __future__ import")
    return bad


def _law_import_ok(mod: _LawModule, node: ast.AST, top: str, row: _LawRow) -> str | None:
    if top in FORBIDDEN_MODULES or top in NEWER_THAN_ROBOT:
        return f"import: {top}"
    if top == "cryptography":
        guarded = any(isinstance(u, ast.FunctionDef | ast.Try) for u in mod.ancestors(node))
        return None if mod.name == "wire.py" and guarded else "import: cryptography"
    if top == "livebench":
        module = node.module if isinstance(node, ast.ImportFrom) else None
        allowed = mod.name == "encoders.py" and module == "livebench.definitions"
        return None if allowed else "import: livebench"
    if top not in sys.stdlib_module_names:
        return f"import: {top}"
    rules = {
        "subprocess": row.subprocess is not None, "socket": row.socket is not None,
        "threading": mod.name == "children.py", "_thread": False, "concurrent": False,
        "tempfile": row.writes == "tempdir", "shutil": row.writes is not None,
    }  # fmt: skip
    return None if rules.get(top, True) else f"import: {top}"


def _law_imports(mod: _LawModule, row: _LawRow) -> list[str]:
    bad = []
    siblings = {n[:-3] for n in LAW_TABLE} | (
        {"stream_encoders"} if mod.name == "encoders.py" else set()
    )
    for node in ast.walk(mod.tree):
        if isinstance(node, ast.ImportFrom) and node.level:
            names = {a.name for a in node.names}
            if node.level > 1 or node.module or not names <= siblings:
                bad.append("import: not a sibling")
            continue
        tops = (
            [a.name.split(".")[0] for a in node.names] if isinstance(node, ast.Import)
            else [str(node.module).split(".")[0]] if isinstance(node, ast.ImportFrom) else []
        )  # fmt: skip
        bad += [err for top in tops if (err := _law_import_ok(mod, node, top, row))]
    return bad


def _law_dangerous(mod: _LawModule, row: _LawRow) -> list[str]:
    bad = []
    if re.search(r"\bctypes\b", mod.text):
        bad.append("ctypes")
    for call in mod.calls():
        name = _law_dotted(call.func)
        if name in {"eval", "exec", "compile", "__import__", "breakpoint", "input"}:
            bad.append(f"eval: {name}")
        for kw in call.keywords:
            if kw.arg == "shell" and not (
                isinstance(kw.value, ast.Constant) and kw.value.value is False
            ):
                bad.append("shell")
            if kw.arg == "executable" and name.startswith("subprocess"):
                bad.append("subprocess: executable")
        if name.startswith("os.") and _LAW_OS_CHILDREN.fullmatch(name[3:]):
            bad.append(f"subprocess: {name}")
        if name in {"os.kill", "os.killpg"} and row.subprocess is None:
            bad.append(f"kill: {name}")
    return bad


def _law_argv0_ok(mod: _LawModule, first: ast.AST, row: _LawRow) -> bool:
    first = mod.resolve(first)
    if row.subprocess == "sh":
        return isinstance(first, ast.Constant) and first.value == "/bin/sh"
    if row.subprocess == "encoders":
        return isinstance(first, ast.Attribute) and _law_dotted(first.value) == "stream_encoders"
    # the probe: a name of the definitions text appended after it (never bound in probe.py)
    return isinstance(first, ast.Name) and first.id.isupper() and first.id not in mod.bound


def _law_argv(mod: _LawModule, call: ast.Call) -> ast.AST | None:
    argv: ast.AST | None = (
        call.args[0]
        if call.args
        else next((k.value for k in call.keywords if k.arg == "args"), None)
    )
    if argv is None:
        return None
    for _ in range(2):  # a module name, or a name bound in the calling function
        if isinstance(argv, ast.Name):
            func = next((u for u in mod.ancestors(call) if isinstance(u, ast.FunctionDef)), None)
            local = [
                n.value for n in ast.walk(func) if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == argv.id for t in n.targets)
            ] if func is not None else []  # fmt: skip
            argv = local[-1] if local else mod.resolve(argv)
        if isinstance(argv, ast.BinOp):
            argv = argv.left
    if isinstance(argv, ast.List | ast.Tuple) and argv.elts:
        return argv.elts[0]
    return None


def _law_children(mod: _LawModule, row: _LawRow) -> list[str]:
    from_subprocess = {
        a.asname or a.name for n in ast.walk(mod.tree)
        if isinstance(n, ast.ImportFrom) and n.module == "subprocess" for a in n.names
    }  # fmt: skip
    bad = []
    for call in mod.calls():
        name = _law_dotted(call.func)
        child = name in from_subprocess or (
            name.startswith("subprocess.") and name.split(".")[1] in _LAW_SUBPROCESS_CALLS
        )
        if not child:
            continue
        first = _law_argv(mod, call)
        if row.subprocess is None or first is None or not _law_argv0_ok(mod, first, row):
            bad.append(f"argv: {name}")
    return bad


def _law_sockets(mod: _LawModule, row: _LawRow) -> list[str]:
    bad = []
    names = {n.id for n in ast.walk(mod.tree) if isinstance(n, ast.Name)}
    names |= {n.attr for n in ast.walk(mod.tree) if isinstance(n, ast.Attribute)}
    if names & {"SOCK_STREAM", "SOCK_SEQPACKET", "create_server", "create_connection"}:
        bad.append("socket: not a datagram socket")
    for call in mod.calls():
        method = call.func.attr if isinstance(call.func, ast.Attribute) else ""
        if method in {"listen", "accept", "connect_ex"} and row.socket is not None:
            bad.append(f"socket: {method}")
        if method == "bind" and call.args and isinstance(call.args[0], ast.Tuple):
            host = call.args[0].elts[0] if call.args[0].elts else None
            text = host.value if isinstance(host, ast.Constant) else None
            address = isinstance(text, str) and re.fullmatch(r"[0-9a-fA-F.:]*", text)
            if address and (row.socket != "local" or text != "127.0.0.1"):  # a CAN bind is a name
                bad.append("socket: a bind address that is not loopback")
    return bad


def _law_can_send(mod: _LawModule) -> list[str]:
    """The variable a CAN socket is bound to is never the receiver of a send."""
    can_vars = set()
    for node in ast.walk(mod.tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            words = {_law_dotted(n).rsplit(".", 1)[-1] for n in ast.walk(node.value)}
            if words & {"AF_CAN", "PF_CAN"}:
                can_vars |= {_law_dotted(t) for t in node.targets} - {""}
    sends = {"send", "sendto", "sendall", "sendmsg", "sendfile", "write"}
    return [
        "can_send" for call in mod.calls()
        if isinstance(call.func, ast.Attribute) and call.func.attr in sends
        and _law_dotted(call.func.value) in can_vars
    ]  # fmt: skip


def _law_is_write(mod: _LawModule, call: ast.Call) -> bool:
    name = _law_dotted(call.func)
    method = call.func.attr if isinstance(call.func, ast.Attribute) else name
    if name in {"open", "io.open", "os.fdopen"}:
        mode = (
            call.args[1]
            if len(call.args) > 1
            else next((k.value for k in call.keywords if k.arg == "mode"), ast.Constant("r"))
        )
        return not (isinstance(mode, ast.Constant) and not set(str(mode.value)) & set("wax+"))
    if name == "os.open":
        flags = mod.resolve(call.args[1]) if len(call.args) > 1 else ast.Constant(0)
        words = {_law_dotted(n).rsplit(".", 1)[-1] for n in ast.walk(flags)}
        return bool(words & _LAW_WRITE_FLAGS) or len(call.args) > 2
    if name.startswith(("shutil.", "tempfile.")):
        return True
    return (name.startswith("os.") and method in _LAW_OS_WRITES) or method in _LAW_PATH_WRITES


def _law_writes(mod: _LawModule, row: _LawRow) -> list[str]:
    bad = []
    for call in mod.calls():
        if not _law_is_write(mod, call):
            continue
        name = _law_dotted(call.func)
        in_helper = mod.function_name(call).startswith("_st_run")
        temporary = name in {"tempfile.mkdtemp", "shutil.rmtree"}
        allowed = row.writes in {"recordings", "install"}
        allowed = allowed or (row.writes == "run_folder" and in_helper)
        if not (allowed or (row.writes == "tempdir" and temporary)):
            bad.append(f"write: {name or 'a call'}")
    return bad


def _law_words(mod: _LawModule) -> list[str]:
    bad = []
    if mod.name != "ros_reader.py" and ROS_WORDS.search(mod.text):
        bad.append("ros_word")
    if ENCODER_NAMES.search(mod.text):
        bad.append("encoder_name")
    if TTY_WORDS.search(mod.text):  # READER_CODE is text of ros_reader.py: it is searched too
        bad.append("tty_word")
    return bad


def _law_violations(name: str, text: str) -> list[str]:
    row = LAW_TABLE.get(name)
    if row is None:
        return ["unknown: a module outside the law's table"]
    mod = _LawModule(name, text)
    return (
        _law_py38(mod) + _law_imports(mod, row) + _law_dangerous(mod, row)
        + _law_children(mod, row) + _law_sockets(mod, row) + _law_can_send(mod)
        + _law_writes(mod, row) + _law_words(mod)
    )  # fmt: skip


# --- the streamer's own modules -------------------------------------------------------------


def test_every_module_of_the_streamer_is_in_the_table() -> None:
    present = {p.name for p in ROBOT_DIR.glob("*.py")}
    assert present - set(LAW_TABLE) == set()
    assert {"__init__.py", "entry.py", "streamer.py", "wire.py", "link.py"} <= present


@pytest.mark.parametrize("name", sorted(LAW_TABLE))
def test_each_module_keeps_its_row_of_the_law(name: str) -> None:
    path = ROBOT_DIR / name
    if not path.exists():
        pytest.skip(f"{name} is a later card's")
    assert _law_violations(name, path.read_text(encoding="utf-8")) == []


def test_the_encoder_definitions_packed_with_the_streamer_name_no_tty() -> None:
    definitions = ROBOT_DIR.parent.parent / "definitions" / "stream_encoders.py"
    assert not TTY_WORDS.search(definitions.read_text(encoding="utf-8"))


def test_the_streamer_tree_keeps_python_38_syntax_under_its_own_ruff_target() -> None:
    assert 'target-version = "py38"' in (ROBOT_DIR / "ruff.toml").read_text(encoding="utf-8")


# --- each rule, proved by an offender -------------------------------------------------------

_LAW_OFFENDERS = [
    ("wire.py", "match x:\n    case 1:\n        pass\n", "py38"),
    ("wire.py", "x = list[int]\n", "py38"),
    ("wire.py", "def f(a: int) -> int:\n    return a\n", "py38"),
    ("wire.py", "y = 'ab'.removeprefix('a')\n", "py38"),
    ("wire.py", "z = zip([1], [2], strict=True)\n", "py38"),
    ("wire.py", "import requests\n", "import"),
    ("wire.py", "import cryptography\n", "import"),
    ("link.py", "def f():\n    from cryptography import x\n", "import"),
    ("wire.py", "from .. import other\n", "import"),
    ("wire.py", "from . import stream_encoders\n", "import"),
    ("wire.py", "import zoneinfo\n", "import"),
    ("link.py", "from livebench.definitions import stream_encoders\n", "import"),
    ("streamer.py", "import threading\n", "import"),
    ("link.py", "import ctypes\n", "ctypes"),
    ("link.py", "import importlib\n", "import"),
    ("streamer.py", "eval('1')\n", "eval"),
    ("streamer.py", "__import__('os')\n", "eval"),
    ("children.py", "import subprocess\nsubprocess.run(['/bin/sh'], shell=True)\n", "shell"),
    ("link.py", "import subprocess\n", "import"),
    ("streamer.py", "import os\nos.system('x')\n", "subprocess"),
    ("streamer.py", "import os\nos.execv('/bin/sh', [])\n", "subprocess"),
    ("children.py", "import subprocess\nsubprocess.Popen(['/usr/bin/python3'])\n", "argv"),
    ("children.py", "import subprocess\ndef f(a):\n    subprocess.Popen(a)\n", "argv"),
    ("children.py", "from subprocess import Popen\nPopen(['/bin/bash'])\n", "argv"),
    ("encoders.py", "import subprocess\nsubprocess.Popen(['/usr/bin/x'])\n", "argv"),
    ("probe.py", "import subprocess\nGO = '/bin/x'\nsubprocess.run([GO])\n", "argv"),
    ("streamer.py", "import os\nos.kill(1, 9)\n", "kill"),
    ("streamer.py", "import socket\n", "import"),
    ("link.py", "import socket\ns = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n", "socket"),
    ("link.py", "import socket\ns = socket.socket()\ns.listen(1)\n", "socket"),
    ("link.py", "import socket\ns = socket.socket()\ns.bind(('0.0.0.0', 0))\n", "socket"),
    ("sources.py", "import socket\ns = socket.socket()\ns.bind(('0.0.0.0', 9))\n", "socket"),
    ("sources.py", "import socket\nc = socket.socket(socket.AF_CAN, 3, 1)\nc.send(b'x')\n",
     "can_send"),
    (
        "sources.py",
        "import socket\nclass A:\n    def f(self, make):\n"
        "        self.can = make(socket.PF_CAN, socket.SOCK_RAW, socket.CAN_RAW)\n"
        "        self.can.sendto(b'', ('can0',))\n",
        "can_send",
    ),
    ("wire.py", "open('x', 'w')\n", "write"),
    ("wire.py", "open('x', mode)\n", "write"),
    ("link.py", "import os\nos.open('x', os.O_WRONLY)\n", "write"),
    ("link.py", "import os\nFLAGS = os.O_CREAT | os.O_RDONLY\nos.open('x', FLAGS)\n", "write"),
    ("entry.py", "import os\nos.mkdir('x')\n", "write"),
    ("wire.py", "from pathlib import Path\nPath('x').write_text('y')\n", "write"),
    ("streamer.py", "import shutil\ndef _st_other():\n    shutil.rmtree('x')\n", "write"),
    ("probe.py", "import shutil\nshutil.copy('a', 'b')\n", "write"),
    ("link.py", "# one cdr message\n", "ros_word"),
    ("streamer.py", "x = 'rclpy'\n", "ros_word"),
    ("children.py", "x = 'sensor_msgs/msg/Image'\n", "ros_word"),
    ("encoders.py", "X = 'x264enc'\n", "encoder_name"),
    ("ros_reader.py", "X = '/usr/bin/ffmpeg'\n", "encoder_name"),
    ("link.py", "P = '/dev/ttyUSB0'\n", "tty_word"),
    ("streamer.py", "def f():\n    return open('/dev/ttyACM1', 'rb')\n", "tty_word"),
    ("ros_reader.py", "READER_CODE = 'open(\"/dev/serial/by-id/x\")'\n", "tty_word"),
    ("extra.py", "x = 1\n", "unknown"),
]  # fmt: skip


@pytest.mark.parametrize(
    ("name", "source", "word"),
    _LAW_OFFENDERS,
    ids=[f"o{i:02d}" for i in range(len(_LAW_OFFENDERS))],
)
def test_each_rule_refuses_its_offender(name: str, source: str, word: str) -> None:
    found = _law_violations(name, source)
    assert any(v.split(":")[0] == word for v in found), found


_LAW_ALLOWED = [
    ("children.py", "import subprocess\n"
     "subprocess.Popen(['/bin/sh', '-c', T, 'sh'], close_fds=True)\n"),
    ("children.py", "import os\nimport threading\nos.killpg(1, 9)\n"),
    ("children.py", "import subprocess\nSH = '/bin/sh'\ndef f(t):\n    argv = [SH, '-c', t]\n"
     "    return subprocess.Popen(argv, start_new_session=True)\n"),
    ("encoders.py", "import subprocess\ntry:\n    from . import stream_encoders\n"
     "except ImportError:\n    from livebench.definitions import stream_encoders\n"
     "subprocess.Popen([stream_encoders.LAUNCH] + list(stream_encoders.PIPE))\n"),
    ("probe.py", "import shutil, subprocess, tempfile\nd = tempfile.mkdtemp()\n"
     "subprocess.run([INSPECT, 'x'], timeout=5)\nshutil.rmtree(d)\n"),
    ("sources.py", "import socket\ns = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
     "s.bind(('127.0.0.1', 9000))\nc = socket.socket(socket.AF_CAN, socket.SOCK_RAW, 1)\n"
     "c.bind(('can0',))\ndata = c.recv(72)\n"),
    ("recorder.py", "import os\nfd = os.open('x', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)\n"),
    ("streamer.py", "import shutil\ndef _st_run_remove(p):\n    shutil.rmtree(p)\n"),
    ("wire.py", "def f():\n"
     "    from cryptography.hazmat.primitives.ciphers.aead import X\n    return X\n"),
    ("ros_reader.py", "READER = 'import rclpy'\n"),
]  # fmt: skip


@pytest.mark.parametrize(("name", "source"), _LAW_ALLOWED, ids=[f"a{i:02d}" for i in range(10)])
def test_what_the_table_allows_passes(name: str, source: str) -> None:
    assert _law_violations(name, source) == []
