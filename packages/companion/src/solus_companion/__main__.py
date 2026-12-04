"""Companion entrypoint: `python -m solus_companion`.

Env config → server discovery → supervisor → channel loop. Runs until the
cloud sends a STOP close code (update required / revoked / superseded) or a
SIGINT/SIGTERM arrives, then shuts the servers down gracefully.
"""

import asyncio
import contextlib
import dataclasses
import logging
import os
import signal
import sys
from collections.abc import Callable, Mapping

from solus_companion.channel import run_channel
from solus_companion.config import (
    MAX_DRIVE_REPLY_LINE_BYTES,
    CompanionConfig,
    TokenBox,
    apply_token_line,
    config_from_env,
    discover_servers,
)
from solus_companion.drive.helper import DriveRelay
from solus_companion.drive.outline import stdout_writer
from solus_companion.drive.server import drive_server_from_env
from solus_companion.machine.server import MachineServer
from solus_companion.supervisor import BuiltinServer, Supervisor
from solus_companion.watch import workspace_path

logger = logging.getLogger("solus.companion")

HEALTH_INTERVAL_SECONDS = 30.0

# MCP-05 / M4, slice 3b: the stdin StreamReader must hold a drive_reply line
# carrying a capture (≤ 24 MiB as JSON), so its limit is the drive-reply bound;
# apply_token_line still rejects every OTHER line over the control bound before
# parsing. A line longer than THIS makes asyncio's readline raise ValueError
# instead of returning; the consume loop drops it and resyncs rather than
# letting the whole control channel die.
STDIN_READER_LIMIT = MAX_DRIVE_REPLY_LINE_BYTES


async def _health_loop(supervisor: Supervisor) -> None:
    while True:
        await asyncio.sleep(HEALTH_INTERVAL_SECONDS)
        await supervisor.ensure_healthy()


async def _consume_token_lines(reader: asyncio.StreamReader, box: TokenBox) -> None:
    """Read newline-delimited control lines until EOF, applying each. An
    oversize line (longer than the reader limit) makes `readline` raise
    ValueError — asyncio clears the offending bytes from the buffer, so we
    count the drop and resync on the next newline rather than dying (M4)."""
    dropped = 0
    while True:
        try:
            line = await reader.readline()
        except ValueError:
            dropped += 1
            logger.warning(
                "dropped oversize stdin line (over %d bytes); %d dropped so far",
                STDIN_READER_LIMIT,
                dropped,
            )
            continue
        if not line:  # EOF: the app hung up; keep running on the current token
            return
        apply_token_line(box, line)


async def _stdin_token_loop(box: TokenBox) -> None:
    """BRG-04 prep: newline-delimited JSON token lines from the desktop app."""
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=STDIN_READER_LIMIT)
    protocol = asyncio.StreamReaderProtocol(reader)
    await loop.connect_read_pipe(lambda: protocol, sys.stdin)
    await _consume_token_lines(reader, box)


def build_builtins(
    workspace: str | None,
    *,
    env: Mapping[str, str],
    platform: str = sys.platform,
    relay: DriveRelay | None = None,
) -> tuple[BuiltinServer, ...]:
    """The servers the companion implements natively. `drive` (ADR-041,
    sol-drive.md §3) advertises nothing unless the desktop switched it on and
    the pinned helper validates, and only inside the linked workspace."""
    linked = workspace_path(workspace)
    return (
        MachineServer(linked),
        drive_server_from_env(env, workspace=linked, platform=platform, relay=relay),
    )


_SHUTDOWN_SIGNALS = (signal.SIGINT, signal.SIGTERM)


def install_shutdown_handlers(
    loop: asyncio.AbstractEventLoop, cancel: Callable[[], object]
) -> None:
    """Run `cancel` on the loop when SIGINT/SIGTERM arrives.

    SOLUSDEV-326: Windows' asyncio loop has no add_signal_handler — it raised
    NotImplementedError and crashed the companion at startup — so there the
    plain signal.signal handler hands the cancel back to the loop thread-safely.
    """
    for sig in _SHUTDOWN_SIGNALS:
        try:
            loop.add_signal_handler(sig, cancel)
        except NotImplementedError:
            signal.signal(sig, lambda _sig, _frame: loop.call_soon_threadsafe(cancel))


async def _amain(config: CompanionConfig) -> int:
    # S5: the built-in `machine` server — advertises nothing (and fails closed)
    # until a project workspace is linked (SOLUS_COMPANION_WORKSPACE).
    # `workspace_path` is the same fail-closed resolution channel.py uses: an
    # unset OR non-existent SOLUS_COMPANION_WORKSPACE means NO workspace, so the
    # server advertises nothing rather than confining to a directory that is not
    # there.
    # Slice 3b (XPC): drive calls are relayed to the desktop — requests on
    # stdout, `drive_reply` lines back on the same stdin control channel as
    # tokens, routed by apply_token_line.
    relay = DriveRelay(stdout_writer())
    supervisor = Supervisor(
        config.servers,
        builtins=build_builtins(config.workspace, env=os.environ, relay=relay),
    )
    await supervisor.start_all()
    channel = asyncio.create_task(run_channel(config, supervisor))
    side_tasks = [asyncio.create_task(_health_loop(supervisor))]
    box = config.token_source if isinstance(config.token_source, TokenBox) else None
    if box is not None and not sys.stdin.isatty():
        box.drive_relay = relay
        relay.attached = True  # replies can arrive: the stdin loop is running
        side_tasks.append(asyncio.create_task(_stdin_token_loop(box)))
    install_shutdown_handlers(asyncio.get_running_loop(), channel.cancel)
    try:
        state = await channel
        logger.info("channel stopped: %s", state.stop_reason)
    except asyncio.CancelledError:
        logger.info("signal received; shutting down")
    finally:
        for task in side_tasks:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await supervisor.stop_all()
    return 0


def main() -> int:
    # SOLUSDEV-329: `solus-companion runtime …` is the fork-env provisioning CLI
    # (mcp-fork-runtime.md §6) — dispatched before any companion startup.
    if sys.argv[1:2] == ["runtime"]:
        from solus_companion.runtime import cli

        return cli.main(sys.argv[2:])
    # SOLUSDEV-331: `solus-companion freecad addon …` installs/removes the FreeCAD add-on
    # (ADR-045) — dispatched before any companion startup, like `runtime`.
    if sys.argv[1:2] == ["freecad"]:
        from solus_companion import cli as freecad_cli

        return freecad_cli.main(sys.argv[1:])
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    config = config_from_env()
    servers = discover_servers(config.integrations_root, workspace=config.workspace)
    logger.info("discovered %d server(s) under %s", len(servers), config.integrations_root)
    return asyncio.run(_amain(dataclasses.replace(config, servers=servers)))


if __name__ == "__main__":
    raise SystemExit(main())
