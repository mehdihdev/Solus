"""SOLUSDEV-331 T1 - the freecad fork's paper trail (ADR-031, integrations/mcp/README.md).

`PROVENANCE.md` carries every template section, the pinned upstream SHA, a vendored-tree hash that
matches a recompute of `upstream/`, a modification row for every deviation from a verbatim import,
and BLANK (human-only) sign-offs. `SECURITY_REVIEW.md` exists as an append-only skeleton.
"""

import re

from .freecad_paths import FORK_DIR, MCP_ROOT, PROVENANCE, UPSTREAM_DIR  # isort: skip

from vendored_tree_hash import git_tree_hash  # isort: skip

PINNED_SHA = "72ec8af8c2dd44455532c2aed643e93ff9cb7512"
TEMPLATE = MCP_ROOT / "PROVENANCE.template.md"
SECURITY_REVIEW = FORK_DIR / "SECURITY_REVIEW.md"

#: Paths left out of the verbatim import. Each existed upstream at the pinned SHA, so each needs a
#: modification-log row. `.git/` is never vendored by definition.
VENDOR_EXCLUSIONS = (
    ".github",
    "Dockerfile",
    ".dockerignore",
    "AGENTS.md",
    "assets",
    "examples/adk/.env",
)


def _text() -> str:
    return PROVENANCE.read_text(encoding="utf-8")


def _section(heading: str) -> str:
    return _text().split(heading, 1)[1].split("\n## ", 1)[0]


def test_provenance_contains_every_template_section() -> None:
    headings = [
        line for line in TEMPLATE.read_text(encoding="utf-8").splitlines() if line.startswith("## ")
    ]
    assert headings, "PROVENANCE.template.md lost its section headings?"
    for heading in headings:
        assert heading in _text(), f"PROVENANCE.md is missing template section {heading!r}"


def test_provenance_pins_the_upstream_sha_repository_and_licence() -> None:
    text = _text()
    assert PINNED_SHA in text
    assert "https://github.com/neka-nat/freecad-mcp" in text
    assert "**SPDX:** `MIT`" in text
    assert (UPSTREAM_DIR / "LICENSE").is_file()
    assert "MIT License" in (UPSTREAM_DIR / "LICENSE").read_text(encoding="utf-8")


def test_provenance_names_the_server_and_its_spec() -> None:
    text = _text()
    assert "**Server name:** `freecad`" in text
    assert "mcp_servers.py::FREECAD" in text


def test_provenance_tree_hash_matches_a_recompute_of_upstream() -> None:
    match = re.search(r"Vendored tree hash:\*\*\s*`([0-9a-f]{40})`", _text())
    assert match, "PROVENANCE.md must record the vendored tree hash as a 40-hex `code` span"
    assert match.group(1) == git_tree_hash(UPSTREAM_DIR), (
        "PROVENANCE tree hash is stale: upstream/ changed without updating it "
        "(this mechanically voids the sign-offs)"
    )


def test_every_vendor_exclusion_is_absent_and_logged() -> None:
    section = _section("## Local modifications")
    for excluded in VENDOR_EXCLUSIONS:
        assert not (UPSTREAM_DIR / excluded).exists(), (
            f"excluded path upstream/{excluded} was vendored anyway"
        )
        assert f"`{excluded}" in section, f"no modification-log row for excluded {excluded}"


def test_upstream_is_never_edited_in_tree() -> None:
    """The fork layout decision: upstream/ is the verbatim import, so the log has NO row that
    claims an in-tree edit (only exclusions, which are omissions, not edits)."""
    rows = [
        line for line in _section("## Local modifications").splitlines() if line.startswith("| 20")
    ]
    assert rows, "the exclusion rows are missing"
    for row in rows:
        assert "Not vendored" in row, f"a non-exclusion row implies an upstream/ edit: {row[:80]}"


def test_upstream_is_the_pristine_tree_not_a_solus_shim() -> None:
    assert not (UPSTREAM_DIR / "solus").exists()
    assert (UPSTREAM_DIR / "src" / "freecad_mcp" / "freecad_client.py").is_file()
    assert (UPSTREAM_DIR / "addon" / "FreeCADMCP" / "InitGui.py").is_file()


def test_provenance_sign_offs_are_blank_or_pin_the_current_tree_hash() -> None:
    """Sign-offs are a human-only act: blank, or a complete signature pinning the current hash."""
    text = _text()
    upstream = re.search(r"Vendored tree hash:\*\*\s*`([0-9a-f]{40})`", text)
    assert upstream is not None
    for reviewer in ("Reviewer 1", "Reviewer 2"):
        line = next((c for c in text.splitlines() if f"**{reviewer}:**" in c), None)
        assert line is not None, f"PROVENANCE.md is missing the {reviewer} sign-off line"
        if "`<name>`" in line:
            continue  # still the blank template placeholder
        assert upstream.group(1) in line, f"{reviewer} signed against a stale hash"


def test_provenance_states_the_exposed_ratio_and_destructive_tools() -> None:
    section = _section("## Exposed tools")
    assert "build_design" in section and "save_document" in section
    for never_exposed in ("execute_code", "run_fem_analysis", "insert_part_from_library"):
        assert never_exposed in section, f"{never_exposed} must be named as not exposed"


def test_security_review_is_an_append_only_skeleton() -> None:
    assert SECURITY_REVIEW.is_file()
    text = SECURITY_REVIEW.read_text(encoding="utf-8")
    assert "append" in text.lower()
    assert PINNED_SHA in text
    assert "PENDING" in text, "an unsigned review must say it is pending"
