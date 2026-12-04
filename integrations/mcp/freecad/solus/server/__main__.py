#!/usr/bin/env python3
"""Entry point `bin/launch` execs (fixed argv, no arguments).

T1 stub: the typed server lands in SOLUSDEV-331 T4. Until then this exits with EX_SOFTWARE rather
than pretending to serve, so a launched-but-unimplemented fork is visibly not ready.

It runs as a plain script, so it first puts the fork directory (the parent of `solus/`) on the
import path and removes its own directory, which Python adds first and which would otherwise turn
`solus/server/*.py` into top-level modules.
"""

import sys
from pathlib import Path

_FORK_DIR = Path(__file__).resolve().parents[2]


def _bootstrap_sys_path() -> None:
    sys.dont_write_bytecode = True  # never write bytecode into the tree (tree hash, ADR-031)
    here = str(Path(__file__).resolve().parent)
    sys.path[:] = [entry for entry in sys.path if entry != here]
    fork = str(_FORK_DIR)
    if fork not in sys.path:
        sys.path.insert(0, fork)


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
