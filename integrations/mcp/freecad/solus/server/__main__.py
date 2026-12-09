#!/usr/bin/env python3
"""Entry point `bin/launch` execs (fixed argv, no arguments).

It serves the typed Solus FreeCAD tools (docs/api/freecad-development.md section 2) over stdio.

It runs as a plain script, so it first puts the fork directory (the parent of `solus/`) on the
import path and removes its own directory, which Python adds first and which would otherwise turn
`solus/server/*.py` into top-level modules.
"""

import sys
from pathlib import Path

_FORK_DIR = Path(__file__).resolve().parents[2]
#: The plan contract (ADR-047.7): `mcp/_contracts/` in a packaged companion, else the repository's.
_CONTRACT_ROOTS = (
    _FORK_DIR.parent / "_contracts",
    _FORK_DIR.parents[2] / "packages" / "contracts" / "python",
)


def _bootstrap_sys_path() -> None:
    sys.dont_write_bytecode = True  # never write bytecode into the tree (tree hash, ADR-031)
    here = str(Path(__file__).resolve().parent)
    sys.path[:] = [entry for entry in sys.path if entry != here]
    fork = str(_FORK_DIR)
    if fork not in sys.path:
        sys.path.insert(0, fork)
    contracts = next(
        (root for root in _CONTRACT_ROOTS if (root / "solus_contracts").is_dir()), None
    )
    if contracts is not None and str(contracts) not in sys.path:
        sys.path.insert(1, str(contracts))


def main() -> int:
    _bootstrap_sys_path()
    import asyncio
    import importlib
    import logging
    import os

    logging.basicConfig(stream=sys.stderr, level=logging.INFO)  # stdout is the MCP channel
    serve = importlib.import_module("solus.server.server").serve  # fork dir is on sys.path now

    asyncio.run(serve(dict(os.environ)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
