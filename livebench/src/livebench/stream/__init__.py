"""Live Bench streaming from a robot computer (SOLUSDEV-330 P10).

`livebench.stream.robot` is the streamer's own source: standard-library Python 3.8 that runs on
the robot computer, packed into `~/.solus/stream/<sha256>.pyz`. This package is the laptop's
facade, reached as `local.robot_streams()`: the build (`build`), the launch, install and probe
over onboarding's SSH runner (`spawn`), and the buses behind a robot computer (`remote_bus`).
Each name below is imported from its module only when it is first used, so importing this
package imports nothing else. Every function blocks: the API calls them through
`asyncio.to_thread`.
"""

from __future__ import annotations

import importlib
from typing import Any

_FACADE = {
    "build_streamer": "build",
    "install_streamer": "spawn",
    "probe_streamer": "spawn",
    "spawn_streamer": "spawn",
    "StreamerStartError": "spawn",
    "open_relayed": "remote_bus",
    "open_link_can": "remote_bus",
    "listen_restarts_remote": "remote_bus",
    "FrameFeed": "remote_bus",
    "RemoteBusRefusedError": "remote_bus",
    "SERVO_BUS_REFUSAL": "remote_bus",
    "gated": "remote_bus_gate",  # a servo bus's gate: why it ended the device (P12-15)
}
__all__ = sorted(_FACADE)


def __getattr__(name: str) -> Any:
    module = _FACADE.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(importlib.import_module(f"{__name__}.{module}"), name)
