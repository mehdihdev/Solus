"""Where the plan IR comes from.

Installed layout: the companion copies `solus/ops/` next to this file as `ops/` (see
`build_addon.py`), so `from .ops import ...` works with FreeCAD's standalone package loading.
Repository layout (tests, development): `ops` is a sibling of `addon/` inside the `solus` package.
Either way the add-on runs the SAME validator the fork runs; nothing is duplicated in the tree.
"""

from __future__ import annotations

try:
    from .ops import fingerprint, models, rows, validate  # type: ignore[import-not-found,unused-ignore]
except ImportError:
    from ...ops import fingerprint, models, rows, validate

__all__ = ["fingerprint", "models", "rows", "validate"]
