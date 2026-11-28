"""Ratchet (SOLUSDEV-330 P6-19): ROS message knowledge lives in one adapter module, not in graph/
or livebench/telemetry/.

The rule, in plain words: the words that name a ROS bag's container and message encoding
(`rosbag2`, `ros2msg`, `message_definitions`, `cdr`) appear nowhere under `packages/api/src`
outside the one adapter package `livebench/recordings/ros2/`, in code or in a comment. And only
that package and the converter child import the adapter: no other module of `packages/api/src` or
of `livebench/src` does. The wider ROS type names (`sensor_msgs`, `LaserScan`, ...) are not swept
(onboarding and sim code name them); `livebench/src` is not swept for words.

No exception list: a hit is a hit.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Final

SRC_ROOT: Final = Path(__file__).resolve().parents[1] / "src" / "solus_api"
LIVEBENCH_SRC: Final = Path(__file__).resolve().parents[3] / "livebench" / "src" / "livebench"
ADAPTER_DIR: Final = "livebench/recordings/ros2/"
ADAPTER_MODULE: Final = "solus_api.livebench.recordings.ros2"
ADAPTER_USERS: Final = (
    "livebench/recordings/convert_child.py",
    "livebench/robot_link/link_decode_child.py",  # SOLUSDEV-330 P10: the live decoder child
)
ROS_WORDS: Final = re.compile(r"rosbag2|ros2msg|message_definitions|\bcdr\b", re.IGNORECASE)


def ros_word_offenders(root: Path) -> list[str]:
    """`path:line:word` for each hit of the four words in a `.py` under `root`, but the adapter."""
    return [
        f"{relative}:{number}:{match.group(0)}"
        for path in sorted(root.rglob("*.py"))
        if not (relative := path.relative_to(root).as_posix()).startswith(ADAPTER_DIR)
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
        if (match := ROS_WORDS.search(line))
    ]


def _names_adapter(name: str) -> bool:
    return name == ADAPTER_MODULE or name.startswith(ADAPTER_MODULE + ".")


def _import_hits(tree: ast.AST) -> list[int]:
    """The line of every import (function-level included) or dotted string of the adapter."""
    hits: list[int] = []
    parent, _, leaf = ADAPTER_MODULE.rpartition(".")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(_names_adapter(a.name) for a in node.names):
            hits.append(node.lineno)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            hit = _names_adapter(node.module) or (
                node.module == parent and any(a.name == leaf for a in node.names)
            )
            if hit:
                hits.append(node.lineno)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if _names_adapter(node.value):  # an import by string (`importlib`) is an import too
                hits.append(node.lineno)
    return sorted(hits)


def adapter_import_offenders(root: Path, *, allowed: tuple[str, ...] = ()) -> list[str]:
    """`path:line` for every module under `root` that imports the adapter and is not named in
    `allowed` (the adapter's own files are never offenders)."""
    return [
        f"{relative}:{line}"
        for path in sorted(root.rglob("*.py"))
        if not (relative := path.relative_to(root).as_posix()).startswith(ADAPTER_DIR)
        and relative not in allowed
        for line in _import_hits(ast.parse(path.read_text(encoding="utf-8")))
    ]


def test_no_ros_word_outside_the_adapter_package() -> None:
    assert (SRC_ROOT / ADAPTER_DIR / "ros2_bag.py").is_file()
    assert ros_word_offenders(SRC_ROOT) == []


def test_only_the_adapter_and_the_converter_child_import_the_adapter() -> None:
    assert all((SRC_ROOT / user).is_file() for user in ADAPTER_USERS)
    assert LIVEBENCH_SRC.is_dir()
    assert adapter_import_offenders(SRC_ROOT, allowed=ADAPTER_USERS) == []
    assert adapter_import_offenders(LIVEBENCH_SRC) == []


def test_the_converter_child_does_import_the_adapter() -> None:
    """The allowance is not a dead letter: if the child stops importing it, drop the allowance."""
    assert adapter_import_offenders(SRC_ROOT) == [
        f"{user}:{line}"
        for user in ADAPTER_USERS
        for line in _import_hits(ast.parse((SRC_ROOT / user).read_text(encoding="utf-8")))
    ]
    assert adapter_import_offenders(SRC_ROOT)


def test_word_ratchet_catches_each_planted_word_and_only_outside_the_adapter(
    tmp_path: Path,
) -> None:
    (tmp_path / "graph").mkdir()
    (tmp_path / "graph" / "a.py").write_text("x = 1\n# reads a Rosbag2 file\n")
    (tmp_path / "graph" / "b.py").write_text("ok = 1\nschema = 'ros2msg'\n")
    (tmp_path / "graph" / "c.py").write_text('"""the message_definitions table"""\n')
    (tmp_path / "graph" / "d.py").write_text("enc = 'CDR'\nother = 2\n")
    adapter = tmp_path / "livebench" / "recordings" / "ros2"
    adapter.mkdir(parents=True)
    (adapter / "ros2_bag.py").write_text("enc = 'cdr'\nschema = 'ros2msg'\n")
    assert ros_word_offenders(tmp_path) == [
        "graph/a.py:2:Rosbag2",
        "graph/b.py:2:ros2msg",
        "graph/c.py:1:message_definitions",
        "graph/d.py:1:CDR",
    ]


def test_word_ratchet_matches_whole_words_only(tmp_path: Path) -> None:
    (tmp_path / "clean.py").write_text(
        "a = 'XCDR2'\nb = 'cdrom'\nc = 'recorder'\nd = 'message_definition'\ne = 'ros2'\n"
    )
    assert ros_word_offenders(tmp_path) == []


def test_import_ratchet_catches_each_planted_form_of_import(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("from solus_api.livebench.recordings.ros2 import open_bag\n")
    (tmp_path / "b.py").write_text("import solus_api.livebench.recordings.ros2.ros2_bag as bag\n")
    (tmp_path / "c.py").write_text("from solus_api.livebench.recordings import ros2\n")
    (tmp_path / "d.py").write_text(
        "def late() -> None:\n    from solus_api.livebench.recordings.ros2 import ros2_decode\n"
    )
    (tmp_path / "e.py").write_text(
        "m = importlib.import_module('solus_api.livebench.recordings.ros2')\n"
    )
    (tmp_path / "child.py").write_text("from solus_api.livebench.recordings.ros2 import open_bag\n")
    assert adapter_import_offenders(tmp_path, allowed=("child.py",)) == [
        "a.py:1",
        "b.py:1",
        "c.py:1",
        "d.py:2",
        "e.py:1",
    ]


def test_import_ratchet_ignores_other_recordings_modules_and_the_adapter_itself(
    tmp_path: Path,
) -> None:
    (tmp_path / "fine.py").write_text(
        "from solus_api.livebench.recordings import import_types\n"
        "from solus_api.livebench.recordings.ros2_other import x\n"
        "import solus_api.livebench.recordings\n"
    )
    adapter = tmp_path / "livebench" / "recordings" / "ros2"
    adapter.mkdir(parents=True)
    (adapter / "__init__.py").write_text(
        "from solus_api.livebench.recordings.ros2.ros2_bag import X\n"
    )
    assert adapter_import_offenders(tmp_path) == []
