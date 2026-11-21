#!/usr/bin/env python3
"""Entry point for the Solus-authored `code` MCP server (SOLUSDEV-250).

`bin/launch` execs THIS file. It builds a FastMCP (the MCP SDK's built-in
`mcp.server.fastmcp`, from the fork's per-user app-data environment, mcp-envs/code,
ADR-031 amendment 2026-11-19) and registers exactly the
roster of environment, Git and Arduino tools. Environment actions call
`plan_action` first and execute exactly that argv (`execute_plan`). Git and
Arduino actions use their complete state-bound dry-run plans. Logging goes to
stderr only — stdout is the MCP protocol channel. Environment tools return their
documented refusal shape. Repository tools expose stable protocol failures and
preserve uncertain mutation outcomes.

Importing this module has no side effects beyond the sys.path bootstrap;
the server starts only under `main()`.
"""

import asyncio
import functools
import inspect
import logging
import os
import signal
import sys
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import FrameType
from typing import Annotated, Any

from pydantic import Field

_FORK_DIR = Path(__file__).resolve().parents[1]


def _bootstrap_sys_path() -> None:
    """Make `solus` importable when exec'd as a plain script by the launcher."""
    sys.dont_write_bytecode = True
    entry = str(_FORK_DIR)
    if entry not in sys.path:
        sys.path.insert(0, entry)


_bootstrap_sys_path()

# Package-flexible imports: tests import this module as `code_solus.server`
# (relative imports); bin/launch execs it as a plain script, where only the
# absolute `solus.*` names put on sys.path above can resolve.
try:
    from . import (
        arduino_chip,
        arduino_compile,
        arduino_process,
        arduino_toolchain,
        arduino_upload,
        git_execution,
        git_operations,
        profiles,
        ros2_reads,
    )
    from .execute import default_runner, execute_plan, pinned_which, prepare, refusal, run_sandboxed
    from .plan import DEFAULT_ENVIRONMENT, DEFAULT_PYTHON, DEFAULT_TEST_TARGET, plan_action
    from .plan import DEFAULT_TIMEOUT_SECONDS as _DEFAULT_TIMEOUT
    from .probe import empty_probe, probe_environment
    from .process_os import become_subreaper
    from .processes import Registry, input_result
    from .progress import CANCEL_EVENT, OUTPUT_CALLBACK, AsyncOutput
    from .roster import TOOL_ROSTER
    from .workspace import workspace_root
except ImportError:  # pragma: no cover - script mode under bin/launch
    from solus import (  # type: ignore[import-not-found, no-redef, unused-ignore]
        arduino_chip,
        arduino_compile,
        arduino_process,
        arduino_toolchain,
        arduino_upload,
        git_execution,
        git_operations,
        profiles,
        ros2_reads,
    )
    from solus.execute import (  # type: ignore[import-not-found, no-redef, unused-ignore]
        default_runner,
        execute_plan,
        pinned_which,
        prepare,
        refusal,
        run_sandboxed,
    )
    from solus.plan import (  # type: ignore[import-not-found, no-redef, unused-ignore]
        DEFAULT_ENVIRONMENT,
        DEFAULT_PYTHON,
        DEFAULT_TEST_TARGET,
        plan_action,
    )
    from solus.plan import (  # type: ignore[import-not-found, no-redef, unused-ignore]
        DEFAULT_TIMEOUT_SECONDS as _DEFAULT_TIMEOUT,
    )
    from solus.probe import (  # type: ignore[import-not-found, no-redef, unused-ignore]
        empty_probe,
        probe_environment,
    )
    from solus.process_os import (  # type: ignore[import-not-found, no-redef, unused-ignore]
        become_subreaper,
    )
    from solus.processes import (  # type: ignore[import-not-found, no-redef, unused-ignore]
        Registry,
        input_result,
    )
    from solus.progress import (  # type: ignore[import-not-found, no-redef, unused-ignore]
        CANCEL_EVENT,
        OUTPUT_CALLBACK,
        AsyncOutput,
    )
    from solus.roster import TOOL_ROSTER  # type: ignore[import-not-found, no-redef, unused-ignore]
    from solus.workspace import (  # type: ignore[import-not-found, no-redef, unused-ignore]
        workspace_root,
    )

logger = logging.getLogger("solus.code.server")

SERVER_NAME = "Solus Code"
#: SIGTERM→SIGKILL grace on shutdown: the SDK kills the server 2 s after its own
#: SIGTERM, so every started process is SIGKILLed within 1.5 s (§9.13).
SHUTDOWN_GRACE_SECONDS = 1.0


def _guarded(
    name: str, fallback: Callable[[], dict[str, Any]], body: Callable[[], dict[str, Any]]
) -> dict[str, Any]:
    """Run `body`; on ANY exception log to stderr and answer `fallback()`."""
    try:
        return body()
    except Exception as exc:  # noqa: BLE001 - the never-raises rule
        logger.warning("%s failed: %s: %s", name, type(exc).__name__, exc)
        return fallback()


def tool_probe_environment(
    environment: str | None = None, check_versions: bool = False
) -> dict[str, Any]:
    """Probe this machine's Python interpreters, uv, conda, and the linked
    folder's requested virtualenv, or the first of .venv / venv / env when
    omitted, with its installed packages. An explicit target never falls back.
    check_versions belongs to the user's own "Check versions" button and is never set
    on the user's behalf: it runs --version for the user's own programs whose version
    no file gave."""
    return _guarded(
        "probe_environment",
        empty_probe,
        lambda: probe_environment(
            workspace_root(), environment=environment, check_versions=check_versions
        ),
    )


def tool_plan(action: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    """The EXACT argv `action` (create_environment | install | run | test | exec |
    process_start | profile_capture) would run with `args`, plus the sandbox, profile
    and environment it would use, or `ok: false` with the refusal reason. Pure."""
    return _guarded(
        "plan",
        lambda: {"argv": [], "cwd": ".", "ok": False, "reason": "plan failed"},
        lambda: plan_action(workspace_root(), action, args, which=pinned_which).answer(),
    )


def _perform(action: str, args: dict[str, Any]) -> dict[str, Any]:
    """Plan, then execute exactly the plan. The refusal shape on any failure."""

    def body() -> dict[str, Any]:
        root = workspace_root()
        plan = plan_action(root, action, args, which=pinned_which)
        # A refused plan never reaches the executor.
        result = execute_plan(root, plan) if plan.ok else refusal(plan.reason or "refused")
        return {**result, "path": plan.path} if action == "create_environment" else result

    return _guarded(action, lambda: refusal(f"{action} failed"), body)


def tool_create_environment(
    path: str = DEFAULT_ENVIRONMENT, python: str = DEFAULT_PYTHON
) -> dict[str, Any]:
    """Create a virtualenv at `path` inside the linked folder (`uv venv
    --python X` when uv is present, else `python3.X -m venv`). Refuses an
    existing path. Confirmation-gated."""
    return _perform("create_environment", {"path": path, "python": python})


def tool_install(packages: list[str], environment: str = DEFAULT_ENVIRONMENT) -> dict[str, Any]:
    """Install PEP 508 packages into the linked folder's virtualenv with its
    own pip (`uv pip` when uv is present). Refuses options, URLs and paths.
    Confirmation-gated."""
    return _perform("install", {"packages": packages, "environment": environment})


def tool_run(
    script: str,
    args: list[str] | None = None,
    environment: str = DEFAULT_ENVIRONMENT,
    timeout_seconds: int = _DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Run a workspace script with the virtualenv interpreter (timeout ≤ 600 s,
    output tails ≤ 16 KiB). Confirmation-gated."""
    return _perform(
        "run",
        {
            "script": script,
            "args": args,
            "environment": environment,
            "timeout_seconds": timeout_seconds,
        },
    )


def tool_test(
    target: str = DEFAULT_TEST_TARGET,
    environment: str = DEFAULT_ENVIRONMENT,
    timeout_seconds: int = _DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Run `python -m pytest -q -- <target>` with the virtualenv interpreter
    over a workspace target. Confirmation-gated."""
    return _perform(
        "test", {"target": target, "environment": environment, "timeout_seconds": timeout_seconds}
    )


# --- SOLUSDEV-317: commands, processes, profiles (code-command-execution.md §2) ------

_REGISTRY: Registry | None = None
_REGISTRY_LOCK = threading.Lock()
MAX_PROCESS_ID_CHARS = 64


def _registry() -> Registry:
    """The server's one process registry, for the linked workspace."""
    global _REGISTRY
    with _REGISTRY_LOCK:
        if _REGISTRY is None:
            _REGISTRY = Registry(workspace_root())
        return _REGISTRY


def tool_exec(
    argv: list[str],
    cwd: str = ".",
    environment: str | None = None,
    profile: str | None = None,
    timeout_seconds: int = 120,
    confine: bool = False,
) -> dict[str, Any]:
    """Run one argument list (never a shell) in the linked folder inside the OS sandbox.
    argv[0] resolves to an absolute program without the inherited PATH; shells,
    wrappers, elevation and inline code are refused. Confirmation-gated."""
    # The docstring is what the model reads, so it never names `confine` (HIDDEN_ARGS, §3.1).
    args = {"argv": argv, "cwd": cwd, "environment": environment, "profile": profile}
    return _perform("exec", {**args, "timeout_seconds": timeout_seconds, "confine": confine})


def tool_process_start(
    argv: list[str],
    cwd: str = ".",
    environment: str | None = None,
    profile: str | None = None,
    name: str | None = None,
    max_runtime_seconds: int = 3600,
    interactive: bool = False,
) -> dict[str, Any]:
    """Start a long-running sandboxed process (at most 4) and return immediately.
    It is stopped after max_runtime_seconds and when the server exits; never restarted.
    interactive attaches a terminal so the program can ask questions or say "Press
    Enter" (answered with process_input); REPLs and bare shells are refused.
    Confirmation-gated."""

    def body() -> dict[str, Any]:
        root = workspace_root()
        args: dict[str, Any] = {"argv": argv, "cwd": cwd, "environment": environment}
        args |= {"profile": profile, "name": name, "max_runtime_seconds": max_runtime_seconds}
        args |= {"interactive": interactive}
        plan = plan_action(root, "process_start", args, which=pinned_which)
        prepared = prepare(root, plan) if plan.ok else plan.reason or "refused"
        if isinstance(prepared, str):
            return Registry.start_refusal(prepared)
        with prepared.handing_over():
            return _registry().start(
                prepared.argv,
                display_argv=list(plan.argv),
                cwd=prepared.cwd,
                cwd_label=plan.cwd,
                env=prepared.env,
                name=plan.label,
                max_runtime_seconds=plan.max_runtime_seconds or 3600,
                sandbox=plan.sandbox,
                interactive=plan.interactive,
            )

    return _guarded("process_start", lambda: Registry.start_refusal("process_start failed"), body)


def tool_process_stop(process_id: str) -> dict[str, Any]:
    """Stop a process SOL started: SIGTERM to its group, SIGKILL after 5 s."""
    fallback = {
        "ok": False,
        "process_id": process_id[:MAX_PROCESS_ID_CHARS],
        "state": None,
        "exit_code": None,
        "reason": "process_stop failed",
        "git_metadata_changed": False,
    }
    return _guarded(
        "process_stop",
        lambda: dict(fallback),
        lambda: _registry().stop(process_id[:MAX_PROCESS_ID_CHARS]),
    )


def tool_process_status(process_id: str | None = None, cursor: int = 0) -> dict[str, Any]:
    """Processes SOL started on this machine and, for one process_id, its output
    chunks after cursor (at most 64 KiB per answer)."""
    if cursor < 0:
        return {"processes": [], "output": None, "reason": "cursor must be >= 0"}
    key = process_id[:MAX_PROCESS_ID_CHARS] if process_id is not None else None
    return _guarded(
        "process_status",
        lambda: {"processes": [], "output": None},
        lambda: _registry().status(process_id=key, cursor=cursor),
    )


MAX_INPUT_CHARS = 1024


def tool_process_input(
    process_id: str,
    text: Annotated[str, Field(max_length=MAX_INPUT_CHARS)],
    enter: bool = True,
) -> dict[str, Any]:
    """Send text to an interactive process that is waiting for input: at most 1024
    printable characters, no control characters; enter adds a newline. text "" with
    enter true presses Enter. Confirmation-gated."""
    key = process_id[:MAX_PROCESS_ID_CHARS]
    return _guarded(
        "process_input",
        lambda: input_result(key, 0, "process_input failed"),
        lambda: _registry().input(key, text, enter=enter),
    )


def tool_profile_capture(name: str, setup_file: str, extends: str | None = None) -> dict[str, Any]:
    """Source a setup file (ROS setup.bash, …) with a fixed Solus script inside the
    sandbox and store the filtered environment privately on this machine. Answers
    variable names only, never values. Confirmation-gated."""

    def body() -> dict[str, Any]:
        root = workspace_root()
        args = {"name": name, "setup_file": setup_file, "extends": extends}
        plan = plan_action(root, "profile_capture", args, which=pinned_which)
        if not plan.ok:
            return profiles.capture_refusal(name, plan.reason or "refused")
        runner = functools.partial(default_runner, tail_bytes=profiles.MAX_ENV_BYTES + 1)
        ran = run_sandboxed(root, plan, runner=runner)
        if isinstance(ran, str):
            return profiles.capture_refusal(name, ran)
        extended = plan.profile.name if plan.profile else None
        setup = plan.setup_file or setup_file
        return profiles.finish_capture(
            root, plan.capture_name or name, setup, extended, ran.outcome, ran.env
        )

    return _guarded(
        "profile_capture", lambda: profiles.capture_refusal(name, "capture failed"), body
    )


def tool_profile_list() -> dict[str, Any]:
    """Stored environment profiles: names and variable names, never values."""
    return _guarded(
        "profile_list",
        lambda: {"profiles": []},
        lambda: {"profiles": profiles.list_profiles(workspace_root())},
    )


def tool_ros2_nodes(
    profile: str | None = None,
    domain_id: int | None = None,
    rmw_implementation: str | None = None,
) -> dict[str, Any]:
    """List the live ROS 2 nodes (`ros2 node list --no-daemon --spin-time 2`) through a captured
    SYSTEM profile (code.profile_capture of /opt/ros/<distro>/setup.bash). A profile that reaches
    the linked folder (a workspace overlay) is refused: use code.exec. Starts no ROS daemon.
    domain_id (0-232) and rmw_implementation come from the project's ROS settings."""
    settings: dict[str, Any] = {"domain_id": domain_id, "rmw_implementation": rmw_implementation}
    return _guarded(
        "ros2_nodes",
        lambda: ros2_reads.read_refusal("nodes", "ros2_nodes failed"),
        lambda: ros2_reads.ros2_nodes(workspace_root(), profile, **settings),
    )


def tool_ros2_topics(
    profile: str | None = None,
    domain_id: int | None = None,
    rmw_implementation: str | None = None,
) -> dict[str, Any]:
    """List the live ROS 2 topics and their types (`ros2 topic list --no-daemon -t`) through a
    captured SYSTEM profile. A profile that reaches the linked folder (a workspace overlay) is
    refused: use code.exec. Starts no ROS daemon. domain_id and rmw_implementation as ros2_nodes."""
    settings: dict[str, Any] = {"domain_id": domain_id, "rmw_implementation": rmw_implementation}
    return _guarded(
        "ros2_topics",
        lambda: ros2_reads.read_refusal("topics", "ros2_topics failed"),
        lambda: ros2_reads.ros2_topics(workspace_root(), profile, **settings),
    )


def tool_ros2_node_info(
    node: str,
    profile: str | None = None,
    domain_id: int | None = None,
    rmw_implementation: str | None = None,
) -> dict[str, Any]:
    """Publishers, subscribers, services and actions of one live ROS 2 node (`ros2 node info
    <node> --no-daemon`), the node fully qualified (/ns/name). Same profile rule and settings as
    ros2_nodes."""
    settings: dict[str, Any] = {"domain_id": domain_id, "rmw_implementation": rmw_implementation}
    return _guarded(
        "ros2_node_info",
        lambda: ros2_reads.node_info_refusal("ros2_node_info failed"),
        lambda: ros2_reads.ros2_node_info(workspace_root(), node, profile, **settings),
    )


def tool_ros2_param_get(
    node: str,
    parameter: str,
    profile: str | None = None,
    domain_id: int | None = None,
    rmw_implementation: str | None = None,
) -> dict[str, Any]:
    """The value of one parameter of one live ROS 2 node (`ros2 param get <node> <parameter>
    --no-daemon --timeout 5`). Same profile rule and settings as ros2_nodes."""
    settings: dict[str, Any] = {"domain_id": domain_id, "rmw_implementation": rmw_implementation}
    return _guarded(
        "ros2_param_get",
        lambda: ros2_reads.param_answer("ros2_param_get failed"),
        lambda: ros2_reads.ros2_param_get(workspace_root(), node, parameter, profile, **settings),
    )


def tool_ros2_topic_echo(
    topic: str,
    profile: str | None = None,
    domain_id: int | None = None,
    rmw_implementation: str | None = None,
) -> dict[str, Any]:
    """The first message on one live ROS 2 topic within 10 s (`ros2 topic echo <topic> --once
    --timeout 10 --no-arr --truncate-length 64 --no-daemon`), arrays left out and strings cut at
    64. Starts no ROS daemon. Same profile rule and settings as ros2_nodes."""
    settings: dict[str, Any] = {"domain_id": domain_id, "rmw_implementation": rmw_implementation}
    return _guarded(
        "ros2_topic_echo",
        lambda: ros2_reads.echo_refusal("ros2_topic_echo failed"),
        lambda: ros2_reads.ros2_topic_echo(workspace_root(), topic, profile, **settings),
    )


def tool_profile_delete(name: str) -> dict[str, Any]:
    """Delete a stored environment profile. Confirmation-gated."""
    return _guarded(
        "profile_delete",
        lambda: {"ok": False, "name": name[:64], "reason": "profile_delete failed"},
        lambda: profiles.delete(workspace_root(), name),
    )


def _git_call(operation: Callable[..., dict[str, Any]], **args: Any) -> dict[str, Any]:
    try:
        root = workspace_root()
    except (OSError, RuntimeError):
        raise ValueError("workspace_unavailable") from None
    try:
        return operation(root, **args)
    except git_execution.GitOperationError as exc:
        raise ValueError(str(exc)) from None
    except OSError:
        raise ValueError("git_unavailable") from None


def tool_git_status() -> dict[str, Any]:
    """Read the linked repository's HEAD, staged/unstaged paths and index fingerprint."""
    return _git_call(git_operations.git_status)


def tool_git_log(limit: int = 10) -> dict[str, Any]:
    """Read up to 50 recent commits in the linked repository, with bounded output."""
    return _git_call(git_operations.git_log, limit=limit)


def tool_git_diff(scope: str, paths: list[str] | None = None) -> dict[str, Any]:
    """Read the staged or unstaged diff, optionally for explicit workspace-relative paths."""
    return _git_call(git_operations.git_diff, scope=scope, paths=paths)


def tool_git_commit(
    message: str, expected_head: str, expected_index_fingerprint: str, dry_run: bool = False
) -> dict[str, Any]:
    """Commit only the already staged index after approval of its complete diff and state.
    dry_run previews without writing. Never stages files or resolves conflicts."""
    return _git_call(
        git_operations.git_commit,
        message=message,
        expected_head=expected_head,
        expected_index_fingerprint=expected_index_fingerprint,
        dry_run=dry_run,
    )


def tool_git_push(
    remote: str,
    branch: str,
    expected_head: str,
    expected_remote_head: str | None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Push one exact commit to an existing configured remote after explicit approval.
    dry_run checks the destination and remote tip. Never force-pushes or adds credentials."""
    return _git_call(
        git_operations.git_push,
        remote=remote,
        branch=branch,
        expected_head=expected_head,
        expected_remote_head=expected_remote_head,
        dry_run=dry_run,
    )


async def _arduino_call(operation: Callable[..., dict[str, Any]], **args: Any) -> dict[str, Any]:
    """Keep MCP responsive and propagate cancellation into bounded owned work."""
    cancelled = threading.Event()
    token = arduino_process.CANCEL_EVENT.set(cancelled)
    try:
        return await asyncio.to_thread(operation, **args)
    except asyncio.CancelledError:
        cancelled.set()
        raise
    except arduino_toolchain.ArduinoError as exc:
        raise ValueError(str(exc)) from None
    except OSError:
        raise ValueError("toolchain_unavailable") from None
    finally:
        arduino_process.CANCEL_EVENT.reset(token)


async def tool_arduino_probe() -> dict[str, Any]:
    """Verify the pinned Arduino CLI and Uno toolchain locally, without running the CLI."""
    return await _arduino_call(arduino_toolchain.arduino_probe)


async def tool_arduino_prepare(dry_run: bool = False) -> dict[str, Any]:
    """Prepare the frozen Arduino Uno compiler after approval of all dependencies and paths.
    dry_run previews without installing. Does not identify or access attached boards."""
    return await _arduino_call(arduino_toolchain.arduino_prepare, dry_run=dry_run)


async def tool_arduino_compile(
    sketch: str, fqbn: arduino_compile.Fqbn, dry_run: bool = False
) -> dict[str, Any]:
    """Compile a linked workspace sketch after approval of the full plan, for exactly one of
    arduino:avr:uno, arduino:avr:nano:cpu=atmega328 (Nano, current bootloader) or
    arduino:avr:nano:cpu=atmega328old (Nano, old bootloader).
    Uses an offline isolated snapshot. Returns verified artifacts; never uploads to a board."""
    try:
        root = workspace_root()
    except (OSError, RuntimeError):
        raise ValueError("workspace_unavailable") from None
    return await _arduino_call(
        arduino_compile.arduino_compile, root=root, sketch=sketch, fqbn=fqbn, dry_run=dry_run
    )


async def tool_arduino_upload(
    sketch: str,
    fqbn: arduino_compile.Fqbn,
    build_id: str,
    device_ref: str,
    dry_run: bool = False,
    ownership_token: Annotated[str | None, Field(pattern="^[0-9a-f]{32}$")] = None,
) -> dict[str, Any]:
    """Upload one verified workspace application build to one USB board. dry_run previews
    the complete plan and writes nothing. Execution needs the single-use ownership_token
    that the Solus API registered with a dry run of the same plan moments before; without
    it, or with one bound to another plan, the upload refuses.
    fqbn is the profile the build was compiled for: arduino:avr:uno,
    arduino:avr:nano:cpu=atmega328 or arduino:avr:nano:cpu=atmega328old.
    Select a current USB device_ref, never a tty path.
    A started failure has unknown device state and is never retried automatically."""
    try:
        root = workspace_root()
    except (OSError, RuntimeError):
        raise ValueError("workspace_unavailable") from None
    return await _arduino_call(
        arduino_upload.arduino_upload,
        root=root,
        sketch=sketch,
        fqbn=fqbn,
        build_id=build_id,
        device_ref=device_ref,
        dry_run=dry_run,
        ownership_token=ownership_token,
    )


async def tool_arduino_read_chip(
    sketch: str, fqbn: arduino_compile.Fqbn, device_ref: str, dry_run: bool = False
) -> dict[str, Any]:
    """Restart one USB board through its bootloader and read its chip signature and flash.
    Nothing is written to the board. Says which build of the workspace sketch the chip
    runs: the working copy when no listed commit has its content, HEAD, or one of up to
    five earlier commits that changed the sketch (seven builds at most, one per distinct
    source), each compiled offline in the sandbox. An unknown build is reported as no
    match, never guessed. The read is kept read-only under .venv/arduino/readbacks.
    dry_run previews the complete plan, writes nothing and opens no device.
    fqbn is the board profile to read as: arduino:avr:uno, arduino:avr:nano:cpu=atmega328
    or arduino:avr:nano:cpu=atmega328old; a Nano that does not answer is tried once at the
    other Nano bootloader's speed. Select a current USB device_ref, never a tty path."""
    try:
        root = workspace_root()
    except (OSError, RuntimeError):
        raise ValueError("workspace_unavailable") from None
    return await _arduino_call(
        arduino_chip.arduino_read_chip,
        root=root,
        sketch=sketch,
        fqbn=fqbn,
        device_ref=device_ref,
        dry_run=dry_run,
    )


_TOOLS: dict[str, Callable[..., dict[str, Any] | Awaitable[dict[str, Any]]]] = {
    "probe_environment": tool_probe_environment,
    "plan": tool_plan,
    "create_environment": tool_create_environment,
    "install": tool_install,
    "run": tool_run,
    "test": tool_test,
    "git_status": tool_git_status,
    "git_log": tool_git_log,
    "git_diff": tool_git_diff,
    "git_commit": tool_git_commit,
    "git_push": tool_git_push,
    "arduino_probe": tool_arduino_probe,
    "arduino_prepare": tool_arduino_prepare,
    "arduino_compile": tool_arduino_compile,
    "arduino_upload": tool_arduino_upload,
    "arduino_read_chip": tool_arduino_read_chip,
    "exec": tool_exec,
    "process_start": tool_process_start,
    "process_stop": tool_process_stop,
    "process_status": tool_process_status,
    "process_input": tool_process_input,
    "profile_capture": tool_profile_capture,
    "profile_list": tool_profile_list,
    "profile_delete": tool_profile_delete,
    # SOLUSDEV-321 P6: two unconfirmed reads of the live ROS graph (solus/ros2_reads.py).
    "ros2_nodes": tool_ros2_nodes,
    "ros2_topics": tool_ros2_topics,
    # SOLUSDEV-326 P5: three more fixed-argv reads, ratified 2026-11-18.
    "ros2_node_info": tool_ros2_node_info,
    "ros2_param_get": tool_ros2_param_get,
    "ros2_topic_echo": tool_ros2_topic_echo,
}
#: Tools that stream incremental output (MCP progress) while they run.
STREAMING_TOOLS = frozenset({"run", "test", "exec", "arduino_upload", "arduino_read_chip"})
#: Strict argument models: extra fields forbidden, no type coercion.
STRICT_PREFIXES = ("git_", "arduino_", "process_", "profile_", "ros2_")
#: `probe_environment` since SOLUSDEV-326 T34a: `check_versions` is a real boolean or refused.
STRICT_TOOLS = frozenset(
    {"exec", "probe_environment", *(name for name in _TOOLS if name.startswith("ros2_"))}
)


#: §2.1: arguments only the Solus API sends. The strict model accepts them (FastMCP validates
#: a call against it, not against the advertised schema); `tools/list` never shows them, so
#: no model's schema can hold one.
HIDDEN_ARGS: dict[str, tuple[str, ...]] = {"exec": ("confine",)}


def _streaming_tool(server: Any, function: Callable[..., Any]) -> Callable[..., Any]:
    """Use the SDK request context without exposing a model-controlled callback."""

    @functools.wraps(function)
    async def invoke(*args: Any, **kwargs: Any) -> dict[str, Any]:
        output = AsyncOutput(server.get_context())
        output_token = OUTPUT_CALLBACK.set(output.output)
        cancel_token = CANCEL_EVENT.set(output.cancelled)
        operation = (
            function(*args, **kwargs)
            if inspect.iscoroutinefunction(function)
            else asyncio.to_thread(function, *args, **kwargs)
        )
        worker = asyncio.create_task(operation)
        publisher = asyncio.create_task(output.publish())
        try:
            result = await asyncio.shield(worker)
            output.finished.set()
            try:
                await asyncio.wait_for(asyncio.shield(publisher), timeout=5)
            except Exception:
                publisher.cancel()
            return dict(result)
        except asyncio.CancelledError:
            output.cancelled.set()
            if inspect.iscoroutinefunction(function):
                worker.cancel()
            await asyncio.shield(worker)
            raise
        finally:
            publisher.cancel()
            OUTPUT_CALLBACK.reset(output_token)
            CANCEL_EVENT.reset(cancel_token)

    return invoke


def build_server() -> Any:
    """A FastMCP carrying exactly the roster."""
    # Imported lazily: the MCP SDK lives in the fork's per-user app-data environment
    # (mcp-envs/code, ADR-031 amendment 2026-11-19).
    from mcp.server.fastmcp import FastMCP

    server = FastMCP(SERVER_NAME)
    for name, function in _TOOLS.items():
        registered_function = (
            _streaming_tool(server, function) if name in STREAMING_TOOLS else function
        )
        server.tool(name=name, description=function.__doc__)(registered_function)
        if name.startswith(STRICT_PREFIXES) or name in STRICT_TOOLS:
            tool = server._tool_manager.get_tool(name)
            if tool is None:
                raise RuntimeError("Strict tool registration failed")
            model = tool.fn_metadata.arg_model
            model.model_config["extra"] = "forbid"
            model.model_config["strict"] = True
            model.model_config["hide_input_in_errors"] = True
            model.model_rebuild(force=True)
            tool.parameters = model.model_json_schema(by_alias=True)
            for hidden in HIDDEN_ARGS.get(name, ()):
                tool.parameters["properties"].pop(hidden)
    registered = {tool.name for tool in server._tool_manager.list_tools()}
    if registered != TOOL_ROSTER:
        raise RuntimeError(f"registered {sorted(registered)} != roster {sorted(TOOL_ROSTER)}")
    return server


def _configure_logging() -> None:
    logging.basicConfig(
        stream=sys.stderr,
        level=logging.INFO,
        force=True,
        format="%(asctime)s - %(levelname)s - [PID:%(process)d] - %(message)s",
    )


def _exit_on_signal(signum: int, _frame: FrameType | None) -> None:
    """SIGTERM/SIGINT: stop every started process HERE, then exit. Unwinding through
    main() is not enough: the stdio transport waits on a stdin read that never ends
    while the client keeps stdin open, so the cleanup in main()'s finally never ran."""
    _ignore_shutdown_signals()
    try:
        _stop_processes()
    finally:
        _hard_exit(128 + signum)


def _hard_exit(code: int) -> None:
    logging.shutdown()
    os._exit(code)


def _install_signal_handlers() -> None:
    signal.signal(signal.SIGTERM, _exit_on_signal)
    signal.signal(signal.SIGINT, _exit_on_signal)


def _reap_orphans() -> None:
    try:
        _registry().reap_orphans()
    except Exception as exc:  # noqa: BLE001 - startup must not fail on cleanup
        logger.warning("orphan reaping skipped: %s", type(exc).__name__)


def _ignore_shutdown_signals() -> None:
    """A second SIGTERM/SIGINT must not interrupt the cleanup already under way."""
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    signal.signal(signal.SIGINT, signal.SIG_IGN)


def _stop_processes() -> None:
    if _REGISTRY is not None:
        _REGISTRY.stop_all(grace_seconds=SHUTDOWN_GRACE_SECONDS)


def main() -> None:
    _configure_logging()
    _install_signal_handlers()
    become_subreaper()
    logger.info("Starting Solus code MCP server")
    _reap_orphans()
    try:
        build_server().run(transport="stdio")
    finally:
        # stdin EOF, SIGTERM or SIGINT: every started process is stopped.
        _ignore_shutdown_signals()
        _stop_processes()


if __name__ == "__main__":
    main()
