"""Deterministic sandbox probe for the `code` server's unit tests (SOLUSDEV-317).

Not a conftest.py: a second top-level `conftest` module would shadow
packages/api/tests/conftest.py for mypy. Each test module that plans or executes
imports the two autouse fixtures below (`from sandbox_fixture import *`-style,
by name), which makes them apply to every test in that module.

Planning refuses everything when no OS sandbox is available, so unit tests pin
the probe to this platform's kind. Tests that really execute through the sandbox
are marked `real_sandbox`: they see the real probe and skip when it fails, or fail
when SOLUS_REQUIRE_SANDBOX=1 (set by the local stop gate on Linux when a session changed the code
fork: user decision D3 2026-11-20, moved out of CI 2026-11-21).
"""

import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import NoReturn

import pytest

from code_paths import overlay_module  # isort: skip

sandbox = overlay_module("sandbox")
command_plan = overlay_module("command_plan")
confine = overlay_module("confine")
#: The real §10.1 judge of "the user's own program" (SOLUSDEV-326 T22), for tests of it.
REAL_USER_CONTROLLED = command_plan.user_controlled
FAKE_KIND = "sandbox-exec" if sys.platform == "darwin" else "landlock-abi3"
#: D3 (user, 2026-11-20): a machine that must prove the sandbox fails these tests instead.
REQUIRE_SANDBOX = os.environ.get("SOLUS_REQUIRE_SANDBOX") == "1"


def skip_or_fail(reason: str) -> NoReturn:
    """A real-sandbox test this machine cannot run: skipped, or failed where required."""
    if REQUIRE_SANDBOX:
        pytest.fail(reason, pytrace=False)
    pytest.skip(reason)


def real_sandbox_kind() -> str | None:
    return sandbox.probe()[0]  # type: ignore[no-any-return]


@pytest.fixture(autouse=True)
def pinned_sandbox_probe(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    sandbox.available.cache_clear()
    if request.node.get_closest_marker("own_sandbox_probe") is not None:
        pass
    elif request.node.get_closest_marker("real_sandbox") is not None:
        if real_sandbox_kind() is None:
            skip_or_fail("no OS sandbox on this machine")
    else:
        monkeypatch.setattr(sandbox, "available", lambda: (FAKE_KIND, "available"))
        # §3.1: planning never runs bubblewrap's smoke probe in a unit test either.
        monkeypatch.setattr(confine, "unavailable", lambda: None)
    yield


@pytest.fixture(autouse=True)
def test_writable_roots(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """Fixtures live under the system temp dir, which the §9.5 program check treats as
    writable. Unless a test opts in to the real roots, the check sees the HOME caches
    plus a dedicated scratch dir instead (the sandbox itself is unchanged).

    The fixture programs are also this user's own files, which §10.1 never calls "system"
    (SOLUSDEV-326 T22): every test sees a judge that calls none of them user-controlled,
    and a test of the judge itself puts `REAL_USER_CONTROLLED` back."""
    monkeypatch.setattr(command_plan, "user_controlled", lambda _program: False)
    if request.node.get_closest_marker("real_writable_roots") is not None:
        return
    scratch = str(tmp_path_factory.mktemp("sandbox-writable").resolve())

    def roots(home: Path | None = None, tmpdir: Path | None = None) -> list[str]:
        base = home if home is not None else sandbox.default_home()
        return [scratch, *(os.path.realpath(base / cache) for cache in sandbox.HOME_CACHES)]

    monkeypatch.setattr(sandbox, "writable_roots", roots)
