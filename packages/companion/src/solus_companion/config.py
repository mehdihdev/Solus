"""Companion configuration and vendored-server discovery (ADR-031).

An integrations root holds one directory per vendored MCP server:
`<root>/<name>/allowlist.yaml` + `<root>/<name>/bin/launch`. Discovery is
deliberately paranoid — the launch command must resolve INSIDE the root
(no `..`/symlink escapes), exist, and be executable, or the server is
skipped with a hard log line. The companion never trusts the tree.

`SOLUS_COMPANION_WORKSPACE` (optional): the project working directory this
companion serves. When set, `CompanionConfig.workspace` carries it and
callers pass it to `discover_servers(root, workspace=config.workspace)` so
every vendored server's declared env carries `SOLUS_MCP_WORKSPACE` — the
knob a fork's own confinement trusts (e.g. the kicad fork's
`solus/workspace.py::workspace_root()`, H3). When unset, no server receives
that variable, and a fork built to fail closed on an absent workspace
refuses its confined operations rather than falling back to an arbitrary
cwd — this is deliberate, not a gap: a companion instance with no configured
workspace should not silently let a fork guess one.
"""

import asyncio
import functools
import ipaddress
import json
import logging
import os
import re
import sys
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

from solus_contracts import SOLUS_HOME_DIRNAME

from solus_companion import __version__
from solus_companion.credentials import CredentialRelay
from solus_companion.freecad_addon import read_rpc_port, read_rpc_token, register_workspace
from solus_companion.kicad_discovery import KICAD_CLI_ENV, find_kicad_cli
from solus_companion.platforms import unavailable_reason
from solus_companion.runtime.forks import LOCK_NAME, fork_lock
from solus_companion.runtime.ownership import owner_only_for
from solus_companion.runtime.roots import ENVS_ROOT_ENV
from solus_companion.runtime.roots import envs_root as runtime_envs_root
from solus_companion.runtime.trust import evaluate_trust

logger = logging.getLogger("solus.companion.config")

# MCP-05 pre-parse guard: no stdin control line is ever parsed past this bound
# (tokens and credential frames are all far smaller — Addendum C caps control
# frames at 16 KiB; the slack covers JSON envelope overhead).
_MAX_STDIN_LINE_BYTES = 32 * 1024

SERVER_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
# ponytail: minimal `server:` field extraction — the only YAML field discovery
# needs. Swap for a real YAML parser if allowlists grow structure we consume.
_SERVER_LINE_RE = re.compile(r"^server:\s*[\"']?([A-Za-z0-9_-]+)[\"']?\s*$")

DEFAULT_INSTANCE_FILE = "~/.solus/companion_id"

#: The variable a fork's `bin/launch` reads to find its interpreter — the one in
#: its trusted app-data env (SOLUSDEV-329, mcp-fork-runtime.md §5; never an
#: in-tree `.venv`, never at launch, and `bin/launch` does no network I/O). It is an
#: ABSOLUTE path because the README forbids PATH resolution, and because a
#: PyInstaller-frozen companion's `sys.executable` is the companion itself — so
#: a launcher that re-execs `sys.executable` would re-exec the companion.
INTERPRETER_ENV = "SOLUS_MCP_PYTHON"

#: One variable NAME per line; `#` comments and blanks ignored. Solus-authored,
#: reviewed with the fork — this is the "env allowlist declared in solus/" the
#: MCP-03 launcher contract promises, made mechanical.
ENV_ALLOW_FILE = Path("solus") / "env.allow"

#: A POSIX environment variable name. Anything else in env.allow is a defect in
#: OUR file, so it is dropped loudly rather than passed through.
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

#: Where a packaged build puts the vendored tree, relative to the binary.
_PACKAGED_TREE = "mcp"

#: `url: <...>` in an allowlist — a VENDOR-RUN server on this machine (CAD-02:
#: Autodesk's Fusion MCP at 127.0.0.1:27182). Read with the same line-regex as
#: `server:` so the companion keeps its no-YAML-dependency posture.
_URL_LINE_RE = re.compile(r"^url:\s*[\"\']?(\S+?)[\"\']?\s*$")

#: `launched_by:` in an allowlist — who starts the server. Anything other than
#: `companion` is not ours to launch: `cloud` is a fork the API spawns (the brave
#: fork needs Node, which we do not ship) and `builtin` is a server this process
#: implements natively, so neither has a `bin/launch` to find. Absent = companion.
_LAUNCHED_BY_RE = re.compile(r"^launched_by:\s*[\"\']?([a-z]+)[\"\']?\s*$")

#: Hostnames that mean "this machine". Compared exactly — a name that merely
#: STARTS with one (`127.0.0.1.evil.com`) is a different host.
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})
# SEC-M2: the bearer token only ever rides to an allowlisted host. Packaged
# builds bake the real backend origin at build time (SOLUSDEV-148/149);
# setting SOLUS_COMPANION_ALLOWED_HOSTS is the explicit user/app consent.
DEFAULT_ALLOWED_HOSTS = ("localhost", "127.0.0.1")
#: SOLUSDEV-320: the fixed developer tools `machine.tool_versions` asks `--version` of.
#: Resolved with `shutil.which` at call time; an absent one is omitted, never invented.
#: SOLUSDEV-322 adds the simulator binaries (mirrored by the API's TOOL_VERSION_BINARIES).
DEFAULT_VERSION_BINARIES: tuple[str, ...] = (
    "python3",
    "node",
    "git",
    "kicad-cli",
    "arduino-cli",
    "ros2",
    "docker",
    "uv",
    "pip",
    "conda",
    "gz",
    "ign",
    "gazebo",
    "gzserver",
    "ngspice",
    "nvidia-smi",
)
#: SOLUSDEV-322: argv variants (after the executable) tried in order per binary; the first
#: non-empty line wins. Binaries not listed here get `("--version",)` only. `gz`/`ign` print
#: the installed simulator's version only through their `sim`/`gazebo` subcommand; only `gz`
#: falls back to `--version` (classic Gazebo 11 ships a `gz` whose `--version` names the
#: simulator) — `ign --version` is the ign-tools version, so a plugin-less `ign` is omitted.
VERSION_ARGV: Mapping[str, tuple[tuple[str, ...], ...]] = {
    "gz": (("sim", "--versions"), ("--version",)),
    "ign": (("gazebo", "--versions"),),
}
_LOCAL_HOSTS = frozenset(DEFAULT_ALLOWED_HOSTS)

# The bridge WS path (bridge-protocol.md §8); the artifact upload origin and
# project id are derived from it so the HTTPS API host is always the SAME
# allowlisted host the socket dials (SEC-M2 — one consent covers both).
_BRIDGE_PATH_RE = re.compile(r"^/api/v1/projects/([^/]+)/bridge/?$")


@dataclass(frozen=True)
class ServerLaunch:
    """One vendored MCP server: how to launch it and its declared child env."""

    name: str
    #: stdio: the vendored fork's launcher. None for a vendor-run URL server.
    command: Path | None = None
    #: streamable-http: a VENDOR-RUN server on this machine (CAD-02). Mutually
    #: exclusive with `command`; always loopback.
    url: str | None = None
    args: tuple[str, ...] = ()
    #: Values Solus SETS for the child (the private interpreter, and — once the
    #: bridge carries them — delivered license credentials). These win over the
    #: ambient environment: a hostile value must not be able to redirect a fork.
    env: Mapping[str, str] = field(default_factory=dict)
    #: Variable NAMES the fork declared it may inherit from the host. Values are
    #: read at spawn time, so a license variable set after install still works.
    env_passthrough: tuple[str, ...] = ()
    #: The fork runs in its own directory. Without this it inherits the
    #: companion's, which the launch contract forbids.
    cwd: Path | None = None
    unavailable_reason: str | None = None
    #: Values re-read from machine state at EVERY spawn (layered over `env`). The freecad add-on's
    #: token is rotated by `freecad addon install`, which runs out of process, so it cannot be
    #: frozen at discovery; the supervisor also respawns the fork when this changes.
    env_provider: Callable[[], Mapping[str, str]] | None = None


class DriveReplySink(Protocol):
    """Takes `{"type":"drive_reply",…}` lines (drive.helper.DriveRelay)."""

    def deliver(self, message: Mapping[str, Any], *, size: int) -> None: ...


#: Slice 3b (XPC): a drive reply carries a capture (≤ 24 MiB as JSON) and is the
#: ONE line allowed past the control bound — recognised by its leading
#: `{"type":"drive_reply",` before parsing, and re-checked after (a duplicate
#: "type" key cannot pass). The desktop must serialise `type` first.
_DRIVE_REPLY_PREFIX = re.compile(rb'\{\s*"type"\s*:\s*"drive_reply"\s*,')
MAX_DRIVE_REPLY_LINE_BYTES = 25 * 1024 * 1024


class TokenBox:
    """Mutable access-token holder (BRG-04 stdin relay). Callable, so it slots
    straight into `CompanionConfig.token_source`; the channel awaits
    `available` instead of dialing while the box is empty."""

    def __init__(self, token: str | None = None) -> None:
        self._token = token
        self.available = asyncio.Event()
        # MCP-05: the credential relay rides the same stdin control channel as
        # tokens. Attached by the channel once the discovered-server set is
        # known; None until then (credential lines are dropped with a log).
        self.credentials: CredentialRelay | None = None
        # Slice 3b (sol-drive.md §3): replies to relayed drive calls ride here too.
        self.drive_relay: DriveReplySink | None = None
        if token:
            self.available.set()

    def get(self) -> str:
        return self._token or ""

    def __call__(self) -> str:
        return self.get()

    def set(self, token: str) -> None:
        self._token = token
        self.available.set()

    def clear(self) -> None:
        self._token = None
        self.available.clear()


def apply_token_line(box: TokenBox, line: str | bytes) -> None:
    """One stdin line from the desktop app: `{"type":"token","access_token":..}`
    updates the box, `{"type":"signout"}` clears it, `{"type":"credential",..}`
    routes to the attached MCP-05 credential relay, `{"type":"drive_reply",..}`
    to the drive relay, garbage is logged and ignored. Never raises; never logs
    token or credential material (§7 — only key NAMES may appear in logs)."""
    raw = line.encode() if isinstance(line, str) else line
    message = _control_message(raw)
    if message is None:
        return
    kind = message.get("type")
    if kind == "token":
        token = message.get("access_token")
        if isinstance(token, str) and token:
            box.set(token)
            logger.info("access token updated via stdin")
        else:
            logger.warning("ignored token line without a usable access_token")
    elif kind == "signout":
        box.clear()
        logger.info("signed out via stdin; channel idles until a new token arrives")
    elif kind == "credential":
        if box.credentials is None:
            logger.warning("ignored credential line: no relay attached yet")
        else:
            box.credentials.offer(message)  # validates, queues, never raises
    elif kind == "drive_reply":
        if box.drive_relay is None:
            logger.warning("ignored drive_reply line: drive is not attached")
        else:
            box.drive_relay.deliver(message, size=len(raw))  # validates, never raises
    else:
        logger.warning("ignored unknown stdin line type %.32r", kind)


def _control_message(raw: bytes) -> dict[str, Any] | None:
    """The parsed line, or None (logged). Oversize is refused BEFORE parsing —
    nothing but a drive reply is legitimately this large (Addendum C 16 KiB
    control cap) — and an oversize line must still turn out to BE a drive reply."""
    oversize = len(raw) > _MAX_STDIN_LINE_BYTES
    if oversize and (
        _DRIVE_REPLY_PREFIX.match(raw, 0, 64) is None or len(raw) > MAX_DRIVE_REPLY_LINE_BYTES
    ):
        logger.warning("ignored oversize stdin line (%d bytes)", len(raw))
        return None
    try:
        message = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        logger.warning("ignored malformed stdin line (not JSON)")
        return None
    if not isinstance(message, dict):
        logger.warning("ignored malformed stdin line (not an object)")
        return None
    if oversize and message.get("type") != "drive_reply":
        logger.warning("ignored oversize stdin line (%d bytes)", len(raw))
        return None
    return message


@dataclass(frozen=True)
class CompanionConfig:
    url: str
    token_source: Callable[[], str]
    integrations_root: Path
    instance_id: str
    servers: tuple[ServerLaunch, ...] = ()
    ping_interval: float = 20.0
    companion_version: str = __version__
    # SEC-M2: the one allowlist gating every host the bearer token rides to —
    # the WS dial (checked at config time) AND artifact uploads (artifacts.py).
    allowed_hosts: frozenset[str] = frozenset(DEFAULT_ALLOWED_HOSTS)
    # H3 (companion half): the project working directory this companion
    # serves, from `SOLUS_COMPANION_WORKSPACE` — optional. When set, callers
    # pass it to `discover_servers(..., workspace=config.workspace)` so every
    # vendored server's declared env carries `SOLUS_MCP_WORKSPACE`; when
    # unset, no server gets that variable and each fork's own
    # `workspace_root()` fails closed rather than confining to an arbitrary
    # cwd (docs/architecture — kicad fork `solus/workspace.py`).
    workspace: str | None = None
    # SOLUSDEV-320: what `machine.tool_versions` may ask `--version` of (argv only).
    version_binaries: tuple[str, ...] = DEFAULT_VERSION_BINARIES


@dataclass(frozen=True)
class ApiEndpoint:
    """The HTTPS API origin + project id derived from the bridge WS URL."""

    origin: str
    project_id: str


def api_endpoint_from_ws_url(url: str) -> ApiEndpoint | None:
    """`wss://host/api/v1/projects/{id}/bridge` → (`https://host`, id).
    `ws://` maps to `http://` (localhost dev only, mirroring the URL guard).
    Any other shape → None: artifact uploads stay disabled."""
    parsed = urlparse(url)
    match = _BRIDGE_PATH_RE.match(parsed.path)
    if match is None or parsed.scheme not in ("ws", "wss"):
        return None
    scheme = "https" if parsed.scheme == "wss" else "http"
    return ApiEndpoint(origin=f"{scheme}://{parsed.netloc}", project_id=match.group(1))


def _read_server_name(allowlist: Path) -> str | None:
    try:
        text = allowlist.read_text(encoding="utf-8")
    except OSError:
        return None
    for line in text.splitlines():
        match = _SERVER_LINE_RE.match(line)
        if match is not None:
            return match.group(1)
    return None


_WINDOWS_LAUNCHER_NAME = "launch.cmd"
_WINDOWS_EXECUTABLE_SUFFIXES = frozenset({".bat", ".cmd", ".com", ".exe"})


def _is_windows() -> bool:
    """Read at call time so tests can monkeypatch `sys.platform`. Routed
    through a plain str so mypy (strict, warn_unreachable) does not mark the
    win32 branch unreachable on the checking platform."""
    platform: str = sys.platform
    return platform == "win32"


def _is_executable(path: Path) -> bool:
    """Per-platform executability guard: on Windows `os.access(..., X_OK)` is
    True for ANY existing file, so the meaningful check there is the resolved
    launcher's extension; on POSIX it is the execute bit."""
    if _is_windows():
        return path.suffix.lower() in _WINDOWS_EXECUTABLE_SUFFIXES
    return os.access(path, os.X_OK)


def _launch_command(root_resolved: Path, server_dir: Path, name: str) -> Path | None:
    """The ADR-031 launch guard: the launcher must RESOLVE inside the root,
    exist, and be executable — anything else is refused with a hard log.
    Specs keep pointing at `bin/launch`; on Windows the sibling
    `bin/launch.cmd` is the real launcher (the altium fork ships both), and
    its absence fails closed — a POSIX shell script is never spawned there."""
    command = server_dir / "bin" / "launch"
    if _is_windows():
        windows_command = command.with_name(_WINDOWS_LAUNCHER_NAME)
        if not windows_command.is_file():
            logger.error(
                "REFUSED server %r: no Windows launcher %s next to the POSIX launch script",
                name,
                windows_command,
            )
            return None
        command = windows_command
    resolved = command.resolve()
    if not resolved.is_relative_to(root_resolved):
        logger.error(
            "REFUSED server %r: launch command escapes the integrations root (resolved outside %s)",
            name,
            root_resolved,
        )
        return None
    if not resolved.is_file():
        logger.error("REFUSED server %r: launch command %s does not exist", name, command)
        return None
    if not _is_executable(resolved):
        logger.error("REFUSED server %r: launch command %s is not executable", name, command)
        return None
    # SEC-L2: return the RESOLVED path so the validated target is what gets
    # executed — no symlink-swap window between check and launch.
    return resolved


def is_loopback_url(url: str) -> bool:
    """Whether `url` names an MCP server on THIS machine.

    THE security boundary for vendor-run servers. The companion runs inside the
    customer's network, so a companion that will dial an arbitrary URL is an
    SSRF primitive reachable through whatever can influence an allowlist file —
    cloud metadata at 169.254.169.254 being the classic target.

    Scheme is restricted to http/https and the host is matched EXACTLY against
    the loopback names, plus the whole 127.0.0.0/8 block. A hostname that merely
    starts with "127.0.0.1" is a different host and is refused.
    """
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    if host in _LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _launched_by(allowlist: Path) -> str:
    """Who starts this server, per its allowlist. Unreadable or undeclared means
    the historical default: a vendored fork this companion launches."""
    try:
        text = allowlist.read_text(encoding="utf-8")
    except OSError:
        return "companion"
    for line in text.splitlines():
        match = _LAUNCHED_BY_RE.match(line)
        if match is not None:
            return match.group(1)
    return "companion"


def _server_url(allowlist: Path, name: str) -> str | None:
    """The declared vendor-run endpoint, or None for a vendored stdio fork."""
    try:
        text = allowlist.read_text(encoding="utf-8")
    except OSError:
        return None
    for line in text.splitlines():
        match = _URL_LINE_RE.match(line)
        if match is None:
            continue
        url = match.group(1)
        if not is_loopback_url(url):
            logger.error(
                "REFUSED server %r: url %r is not loopback; the companion only "
                "connects to MCP servers on this machine",
                name,
                url,
            )
            return ""
        return url
    return None


def _default_envs_root() -> Path | None:
    """`<data>/mcp-envs` or the dev override; a relative override fails closed."""
    try:
        return runtime_envs_root(sys.platform, os.environ, Path.home())
    except ValueError:
        logger.error("REFUSED %s: not absolute; locked forks will not launch", ENVS_ROOT_ENV)
        return None


def _fork_interpreter(
    root_resolved: Path, server_dir: Path, name: str, envs: Path | None
) -> tuple[Path | None, str | None]:
    """The trusted env interpreter for a fork with a lockfile (§5).

    Returns `(interpreter, None)` when trusted, `(None, "needs_setup:<code>")`
    when the fork must not launch, and `(None, None)` for a fork with no lock
    (no Python dependencies, so no env). An in-tree `<fork>/.venv` is ignored.
    """
    if not ((server_dir / LOCK_NAME).exists() or (server_dir / LOCK_NAME).is_symlink()):
        return None, None
    lock = fork_lock(root_resolved, server_dir)
    if lock is None or envs is None:
        return None, "needs_setup:no_env"
    trust = evaluate_trust(
        name, lock, envs, platform=sys.platform, policy=owner_only_for(sys.platform)
    )
    if not trust.ready:
        logger.warning("server %r not launched: %s", name, trust.detail)
        return None, trust.detail
    return trust.interpreter, None


def _env_passthrough(server_dir: Path, name: str) -> tuple[str, ...]:
    """Variable names the fork declared, from its Solus-authored env.allow."""
    try:
        text = (server_dir / ENV_ALLOW_FILE).read_text(encoding="utf-8")
    except OSError:
        return ()
    names: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if _ENV_NAME_RE.fullmatch(line) is None:
            logger.error(
                "ignoring %r in %s env.allow: not an environment variable name", line, name
            )
            continue
        names.append(line)
    return tuple(names)


FREECAD_SERVER = "freecad"
FREECAD_TOKEN_ENV = "SOLUS_FREECAD_RPC_TOKEN"  # noqa: S105 - an env var name, not a secret
FREECAD_PORT_ENV = "SOLUS_FREECAD_RPC_PORT"


def _freecad_rpc_env(workspace: str | None = None) -> dict[str, str]:
    """The add-on's loopback RPC token and port (ADR-045), read from machine state, and the
    fork's workspace registered as a root the add-on may work in.

    Without a valid token file (add-on not installed, or the file is loose/malformed) nothing
    is delivered or registered and the fork reports the add-on unavailable. The token is never
    logged."""
    token = read_rpc_token()
    if token is None:
        logger.info(
            "no FreeCAD add-on token on this machine; freecad tools will report setup needed"
        )
        return {}
    if workspace:
        register_workspace(workspace)
    return {FREECAD_TOKEN_ENV: token, FREECAD_PORT_ENV: str(read_rpc_port())}


def _host_discovered_env(name: str) -> dict[str, str]:
    """Values only the companion can discover about this machine, by server.

    The kicad fork cannot find a GUI install under its pinned PATH; we can."""
    if name == FREECAD_SERVER:
        return {}  # delivered per spawn through `ServerLaunch.env_provider`, never frozen here
    cli = find_kicad_cli() if name == "kicad" else None
    if name == "kicad" and cli is None:
        logger.info("no KiCad install found in the standard locations; kicad exports will degrade")
    return {KICAD_CLI_ENV: cli} if cli is not None else {}


def _companion_server_name(allowlist: Path) -> str | None:
    """The validated server name, or None when this entry is not ours to launch."""
    server_dir = allowlist.parent
    name = _read_server_name(allowlist)
    if name is None or SERVER_NAME_RE.fullmatch(name) is None or name != server_dir.name:
        logger.warning(
            "skipping %s: server field %r missing, unsafe, or != directory name %r",
            allowlist,
            name,
            server_dir.name,
        )
        return None
    owner = _launched_by(allowlist)
    if owner != "companion":
        # Not ours to start. Skipping is the WHOLE behaviour: trying anyway
        # is how a cloud-side fork (no Node here) took the bridge down with
        # an abnormal session end before `hello` (SOLUSDEV-252, live).
        logger.info("server %r is launched by %s; not starting it here", name, owner)
        return None
    return name


def discover_servers(
    root: Path, *, workspace: str | None = None, envs_root: Path | None = None
) -> tuple[ServerLaunch, ...]:
    """Scan `<root>/*/allowlist.yaml` for vendored servers (ADR-031).

    H3 (companion half): when *workspace* is given (non-empty), every
    discovered server's declared env carries `SOLUS_MCP_WORKSPACE=workspace`
    — the one knob a fork's own confinement (e.g. the kicad fork's
    `solus/workspace.py::workspace_root()`) trusts. Omitted or empty means no
    server gets that variable, and each fork fails closed rather than
    confining to an arbitrary cwd.

    SOLUSDEV-329: a fork with a `requirements.lock.txt` launches only from its
    trusted env under *envs_root* (default: the OS app-data `mcp-envs`, or
    `SOLUS_COMPANION_MCP_ENVS_ROOT`); otherwise it is reported `not_launched`
    with `needs_setup:<code>` as its status detail."""
    root_resolved = root.resolve()
    envs = envs_root if envs_root is not None else _default_envs_root()
    declared_env = {"SOLUS_MCP_WORKSPACE": workspace} if workspace else {}
    servers: list[ServerLaunch] = []
    for allowlist in sorted(root.glob("*/allowlist.yaml")):
        server_dir = allowlist.parent
        name = _companion_server_name(allowlist)
        if name is None:
            continue
        reason = unavailable_reason(root_resolved, server_dir, sys.platform)
        if reason is not None:
            servers.append(ServerLaunch(name=name, unavailable_reason=reason))
            continue
        url = _server_url(allowlist, name)
        if url == "":  # declared, but refused as non-loopback
            continue
        command = None
        if url is None:
            # No url ⇒ a vendored fork, which must have a launcher.
            command = _launch_command(root_resolved, server_dir, name)
            if command is None:
                continue
        interpreter, setup = _fork_interpreter(root_resolved, server_dir, name, envs)
        if setup is not None:
            servers.append(ServerLaunch(name=name, unavailable_reason=setup))
            continue
        # Start from main's H3 workspace knob, then add ours — one dict, so
        # neither variable is lost.
        env: dict[str, str] = dict(declared_env)
        if interpreter is not None:
            env[INTERPRETER_ENV] = str(interpreter)
        env.update(_host_discovered_env(name))
        servers.append(
            ServerLaunch(
                name=name,
                command=command,
                url=url,
                env=env,
                env_provider=(
                    functools.partial(_freecad_rpc_env, workspace)
                    if name == FREECAD_SERVER
                    else None
                ),
                env_passthrough=_env_passthrough(server_dir, name),
                cwd=server_dir.resolve(),
            )
        )
    if not servers:
        # A wrong root and a correct-but-empty one used to be indistinguishable:
        # the glob simply yielded nothing and the companion ran with no tools.
        logger.warning("no MCP servers found under %s — is the integrations root correct?", root)
    return tuple(servers)


def default_integrations_root(executable: str | None = None) -> Path | None:
    """The vendored tree next to a packaged companion binary, if it is there.

    `SOLUS_COMPANION_INTEGRATIONS_ROOT` was required with no default and the
    desktop app never set it, so a packaged companion died at config validation
    while shipping the tree right beside itself. No default is invented when the
    tree is absent — that would turn a packaging mistake into a silent
    zero-server run.
    """
    binary = Path(executable or sys.executable)
    candidate = binary.parent / _PACKAGED_TREE
    return candidate if candidate.is_dir() else None


def _tighten_solus_home(parent: Path) -> None:
    """Ensure ~/.solus is 0700 (ADR-034, SOLUSDEV-166).

    MCP forks inherit HOME, so the directory must never be group/world
    readable. Runs on EVERY load — the common path reads a pre-existing valid
    id and would otherwise never re-tighten a dir an older build created with
    the default umask. Scoped to the Solus home ONLY: a custom
    SOLUS_COMPANION_INSTANCE_FILE points elsewhere (e.g. /tmp), and chmodding
    that would be wrong (review M6). Best-effort — a chmod failure must never
    stop the companion from starting.
    """
    if parent.name != SOLUS_HOME_DIRNAME:
        return
    try:
        if parent.is_dir():
            os.chmod(parent, 0o700)
    except OSError:
        pass


def load_instance_id(path: Path) -> str:
    """Read the persisted companion instance id, or create one (0600)."""
    _tighten_solus_home(path.parent)
    try:
        existing = path.read_text(encoding="utf-8").strip()
        if re.fullmatch(r"[0-9a-f]{32}", existing):
            return existing
    except OSError:
        pass
    instance_id = uuid.uuid4().hex
    path.parent.mkdir(parents=True, exist_ok=True)
    _tighten_solus_home(path.parent)  # a freshly created dir also gets 0700
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(instance_id)
    return instance_id


def _require(env: Mapping[str, str], key: str) -> str:
    value = env.get(key, "")
    if not value:
        raise ValueError(f"{key} is required")
    return value


def config_from_env(env: Mapping[str, str] | None = None) -> CompanionConfig:
    """Build a config from the environment. Servers are discovered separately
    (`discover_servers`) so callers control when the tree is scanned."""
    source = os.environ if env is None else env
    url = _require(source, "SOLUS_COMPANION_URL")
    parsed = urlparse(url)
    if parsed.scheme != "wss" and not (parsed.scheme == "ws" and parsed.hostname in _LOCAL_HOSTS):
        raise ValueError("SOLUS_COMPANION_URL must be wss:// (ws:// allowed only for localhost)")
    allowed_env = source.get("SOLUS_COMPANION_ALLOWED_HOSTS", "")
    allowed = (
        frozenset(host.strip().lower() for host in allowed_env.split(",") if host.strip())
        if allowed_env.strip()
        else frozenset(DEFAULT_ALLOWED_HOSTS)
    )
    host = (parsed.hostname or "").lower()
    if host not in allowed:
        raise ValueError(
            f"SOLUS_COMPANION_URL host {host!r} is not allowlisted; the bearer token is only "
            "sent to allowlisted hosts. Set SOLUS_COMPANION_ALLOWED_HOSTS to permit it."
        )
    # The env token is OPTIONAL under the Electron launch flow (BRG-04): the
    # app relays tokens over stdin AFTER spawn, and an empty box makes the
    # channel idle (never dialing blank) until the first token line arrives.
    token = source.get("SOLUS_COMPANION_TOKEN")
    if token is None and sys.stdin.isatty():
        raise ValueError("SOLUS_COMPANION_TOKEN is required when no stdin token relay is attached")
    configured = source.get("SOLUS_COMPANION_INTEGRATIONS_ROOT", "")
    if configured:
        integrations_root = Path(configured)
    else:
        fallback = default_integrations_root()
        if fallback is None:
            raise ValueError("SOLUS_COMPANION_INTEGRATIONS_ROOT is required")
        integrations_root = fallback
    instance_file = Path(
        source.get("SOLUS_COMPANION_INSTANCE_FILE", DEFAULT_INSTANCE_FILE)
    ).expanduser()
    # H3 (companion half): the project directory this companion serves —
    # optional. `None` (never an empty string) means "not configured", so
    # `discover_servers(..., workspace=config.workspace)` omits the env var
    # for every server rather than passing an empty one.
    workspace = source.get("SOLUS_COMPANION_WORKSPACE") or None
    return CompanionConfig(
        url=url,
        # The env token pre-seeds the box; stdin token lines refresh it later.
        token_source=TokenBox(token) if token is not None else TokenBox(),
        integrations_root=integrations_root,
        instance_id=load_instance_id(instance_file),
        allowed_hosts=allowed,
        workspace=workspace,
    )
