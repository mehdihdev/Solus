"""Install, verify and remove the Solus FreeCAD add-on (ADR-045, mcp-fork-runtime.md §13).

The add-on (`integrations/mcp/freecad/solus/addon/SolusFreeCAD/`), the plan contract
(`solus_contracts/design`, stdlib only, ADR-047.7) and `solus/ops/rpc_auth.py` are copied into
FreeCAD's user `Mod/SolusFreeCAD/`: FreeCAD's entry files (`ENTRY_FILES`) at the top, every other
file in the private package `Mod/SolusFreeCAD/solus_freecad_addon/` (ops at
`.../solus_freecad_addon/ops/`). FreeCAD puts each Mod folder on `sys.path`, so a top-level
`selectors.py` would shadow the standard library. The copy refuses symlinks, special files and path
traversal, is staged in a sibling temp directory and renamed into place, and its sha256 manifest is
recorded in `~/.solus/freecad/` (machine-private, ADR-034) so later tampering is detectable. Each
install also mints a fresh loopback-RPC token, stored 0600 in the same directory and never logged,
returned or placed in an error message."""

import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from solus_contracts import SOLUS_HOME_DIRNAME

logger = logging.getLogger("solus.companion.freecad")

ADDON_NAME = "SolusFreeCAD"
OPS_DIRNAME = "ops"
PACKAGE_DIRNAME = "solus_freecad_addon"
ENTRY_FILES = frozenset({"Init.py", "InitGui.py", "package.xml"})
STATE_DIRNAME = "freecad"
TOKEN_FILENAME = "rpc-token"  # noqa: S105 - a file name, not a secret
PORT_FILENAME = "rpc-port"
#: The workspace roots the add-on may work in (read by the add-on's `workspaces.py`).
WORKSPACES_FILENAME = "workspaces.json"
MAX_WORKSPACE_ROOTS = 32
_MAX_WORKSPACES_FILE_BYTES = 64 * 1024
RECORD_PREFIX = "addon-manifest-"
MANIFEST_FILENAME = "addon-manifest.json"
DEFAULT_RPC_PORT = 9886
RPC_PORT_RANGE = range(9886, 9896)
TOKEN_BYTES = 32
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_FILES = 500
MAX_DEPTH = 8
# The same staging rules as the fork's `build_addon.py`, so both produce one layout.
_JUNK_DIRS = frozenset({"__pycache__"})
_JUNK_SUFFIXES = frozenset({".pyc", ".pyo"})
_TEST_PREFIX = "test_"
_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{32,256}")
_PORT_RE = re.compile(r"\d{4,5}")
_MAX_STATE_FILE_BYTES = 512
_PRIVATE_DIR = 0o700
_PRIVATE_FILE = 0o600

State = str  # not_installed | installed | version_mismatch | tampered


class AddonError(Exception):
    """A refusal or failure with a stable, non-sensitive *code*."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class _UnsafeTreeError(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class AddonSource:
    addon_dir: Path
    ops_dir: Path
    #: The committed `{posix path: sha256}` of the staged tree (`build_addon.py --write-manifest`).
    manifest_path: Path
    #: The DesignPlan contract (`solus_contracts/design`, ADR-047.7), copied into the add-on's
    #: `ops/` beside the fork's own ops files. Its `__init__.py` is not copied.
    contract_dir: Path

    @classmethod
    def from_integrations_root(cls, root: Path) -> "AddonSource":
        solus = root / "freecad" / "solus"
        packaged = root / "_contracts" / "solus_contracts" / "design"
        repository = root.parents[1] / "packages" / "contracts" / "python" / "solus_contracts"
        return cls(
            addon_dir=solus / "addon" / ADDON_NAME,
            ops_dir=solus / OPS_DIRNAME,
            manifest_path=solus / "addon" / MANIFEST_FILENAME,
            contract_dir=packaged if packaged.is_dir() else repository / "design",
        )


@dataclass(frozen=True)
class AddonStatus:
    state: State
    token_present: bool
    restart_required: bool = False
    detail: str | None = None

    def to_json(self) -> dict[str, Any]:
        """Nothing here is a path or a secret."""
        return {
            "state": self.state,
            "token_present": self.token_present,
            "restart_required": self.restart_required,
            "detail": self.detail,
        }


# --- paths ---------------------------------------------------------------------------------


def state_dir(home: Path | None = None) -> Path:
    return (home or Path.home()) / SOLUS_HOME_DIRNAME / STATE_DIRNAME


def safe_relpath(rel: str) -> Path | None:
    """A plain relative path of ordinary components, or None (traversal, absolute, odd)."""
    if not rel or "\0" in rel or "\\" in rel or ":" in rel or rel.startswith("/"):
        return None
    parts = rel.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    return Path(*parts)


def _record_path(mod_dir: Path, home: Path | None) -> Path:
    digest = hashlib.sha256(str(mod_dir).encode()).hexdigest()[:16]
    return state_dir(home) / f"{RECORD_PREFIX}{digest}.json"


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    for directory in (path, path.parent):
        if directory.name in (STATE_DIRNAME, SOLUS_HOME_DIRNAME):
            with contextlib.suppress(OSError):
                os.chmod(directory, _PRIVATE_DIR)


def _write_private_file(path: Path, data: bytes) -> None:
    """Create *path* exclusively at mode 0600 (never follows a planted link)."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, _PRIVATE_FILE)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)


# --- hashing and scanning ------------------------------------------------------------------


def _read_regular(path: Path) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise _UnsafeTreeError("unreadable") from exc
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise _UnsafeTreeError("not_regular")
        data = stream.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise _UnsafeTreeError("too_large")
    return data


def _walk(root: Path, prefix: str, depth: int, out: dict[str, bytes]) -> None:
    if depth > MAX_DEPTH:
        raise _UnsafeTreeError("too_deep")
    with os.scandir(root) as entries:
        for entry in sorted(entries, key=lambda e: e.name):
            if entry.is_symlink():
                raise _UnsafeTreeError("symlink")
            rel = f"{prefix}{entry.name}"
            if safe_relpath(rel) is None:
                raise _UnsafeTreeError("bad_name")
            if entry.is_dir(follow_symlinks=False):
                if entry.name not in _JUNK_DIRS:
                    _walk(Path(entry.path), f"{rel}/", depth + 1, out)
            elif entry.is_file(follow_symlinks=False):
                if entry.name.startswith(_TEST_PREFIX) or Path(entry.name).suffix in _JUNK_SUFFIXES:
                    continue
                out[rel] = _read_regular(Path(entry.path))
            else:
                raise _UnsafeTreeError("not_regular")
            if len(out) > MAX_FILES:
                raise _UnsafeTreeError("too_many_files")


def _scan(root: Path, prefix: str = "") -> dict[str, bytes]:
    try:
        if root.is_symlink() or not root.is_dir():
            raise _UnsafeTreeError("symlink" if root.is_symlink() else "missing")
        out: dict[str, bytes] = {}
        _walk(root, prefix, 0, out)
    except OSError as exc:
        raise _UnsafeTreeError("unreadable") from exc
    return out


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _digest(files: dict[str, str]) -> str:
    return _sha(json.dumps(files, sort_keys=True).encode())


def _collect_source(source: AddonSource) -> dict[str, bytes]:
    for directory in (source.addon_dir, source.ops_dir, source.contract_dir):
        if not directory.is_symlink() and not directory.is_dir():
            raise AddonError("source_missing", "The shipped FreeCAD add-on files were not found")
    prefix = f"{PACKAGE_DIRNAME}/{OPS_DIRNAME}/"
    try:
        scanned = _scan(source.addon_dir)
        ops = _scan(source.ops_dir, prefix=prefix)
        contract = {
            rel: data
            for rel, data in _scan(source.contract_dir, prefix=prefix).items()
            if rel != f"{prefix}__init__.py" and rel.endswith((".py", ".json"))
        }
    except _UnsafeTreeError as exc:
        logger.error("refused add-on source: %s", exc.reason)
        raise AddonError("unsafe_source", f"The add-on source was refused ({exc.reason})") from exc
    if any(rel == OPS_DIRNAME or rel.startswith(f"{OPS_DIRNAME}/") for rel in scanned):
        raise AddonError("unsafe_source", "The add-on source collides with the ops folder")
    if set(ops) & set(contract):
        raise AddonError("unsafe_source", "The add-on source collides with the plan contract")
    addon = {
        rel if rel in ENTRY_FILES else f"{PACKAGE_DIRNAME}/{rel}": data
        for rel, data in scanned.items()
    }
    return {**addon, **ops, **contract}


def _committed_manifest(source: AddonSource) -> dict[str, str]:
    try:
        raw = json.loads(source.manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.error("add-on source manifest unreadable: %s", type(exc).__name__)
        raise AddonError("unsafe_source", "The add-on source manifest is missing") from exc
    if not isinstance(raw, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in raw.items()
    ):
        raise AddonError("unsafe_source", "The add-on source manifest is malformed")
    return dict(raw)


def _verified_source(source: AddonSource) -> dict[str, bytes]:
    """The shipped files, refused unless they hash exactly to the committed manifest."""
    files = _collect_source(source)
    if {rel: _sha(data) for rel, data in files.items()} != _committed_manifest(source):
        logger.error("add-on source does not match its committed manifest")
        raise AddonError("unsafe_source", "The add-on source does not match its manifest")
    return files


def build_manifest(source: AddonSource) -> dict[str, str]:
    """sha256 per shipped file, keyed by its path inside `Mod/SolusFreeCAD/`."""
    return {rel: _sha(data) for rel, data in _collect_source(source).items()}


# --- install -------------------------------------------------------------------------------


def _stage(mod_dir: Path, files: dict[str, bytes]) -> Path:
    stage = Path(tempfile.mkdtemp(dir=mod_dir, prefix=f".{ADDON_NAME}.tmp-"))
    try:
        for rel, data in files.items():
            dest = stage / safe_relpath_or_raise(rel)
            dest.parent.mkdir(parents=True, exist_ok=True)
            _write_private_file(dest, data)
            os.chmod(dest, 0o644)
        expected = {rel: _sha(data) for rel, data in files.items()}
        if {r: _sha(d) for r, d in _scan(stage).items()} != expected:
            raise AddonError("copy_verification_failed", "The copied add-on did not verify")
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    return stage


def safe_relpath_or_raise(rel: str) -> Path:
    path = safe_relpath(rel)
    if path is None:
        raise AddonError("unsafe_source", "The add-on source contains an unsafe path")
    return path


def _swap_in(stage: Path, target: Path) -> Path | None:
    """Atomically put *stage* at *target*; returns the displaced old folder, if any."""
    backup: Path | None = None
    if target.exists():
        backup = Path(tempfile.mkdtemp(dir=target.parent, prefix=f".{ADDON_NAME}.old-"))
        backup.rmdir()
        os.rename(target, backup)
    try:
        os.rename(stage, target)
    except OSError:
        if backup is not None:
            os.rename(backup, target)
        raise
    return backup


def _check_target(target: Path) -> None:
    if target.is_symlink():
        raise AddonError("unsafe_target", "The add-on folder is a symlink; refusing to touch it")


def install_addon(source: AddonSource, mod_dir: Path, *, home: Path | None = None) -> AddonStatus:
    """Copy the add-on into *mod_dir*, record its manifest and mint a new token.

    Nothing is written to the Mod folder or to ~/.solus unless the source passed every check;
    a failure keeps any previous install and token intact."""
    files = _verified_source(source)
    target = mod_dir / ADDON_NAME
    _check_target(target)
    manifest = {rel: _sha(data) for rel, data in files.items()}
    state = state_dir(home)
    record, token_file = _record_path(mod_dir, home), state / TOKEN_FILENAME
    staged_state: list[Path] = []
    stage: Path | None = None
    try:
        mod_dir.mkdir(parents=True, exist_ok=True)
        _ensure_private_dir(state)
        stage = _stage(mod_dir, files)
        for final, payload in (
            (record, json.dumps({"bundle_digest": _digest(manifest), "files": manifest})),
            (token_file, secrets.token_urlsafe(TOKEN_BYTES)),
        ):
            tmp = final.with_name(f".{final.name}.tmp-{secrets.token_hex(4)}")
            staged_state.append(tmp)
            _write_private_file(tmp, payload.encode())
        backup = _swap_in(stage, target)
        stage = None
        for tmp, final in zip(staged_state, (record, token_file), strict=True):
            os.replace(tmp, final)
        staged_state.clear()
        if backup is not None:
            shutil.rmtree(backup, ignore_errors=True)
    except AddonError:
        raise
    except OSError as exc:
        logger.error("add-on install failed: %s", type(exc).__name__)
        raise AddonError("install_failed", "The FreeCAD add-on could not be installed") from exc
    finally:
        if stage is not None:
            shutil.rmtree(stage, ignore_errors=True)
        for tmp in staged_state:
            with contextlib.suppress(OSError):
                tmp.unlink()
    logger.info("installed the FreeCAD add-on (%d files)", len(manifest))
    status = addon_status(mod_dir, home=home, source=source)
    return AddonStatus(status.state, status.token_present, True, status.detail)


# --- status --------------------------------------------------------------------------------


def _load_record(mod_dir: Path, home: Path | None) -> dict[str, str] | None:
    try:
        data = json.loads(_record_path(mod_dir, home).read_text(encoding="utf-8"))
        files = data["files"]
        if data["bundle_digest"] != _digest(files):
            return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(files, dict) or any(safe_relpath(str(rel)) is None for rel in files):
        return None
    return {str(rel): str(sha) for rel, sha in files.items()}


def _installed_matches(target: Path, recorded: dict[str, str]) -> bool:
    try:
        actual = {rel: _sha(data) for rel, data in _scan(target).items()}
    except _UnsafeTreeError:
        return False
    return actual == recorded


def addon_status(
    mod_dir: Path, *, home: Path | None = None, source: AddonSource | None = None
) -> AddonStatus:
    token_present = read_rpc_token(home) is not None
    target = mod_dir / ADDON_NAME
    if not target.exists() and not target.is_symlink():
        return AddonStatus("not_installed", token_present)
    recorded = _load_record(mod_dir, home)
    if recorded is None:
        return AddonStatus("tampered", token_present, detail="record_missing")
    if not _installed_matches(target, recorded):
        return AddonStatus("tampered", token_present, detail="files_changed")
    shipped = _shipped_manifest(source) if source is not None else None
    if shipped is not None and _digest(shipped) != _digest(recorded):
        return AddonStatus("version_mismatch", token_present, detail="update_available")
    return AddonStatus("installed", token_present)


def _shipped_manifest(source: AddonSource) -> dict[str, str] | None:
    """The shipped add-on's manifest, or None when it is missing or unsafe: a broken source is
    never offered as an update (the install itself reports why)."""
    try:
        return build_manifest(source)
    except AddonError as exc:
        logger.warning("shipped FreeCAD add-on unreadable: %s", exc.code)
        return None


def addon_status_across(
    current: Path,
    all_mod_dirs: tuple[Path, ...],
    *,
    home: Path | None = None,
    source: AddonSource | None = None,
) -> AddonStatus:
    """Status for *current*; installed only under another FreeCAD version is a mismatch."""
    here = addon_status(current, home=home, source=source)
    if here.state != "not_installed":
        return here
    for other in all_mod_dirs:
        if other != current and (other / ADDON_NAME).exists():
            return AddonStatus("version_mismatch", here.token_present, detail="other_freecad")
    return here


# --- uninstall -----------------------------------------------------------------------------


def uninstall_addon(mod_dirs: tuple[Path, ...], *, home: Path | None = None) -> bool:
    """Remove our folder from each Mod dir (and the token once none remain). True if any went."""
    for mod_dir in mod_dirs:
        _check_target(mod_dir / ADDON_NAME)
    removed = False
    try:
        for mod_dir in mod_dirs:
            target = mod_dir / ADDON_NAME
            record = _record_path(mod_dir, home)
            if target.is_dir():
                shutil.rmtree(target)
                removed = True
            if record.exists():
                record.unlink()
                removed = True
        _drop_machine_state_if_unused(home)
    except OSError as exc:
        logger.error("add-on uninstall failed: %s", type(exc).__name__)
        raise AddonError("uninstall_failed", "The FreeCAD add-on could not be removed") from exc
    if removed:
        logger.info("removed the FreeCAD add-on")
    return removed


def _drop_machine_state_if_unused(home: Path | None) -> None:
    state = state_dir(home)
    if not state.is_dir() or any(state.glob(f"{RECORD_PREFIX}*.json")):
        return
    for name in (TOKEN_FILENAME, PORT_FILENAME, WORKSPACES_FILENAME):
        with contextlib.suppress(OSError):
            (state / name).unlink()
    with contextlib.suppress(OSError):
        state.rmdir()


# --- delivery to the fork ------------------------------------------------------------------


def _read_state_file(name: str, home: Path | None, *, private: bool) -> str | None:
    path = state_dir(home) / name
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            return None
        if private and os.name != "nt" and info.st_mode & 0o077:
            logger.warning("refusing %s: readable by group or others", name)
            return None
        with path.open("rb") as stream:
            raw = stream.read(_MAX_STATE_FILE_BYTES + 1)
    except OSError:
        return None
    if len(raw) > _MAX_STATE_FILE_BYTES:
        return None
    return raw.decode("utf-8", errors="replace").strip()


def read_rpc_token(home: Path | None = None) -> str | None:
    """The per-install RPC token, or None when absent, loose-permissioned or malformed."""
    value = _read_state_file(TOKEN_FILENAME, home, private=True)
    return value if value is not None and _TOKEN_RE.fullmatch(value) else None


def read_rpc_port(home: Path | None = None) -> int:
    """The port the add-on recorded, if valid and in range; else the documented default."""
    value = _read_state_file(PORT_FILENAME, home, private=False)
    if value is not None and _PORT_RE.fullmatch(value) and int(value) in RPC_PORT_RANGE:
        return int(value)
    return DEFAULT_RPC_PORT


# --- workspace roots the add-on may use ----------------------------------------------------


def _registered_roots(state: Path) -> tuple[list[str], bool]:
    """The recorded roots and whether the file is private (0600, regular); the add-on ignores a
    file that is not, so such a file must be rewritten."""
    path = state / WORKSPACES_FILENAME
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return [], False
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        private = stat.S_ISREG(info.st_mode) and (os.name == "nt" or not info.st_mode & 0o077)
        raw = stream.read(_MAX_WORKSPACES_FILE_BYTES + 1)
    return _parse_roots(raw), private


def _parse_roots(raw: bytes) -> list[str]:
    try:
        roots = json.loads(raw)["roots"]
    except (ValueError, KeyError, TypeError):
        return []
    if not isinstance(roots, list):
        return []
    return [root for root in roots if isinstance(root, str) and os.path.isabs(root)]


def register_workspace(workspace: str, home: Path | None = None) -> None:
    """Record *workspace* (its real path) as a root the add-on may work in.

    Called when the fork is handed the token for that workspace, so the add-on never works
    anywhere the person did not link (Phase 4 security M-2). Keeps the newest
    MAX_WORKSPACE_ROOTS; a relative or missing workspace is ignored."""
    if not workspace or not os.path.isabs(workspace) or not os.path.isdir(workspace):
        logger.warning("not registering a FreeCAD workspace that is not an absolute folder")
        return
    root = os.path.realpath(workspace)
    state = state_dir(home)
    roots, private = _registered_roots(state)
    if root in roots and private:
        return
    kept = [*(r for r in roots if r != root), root][-MAX_WORKSPACE_ROOTS:]
    _ensure_private_dir(state)
    final = state / WORKSPACES_FILENAME
    tmp = final.with_name(f".{final.name}.tmp-{secrets.token_hex(4)}")
    try:
        _write_private_file(tmp, json.dumps({"roots": kept}).encode())
        os.replace(tmp, final)
    except OSError as exc:
        with contextlib.suppress(OSError):
            tmp.unlink()
        logger.error("could not register the FreeCAD workspace: %s", type(exc).__name__)
