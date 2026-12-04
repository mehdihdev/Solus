"""`solus-companion freecad addon install|uninstall|status` (ADR-045, fork-runtime §13).

Driven by the desktop main process, so every command prints exactly one JSON object on stdout
and exits 0 (done), 1 (refused or failed; the object carries a stable error code) or 2 (bad
usage). The object never contains the RPC token or any filesystem path.
"""

import json
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from solus_companion.config import default_integrations_root
from solus_companion.freecad_addon import (
    AddonError,
    AddonSource,
    AddonStatus,
    addon_status,
    addon_status_across,
    install_addon,
    uninstall_addon,
)
from solus_companion.freecad_discovery import (
    FreecadInstall,
    existing_mod_dirs,
    find_freecad,
    user_mod_dir,
)

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
ROOT_FLAG = "--integrations-root"
ROOT_ENV = "SOLUS_COMPANION_INTEGRATIONS_ROOT"
_ACTIONS = ("install", "uninstall", "status")


class _UsageError(Exception):
    pass


@dataclass(frozen=True)
class _Args:
    action: str
    integrations_root: Path | None


def _parse(argv: Sequence[str]) -> _Args:
    if len(argv) < 3 or argv[0] != "freecad" or argv[1] != "addon" or argv[2] not in _ACTIONS:
        raise _UsageError
    rest = list(argv[3:])
    root: Path | None = None
    if rest[:1] == [ROOT_FLAG] and len(rest) == 2:
        root = Path(rest[1])
    elif rest:
        raise _UsageError
    return _Args(action=argv[2], integrations_root=root)


def _emit(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def _fail(code: str, message: str) -> int:
    _emit({"ok": False, "error": {"code": code, "message": message}})
    return EXIT_FAILED


def _source(args: _Args) -> AddonSource:
    root = args.integrations_root
    if root is None:
        configured = os.environ.get(ROOT_ENV, "")
        root = Path(configured) if configured else default_integrations_root()
    if root is None:
        raise AddonError("source_missing", "The integrations folder could not be located")
    return AddonSource.from_integrations_root(root)


def _freecad_info(install: FreecadInstall | None) -> dict[str, Any]:
    version = None if install is None or install.version is None else str(install.version)
    return {"found": install is not None, "version": version}


def _current_mod_dir(install: FreecadInstall | None, home: Path) -> Path:
    if install is None:
        raise AddonError("freecad_not_found", "FreeCAD was not found in the standard locations")
    if install.version is None:
        raise AddonError("freecad_version_unknown", "The FreeCAD version could not be determined")
    mod = user_mod_dir(sys.platform, install.version, home)
    if mod is None:
        raise AddonError("unsupported_platform", "FreeCAD add-ons are not supported here")
    return mod


def _install(args: _Args, install: FreecadInstall | None, home: Path) -> dict[str, Any]:
    mod = _current_mod_dir(install, home)
    status = install_addon(_source(args), mod, home=home)
    return {"ok": True, "action": "install", "status": status.to_json()}


def _status(args: _Args, install: FreecadInstall | None, home: Path) -> dict[str, Any]:
    source = _optional_source(args)
    existing = existing_mod_dirs(sys.platform, home)
    status: AddonStatus
    if install is not None and install.version is not None:
        mod = _current_mod_dir(install, home)
        status = addon_status_across(mod, (*existing, mod), home=home, source=source)
    elif existing:
        status = addon_status(existing[0], home=home, source=source)
    else:
        status = AddonStatus("not_installed", token_present=False)
    return {
        "ok": True,
        "action": "status",
        "freecad": _freecad_info(install),
        "status": status.to_json(),
    }


def _optional_source(args: _Args) -> AddonSource | None:
    try:
        return _source(args)
    except AddonError:
        return None


def _uninstall(home: Path) -> dict[str, Any]:
    removed = uninstall_addon(existing_mod_dirs(sys.platform, home), home=home)
    return {"ok": True, "action": "uninstall", "removed": removed}


def main(argv: Sequence[str]) -> int:
    try:
        args = _parse(argv)
    except _UsageError:
        sys.stderr.write(
            f"usage: solus-companion freecad addon {{install|uninstall|status}} [{ROOT_FLAG} DIR]\n"
        )
        return EXIT_USAGE
    home = Path.home()
    try:
        if args.action == "uninstall":
            _emit(_uninstall(home))
        else:
            install = find_freecad(home=home)
            _emit(
                _install(args, install, home)
                if args.action == "install"
                else _status(args, install, home)
            )
    except AddonError as exc:
        return _fail(exc.code, exc.message)
    return EXIT_OK
