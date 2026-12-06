"""Where the plan IR comes from.

Installed layout: the companion copies `solus/ops/` next to this file as `ops/` (see
`build_addon.py`), so `from .ops import ...` works with FreeCAD's standalone package loading.
Repository layout (tests, development): `ops` is a sibling of `addon/` inside the `solus` package.
Either way the add-on runs the SAME validator the fork runs; nothing is duplicated in the tree.
"""

from __future__ import annotations

try:
    from .ops import (  # type: ignore[import-not-found,unused-ignore]
        fingerprint,
        models,
        rows,
        rpc_auth,
        validate,
    )
except ImportError:
    from ...ops import fingerprint, models, rows, rpc_auth, validate

__all__ = ["fingerprint", "models", "rows", "rpc_auth", "validate"]
