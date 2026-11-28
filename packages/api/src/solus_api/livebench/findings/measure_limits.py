"""SOLUSDEV-330 P5-07 — the stream measures a camera (or a lidar) sends from its part's device key,
and the limit keys a person sets on that part (decision 25), as the envelope builder and the
rules read them (docs/schemas/hardware-config.md).

A measure is an ordinary channel: its name is the part's declared channel for the quantity (the
text after its last dot equals the quantity), else the bare quantity. `MEASURES` have limit keys
and so envelopes; `SIGNATURE` (a 29-bit digest of the picture) has none and is judged only for
not changing. None of them is one of `envelopes.QUANTITIES` (SOL's context and `get_envelope`
read those six, ruling 8). Pure: imports nothing from `envelopes` or `rules`, which import it.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final

#: The measures with limit keys, in the order the rules judge them and a hit speaks for them.
MEASURES: Final = ("frame_rate", "brightness", "closest_range")
#: The picture's digest: no limit, judged only for staying the same (`sensor_frozen`).
SIGNATURE: Final = "frame_signature"
#: Every measure a stream sends, as the app computes them (spec 1.8's table).
STREAM_MEASURES: Final = (
    "frame_rate",
    "brightness",
    "scene_change",
    "frame_signature",
    "closest_range",
)
#: limit key -> (quantity, slot, side, the unit the key states), as `envelopes._KEYS` holds them.
MEASURE_KEYS: Final[dict[str, tuple[str, str, str, str]]] = {
    "frame_rate_min_hz": ("frame_rate", "limit", "lo", "Hz"),
    "brightness_min_pct": ("brightness", "limit", "lo", "%"),
    "brightness_max_pct": ("brightness", "limit", "hi", "%"),
    "closest_range_min_m": ("closest_range", "limit", "lo", "m"),
}
_ML_WHERE: Final = "in the part's config, from its window on the bench"
#: Where a person states each measure's limit, in words (`rule_base.fact_need`).
MEASURE_SET_IN: Final[dict[str, str]] = {
    "frame_rate": f"the part's limits (`frame_rate_min_hz`) {_ML_WHERE}",
    "brightness": f"the part's limits (`brightness_min_pct`, `brightness_max_pct`) {_ML_WHERE}",
    "closest_range": f"the part's limits (`closest_range_min_m`) {_ML_WHERE}",
}


def measure_quantities(channel_names: Iterable[str]) -> tuple[str, ...]:
    """The `MEASURES`, in order, that some channel name is named for (the text after its last
    dot): the measures a part's envelopes are built for."""
    named = {name.rsplit(".", 1)[-1] for name in channel_names}
    return tuple(quantity for quantity in MEASURES if quantity in named)
