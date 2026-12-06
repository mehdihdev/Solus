"""Where the plan IR comes from.

Installed layout: the companion copies the `solus_contracts.design` contract and the fork's
`solus/ops/rpc_auth.py` next to this file as `ops/` (see `build_addon.py`), so
`from .ops import ...` works with FreeCAD's standalone package loading. Repository layout
(tests, development): the contract is importable as `solus_contracts.design` and `rpc_auth` sits
in the fork's `solus/ops/`.
Either way the add-on runs the SAME validator the fork runs; nothing is duplicated in the tree.
"""

from __future__ import annotations

try:
    from .ops import (  # type: ignore[import-not-found,unused-ignore]
        capabilities,
        fingerprint,
        models,
        rows,
        rpc_auth,
        validate,
    )
except ImportError:
    from solus_contracts.design import capabilities, fingerprint, models, rows, validate

    from ...ops import rpc_auth

__all__ = ["capabilities", "fingerprint", "models", "rows", "rpc_auth", "validate"]
