"""SOLUSDEV-330 P8-07: the tessellation child gets a minimal environment (spec 1.12).

A STEP export comes from outside and is parsed in a child process. Before P8 the child inherited
the API's whole environment (the database URL and every key). Now it holds only `PATH`, the locale
and the import paths the parent has: no secret reaches it. Its argv, binary, limits and timeout
are unchanged. Every value set here is an obviously fake placeholder.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any, Final

import pytest
from conftest import requires_occt as _tste_occt
from solus_api.connectors import step_tessellation
from solus_api.connectors.step_parser import parse_step

#: conftest.py holds the one definition of when OCCT is missing; this only gives it its type.
_TSTE_REQUIRES_OCCT: pytest.MarkDecorator = _tste_occt
_TSTE_FIXTURE: Final = Path(__file__).parent / "fixtures" / "bracket.step"
_TSTE_SECRETS: Final = {
    "SOLUS_DATABASE_URL": "postgresql://placeholder:placeholder@nowhere.invalid/none",
    "ANTHROPIC_API_KEY": "placeholder-not-a-key",
    "SOLUS_TSTE_SENTINEL": "sentinel-value",
}
_TSTE_BASE: Final = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}


class _TsteLaunchedError(Exception):
    """Stops `tessellate_isolated` once the child's launch arguments are captured."""


def _tste_parent(monkeypatch: pytest.MonkeyPatch, **paths: str | None) -> None:
    for name, value in _TSTE_SECRETS.items():
        monkeypatch.setenv(name, value)
    for name, path in paths.items():
        if path is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, path)


async def _tste_capture(monkeypatch: pytest.MonkeyPatch) -> tuple[tuple[Any, ...], dict[str, Any]]:
    seen: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    async def launch(*args: Any, **kwargs: Any) -> None:
        seen.append((args, kwargs))
        raise _TsteLaunchedError

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    with pytest.raises(_TsteLaunchedError):
        await step_tessellation.tessellate_isolated("text", ["part"])
    assert len(seen) == 1
    return seen[0]


async def test_the_child_environment_holds_no_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    _tste_parent(
        monkeypatch,
        PYTHONPATH="/placeholder/py",
        VIRTUAL_ENV="/placeholder/venv",
        LD_LIBRARY_PATH=None,
    )

    _, kwargs = await _tste_capture(monkeypatch)

    expected = {**_TSTE_BASE, "PYTHONPATH": "/placeholder/py", "VIRTUAL_ENV": "/placeholder/venv"}
    assert kwargs["env"] == expected
    assert not set(_TSTE_SECRETS) & set(kwargs["env"])
    assert all(value not in kwargs["env"].values() for value in _TSTE_SECRETS.values())


async def test_only_the_import_paths_the_parent_has_are_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _tste_parent(monkeypatch, PYTHONPATH=None, VIRTUAL_ENV=None, LD_LIBRARY_PATH="/placeholder/lib")

    _, kwargs = await _tste_capture(monkeypatch)

    assert kwargs["env"] == {**_TSTE_BASE, "LD_LIBRARY_PATH": "/placeholder/lib"}


async def test_argv_binary_and_streams_are_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    _tste_parent(monkeypatch)

    args, kwargs = await _tste_capture(monkeypatch)

    assert args[:3] == (sys.executable, "-m", "solus_api.connectors.step_tessellation")
    assert [Path(arg).name for arg in args[3:]] == ["input.json", "output.json"]
    assert kwargs["stdout"] == kwargs["stderr"] == asyncio.subprocess.DEVNULL
    assert set(kwargs) == {"stdout", "stderr", "env"}


def test_no_other_limit_of_the_child_changed() -> None:
    assert step_tessellation.MAX_BYTES == 8 * 1024 * 1024
    assert step_tessellation.MAX_TRIANGLES == 50_000
    assert step_tessellation.MESH_BYTES == 6 * 1024 * 1024
    assert step_tessellation.TIMEOUT_SECONDS == 25


@_TSTE_REQUIRES_OCCT
async def test_the_child_still_tessellates_with_that_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _tste_parent(monkeypatch)
    content = _TSTE_FIXTURE.read_text()
    keys = sorted(node.key for node in parse_step(content).nodes if not node.is_assembly)

    mesh = await step_tessellation.tessellate_isolated(content, keys)

    assert sorted(mesh) == keys
    assert all(len(mesh[key]["vertices"]) >= 9 for key in keys)
