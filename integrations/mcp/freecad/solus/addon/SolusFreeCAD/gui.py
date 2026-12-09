"""Starting the add-on inside a running FreeCAD GUI: the loopback listener, the GUI-thread pump
(a Qt signal for an immediate wake plus a slow timer as a fallback) and a status-bar indicator.

Qt is imported lazily (`PySide`, FreeCAD's own binding), so this imports under plain Python."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any

from . import awake, fc, protocol, rpc, service, workspaces

PUMP_INTERVAL_MS = 100
_server: rpc.RpcServer | None = None


def log(message: str) -> None:
    fc.App.Console.PrintMessage(f"[Solus] {message}\n")


def warn(message: str) -> None:
    fc.App.Console.PrintWarning(f"[Solus] {message}\n")


def _version() -> str:
    parts = fc.App.Version()
    return f"{parts[0]}.{parts[1]}"


def _make_pump(qt_core: Any, dispatcher: rpc.GuiDispatcher) -> Any:
    """A QObject living on the GUI thread whose `wake` signal triggers a pump; plus a fallback
    timer. Both run `dispatcher.pump()` on the GUI thread only."""

    class Pump(qt_core.QObject):  # type: ignore[misc]
        wake = qt_core.Signal()

        def __init__(self) -> None:
            super().__init__()
            self.wake.connect(self.run)
            self.timer = qt_core.QTimer(self)
            self.timer.timeout.connect(self.run)
            self.timer.start(PUMP_INTERVAL_MS)

        @qt_core.Slot()  # type: ignore[untyped-decorator]
        def run(self) -> None:
            dispatcher.pump()

    return Pump()


def _indicator(port: int) -> None:
    gui = fc.gui()
    if gui is None:
        return
    try:
        widgets = importlib.import_module("PySide.QtWidgets")
        label = widgets.QLabel(f"Solus add-on :{port}")
        label.setToolTip("Solus FreeCAD add-on is listening on 127.0.0.1 only")
        gui.getMainWindow().statusBar().addPermanentWidget(label)
    except Exception:  # noqa: BLE001 - cosmetic only
        return


def start(state_dir: Any = rpc.STATE_DIR) -> rpc.RpcServer | None:
    """Start the listener once. Returns None (and says why in the report view) if it cannot."""
    global _server
    if _server is not None:
        return _server
    try:
        token = rpc.load_token(state_dir)
    except rpc.TokenError as error:
        warn(f"not started: {error}. Run the Solus add-on setup.")
        return None
    qt_core = importlib.import_module("PySide.QtCore")
    holder: dict[str, Any] = {}
    dispatcher = rpc.GuiDispatcher(wake=lambda: holder["pump"].wake.emit())
    holder["pump"] = _make_pump(qt_core, dispatcher)
    info = service.AddonInfo(
        freecad_version=_version(),
        gui=True,
        workspace_allowed=workspaces.RootGate(Path(state_dir)).allows,
        busy=lambda: dispatcher.busy,
    )
    server = rpc.RpcServer(
        service.build_methods(info), token, dispatcher, state_dir=state_dir, log=warn
    )
    try:
        port = server.start()
    except OSError:
        warn("not started: no free port in 9886-9895")
        return None
    _server = server
    qt_core.QCoreApplication.instance().aboutToQuit.connect(server.stop)
    _holder.append(holder)
    _indicator(port)
    if awake.hold_activity() is None and sys.platform == "darwin":
        warn("could not opt out of App Nap; answers may be slow while FreeCAD is in the background")
    log(f"add-on {protocol.ADDON_VERSION} listening on 127.0.0.1:{port}")
    return server


_holder: list[dict[str, Any]] = []  # keeps the Qt pump object alive for the process lifetime
