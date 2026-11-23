"""The simulated arm's identity (SOLUSDEV-326 FU-D): one fixed plug-in device, dev-only."""

from __future__ import annotations

from typing import Any, Final

from solus_api.core.config import Settings
from solus_api.hardware.config import TRANSPORT_PREFIX, TransportKind

SIM_SERIAL: Final = "SIM-ARM-1"
SIM_DEVICE_REF: Final = f"{TRANSPORT_PREFIX[TransportKind.USB_SERIAL]}:{SIM_SERIAL}"
SIM_LABEL: Final = "Simulated arm"

_installed: Any = None


def sim_arm_wanted(settings: Settings, local: Any) -> bool:
    """Dev-only: the setting, outside production, with a local runner to put the arm in."""
    return (
        bool(settings.dev_simulated_arm) and settings.app_env != "production" and local is not None
    )


def install_sim_arm(
    settings: Settings, local: Any, registries: Any = None, *, start_thread: bool = True
) -> bool:
    """Register the simulated arm when wanted (nothing otherwise, never in production)."""
    global _installed  # noqa: PLW0603 — one arm per process
    if _installed is not None or not sim_arm_wanted(settings, local):
        return False
    from livebench.hardware.registries import default_registries
    from livebench.hardware.sim_arm import install

    _installed = install(local, registries or default_registries(), start_thread=start_thread)
    return True


def remove_sim_arm() -> None:
    global _installed  # noqa: PLW0603
    if _installed is not None:
        _installed.remove()
        _installed = None


def device_words(device_ref: str | None) -> str | None:
    """ "Simulated arm" for the registered simulator's device, else None. Only while it is
    registered: a real adapter that claims the serial is never relabelled."""
    return SIM_LABEL if _installed is not None and device_ref == SIM_DEVICE_REF else None
