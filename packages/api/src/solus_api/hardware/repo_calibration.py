"""SOLUSDEV-326 P7-T11 (Q19): what a repo config's calibration adds to a part's config layer.

Adding a robot from a repo config writes a calibration only when the config carries values; a part
with a mode and no values gets none (a part reads as calibrated only once a range is stored). The
repo layer never touches a calibration the person saved: that one is provenance `user`, owner
`solus`, and `_merge_confirmation` keeps every saved part as it is.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from solus_api.hardware.config import CalibrationMode


def repo_calibration(
    mode: CalibrationMode | None, values: Mapping[str, float | int] | None, source: str | None
) -> dict[str, Any]:
    """`{"calibration": {...}}` for a repo part that carries values, else `{}`."""
    if not values:
        return {}
    return {
        "calibration": {
            "mode": mode.value if mode else None,
            "values": dict(values),
            "source": source,
            "owner": "repo",
        }
    }
