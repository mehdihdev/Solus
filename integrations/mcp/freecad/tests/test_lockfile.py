"""SOLUSDEV-331 T1 - `requirements.lock.txt` is fully hash-pinned (ADR-031 install rule:
`pip install --require-hashes --only-binary=:all:`). Whether each pin has a wheel is the shared
`integrations/mcp/tests/test_lock_wheels.py` (network)."""

import re

from .freecad_paths import LOCKFILE  # isort: skip

_REQUIREMENT = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]*==[^\s;\\]+"
    r"(?:\s*;[^-][^\\]*?)?"
    r"(?:\s+--hash=sha256:[0-9a-f]{64})+$"
)


def _logical_lines() -> list[str]:
    joined: list[str] = []
    pending = ""
    for raw in LOCKFILE.read_text(encoding="utf-8").splitlines():
        line = pending + raw.strip()
        if line.endswith("\\"):
            pending = line[:-1] + " "
            continue
        pending = ""
        if line:
            joined.append(line)
    return [line for line in joined if not line.startswith("#")]


def _names() -> set[str]:
    return {line.split("==", 1)[0].lower().replace("_", "-") for line in _logical_lines()}


def test_lockfile_exists_and_every_requirement_is_hash_pinned() -> None:
    assert LOCKFILE.is_file(), "requirements.lock.txt is missing"
    lines = _logical_lines()
    assert lines, "requirements.lock.txt has no requirement lines"
    for line in lines:
        assert not line.startswith("-"), f"option/editable line in lockfile: {line!r}"
        assert _REQUIREMENT.match(line), f"not fully hash-pinned: {line!r}"


def test_lockfile_pins_mcp_and_its_runtime_dependencies() -> None:
    for dependency in ("mcp", "pydantic", "anyio", "httpx", "starlette"):
        assert dependency in _names(), f"lockfile is missing {dependency!r}"


def test_lockfile_pins_mcp_to_the_version_upstream_tested() -> None:
    pins = {line.split("==", 1)[0].lower(): line for line in _logical_lines()}
    assert pins["mcp"].startswith("mcp==1.30.0 ")


def test_lockfile_carries_nothing_the_server_does_not_need() -> None:
    """The Solus server uses the MCP SDK only. These ride in upstream's own lock because of the
    code it ships (the JWT HTTP transport, the CLI), none of which the fork runs."""
    for unneeded in ("typer", "rich", "validators", "markdown-it-py"):
        assert unneeded not in _names(), f"{unneeded} is not needed by solus/server"


def test_lockfile_header_records_how_it_was_generated() -> None:
    header = LOCKFILE.read_text(encoding="utf-8").split("\n\n", 1)[0]
    assert "generate-hashes" in header
    assert "re-review" in header
