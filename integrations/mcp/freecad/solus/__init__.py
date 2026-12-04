"""Solus overlay for the vendored neka-nat/freecad-mcp fork (SOLUSDEV-331).

Everything Solus-authored for this fork lives here: the env declaration the launchers pin
(`env_allowlist.py`, `env.allow`), the typed MCP server (`server/`, exec'd by `bin/launch`
instead of upstream's `server.py`, which registers code execution on import), the plan IR and its
validation (`ops/`, stdlib only so the same code runs inside FreeCAD's bundled Python), and the
FreeCAD add-on (`addon/`). This package runs STANDALONE on customer machines: stdlib + the MCP SDK
from the fork lockfile only, never anything from the Solus cloud codebase.

Modules inside this package import each other RELATIVELY, so it works as `solus` at runtime and
as the test-unique alias `freecad_solus` (one sys.modules slot cannot hold two forks' `solus`).
"""
