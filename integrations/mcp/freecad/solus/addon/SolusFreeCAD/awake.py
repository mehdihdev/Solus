"""Keep a backgrounded FreeCAD responsive on macOS while the listener runs.

App Nap throttles the timers and event loop of an app that is not in front, so every call the
add-on dispatches onto FreeCAD's GUI thread waited seconds (measured live on 26.3: 1.5-4 s per
call in the background, 0 s in front) and SOL's multi-step builds timed out. Holding a
`NSProcessInfo` user-initiated activity is Apple's documented opt-out; it still lets the Mac's
idle sleep happen. Stdlib only (`ctypes`): FreeCAD's Python has no PyObjC.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import sys
from typing import Any

#: NSActivityUserInitiatedAllowingIdleSystemSleep: NSActivityUserInitiated (0x00FFFFFF) without
#: NSActivityIdleSystemSleepDisabled (1 << 20).
ACTIVITY_OPTIONS = 0x00FFFFFF & ~(1 << 20)
_REASON = b"Solus add-on: answering design requests from Solus"
_FOUNDATION = "/System/Library/Frameworks/Foundation.framework/Foundation"

_held: list[int] = []  # the activity token, kept for the process lifetime


def _begin_activity() -> int | None:
    ctypes.cdll.LoadLibrary(_FOUNDATION)
    objc: Any = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc") or "libobjc.dylib")
    objc.objc_getClass.restype = ctypes.c_void_p
    objc.objc_getClass.argtypes = [ctypes.c_char_p]
    objc.sel_registerName.restype = ctypes.c_void_p
    objc.sel_registerName.argtypes = [ctypes.c_char_p]
    send = objc.objc_msgSend
    send.restype = ctypes.c_void_p

    def call(receiver: int | None, selector: bytes, *args: Any) -> int | None:
        # arm64: objc_msgSend must be typed per call (it is not a C variadic).
        send.argtypes = [ctypes.c_void_p, ctypes.c_void_p, *(type(a) for a in args)]
        result: int | None = send(receiver, objc.sel_registerName(selector), *args)
        return result

    reason = call(
        objc.objc_getClass(b"NSString"),
        b"stringWithUTF8String:",
        ctypes.c_char_p(_REASON),
    )
    info = call(objc.objc_getClass(b"NSProcessInfo"), b"processInfo")
    activity = call(
        info,
        b"beginActivityWithOptions:reason:",
        ctypes.c_uint64(ACTIVITY_OPTIONS),
        ctypes.c_void_p(reason),
    )
    if not activity:
        return None
    call(activity, b"retain")  # the returned token is autoreleased; the activity ends with it
    return activity


def hold_activity(platform: str = sys.platform) -> int | None:
    """Begin the activity once on macOS; None elsewhere or if the runtime refuses (never fatal)."""
    if platform != "darwin":
        return None
    if _held:
        return _held[0]
    try:
        activity = _begin_activity()
    except Exception:  # noqa: BLE001 - responsiveness is a nicety; the listener works without it
        return None
    if activity:
        _held.append(activity)
    return activity
