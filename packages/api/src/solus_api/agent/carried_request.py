"""What a short reply is carrying on with (SOLUSDEV-341).

A turn's model is chosen from how hard the person's message looks. "Continue", or the answer to
SOL's own question, looks trivial, so the second half of a board was drawn by the smallest model.
Pure text and tool names: nothing here selects a tool, a scope or a permission.
"""

from collections.abc import Mapping, Sequence

from solus_api.orchestration import estimate_complexity, gateway
from solus_api.orchestration.enums import Complexity

_DESIGN_TOOLS = "kicad."


def _is_design_call(attrs: object) -> bool:
    call = attrs.get("call") if isinstance(attrs, Mapping) else None
    return isinstance(call, Mapping) and str(call.get("tool", "")).startswith(_DESIGN_TOOLS)


def request_to_estimate(message: str, prior: Sequence[tuple[str, str, object]]) -> str:
    """The text the turn's difficulty is read from: `message`, unless it is trivial and follows
    work on a KiCad design; then the request that work began with. `prior` is oldest first."""
    config = gateway.default_orchestration_config().estimator
    if estimate_complexity(message, config=config) is not Complexity.TRIVIAL:
        return message
    designing = False
    for role, content, attrs in reversed(prior):
        if role == "tool":
            designing = designing or _is_design_call(attrs)
        elif role == "user":
            if not designing:
                return message
            if estimate_complexity(content, config=config) is not Complexity.TRIVIAL:
                return content
            designing = False
    return message
