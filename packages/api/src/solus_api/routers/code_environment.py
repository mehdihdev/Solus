"""`GET /projects/{id}/code-environment` — this machine's Code environment
(SOLUSDEV-250 / INTEGRATIONS I3; `docs/api/code-environment.md` §2).

The probe is LIVE over the caller's own bridge session (`code.probe_environment`);
requirements, conflicts and the proposal are pure reads of the graph. Nothing
here executes a command — that is SOL + the approval card only.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Annotated, Any, Final

from fastapi import APIRouter, Query
from pydantic import ValidationError

from solus_api.agent.tools.environment import resolve_environment
from solus_api.agent.tools.tool import ToolException
from solus_api.bridge.registry import BridgeSession
from solus_api.bridge.service import dispatch
from solus_api.core.errors import APIError
from solus_api.core.responses import envelope
from solus_api.deps import BridgeSessionsDep, ProjectCtx, SessionDep, SettingsDep, require_role
from solus_api.models import Role, Source
from solus_api.routers.local_folder import _live_session, _machine_source
from solus_api.schemas import serialize_source
from solus_api.services.code_environment_adapter import _Interpreter, _Probe
from solus_api.services.events import emit_event

logger = logging.getLogger("solus.routers.code_environment")

router = APIRouter(prefix="/api/v1/projects/{project_id}/code-environment")

PROBE_TOOL: Final = "code.probe_environment"
_PROBE_TIMEOUT_SECONDS: Final = 25.0
#: Security review M6: the desktop polls this route every 30 s and on window
#: focus while a probe can take longer than that — without a bound, probes
#: overlap and each one spawns several subprocesses on the customer machine.
#: One live probe per (user, project, machine) is reused for this long.
PROBE_CACHE_SECONDS: Final = 10.0
_ProbeKey = tuple[uuid.UUID, uuid.UUID, str]
_CacheKey = tuple[_ProbeKey, str]
_probe_cache: dict[_CacheKey, tuple[float, dict[str, Any] | None]] = {}
_probe_locks: dict[_CacheKey, asyncio.Lock] = {}


async def _cached_probe(
    key: _ProbeKey, live: Any, call_cap: int, *, tool: str = PROBE_TOOL
) -> dict[str, Any] | None:
    """The `tool` probe for `key`, at most once per PROBE_CACHE_SECONDS and never
    two in flight for the same key (the second caller awaits the first)."""
    cache_key = (key, tool)
    lock = _probe_locks.setdefault(cache_key, asyncio.Lock())
    async with lock:
        now = time.monotonic()
        cached = _probe_cache.get(cache_key)
        if cached is not None and now - cached[0] < PROBE_CACHE_SECONDS:
            return cached[1]
        probe = await _probe(live, call_cap, tool=tool)
        # Stamped when the answer arrived, so a slow probe's entry is not born stale and
        # evicted (with its lock) under a caller still waiting on it.
        now = time.monotonic()
        _probe_cache[cache_key] = (now, probe)
        for stale in [k for k, (at, _) in _probe_cache.items() if now - at >= PROBE_CACHE_SECONDS]:
            held = _probe_locks.get(stale)
            if held is not None and held.locked():
                continue  # dropping a held lock would hand the next caller a free one
            _probe_cache.pop(stale, None)
            _probe_locks.pop(stale, None)
        return probe


async def _probe(
    live: Any,
    call_cap: int,
    *,
    tool: str = PROBE_TOOL,
    args: dict[str, object] | None = None,
    timeout: float = _PROBE_TIMEOUT_SECONDS,
) -> dict[str, Any] | None:
    """One read tool over the live session: its dict value, or None when the session is
    down, the tool is not advertised, it timed out or declined. Never raises."""
    if live is None or not any(spec.descriptor.name == tool for spec in live.inventory):
        return None
    try:
        async with asyncio.timeout(timeout):
            result = await dispatch(live, tool, args or {}, call_cap_bytes=call_cap)
    except (TimeoutError, ToolException):
        logger.info("%s declined", tool)
        return None
    return result.value if result.ok and isinstance(result.value, dict) else None


# --- checked versions (SOLUSDEV-326 T34b; docs/api/code-environment.md §2.1) --------------

#: Underscore-prefixed, so `serialize_source` never returns it.
CHECKED_VERSIONS_KEY: Final = "_checked_versions"
_MAX_CHECKED: Final = 16
#: Nine programs (eight interpreters and uv) at the fork's 10 s each, plus the probe itself.
_CHECK_TIMEOUT_SECONDS: Final = 120.0
_Stamp = tuple[str, int, int]


def _programs(probe: dict[str, Any]) -> list[Any]:
    interpreters = probe.get("interpreters")
    listed = interpreters if isinstance(interpreters, list) else []
    return [probe.get("python"), *listed, probe.get("uv")]


def _stamp(entry: Any) -> _Stamp | None:
    """(path, size, mtime_ns): what a kept checked version is valid for."""
    if not isinstance(entry, dict):
        return None
    path, size, mtime_ns = entry.get("path"), entry.get("size"), entry.get("mtime_ns")
    if isinstance(path, str) and type(size) is int and type(mtime_ns) is int:
        return (path, size, mtime_ns)
    return None


def checked_versions(probe: dict[str, Any]) -> list[dict[str, Any]]:
    """The `{path, size, mtime_ns, version}` records a `check_versions` answer carries. The
    answer is the machine's, so each entry is validated strictly and a bad one is skipped."""
    records: dict[str, dict[str, Any]] = {}
    for raw in _programs(probe):
        try:
            entry = _Interpreter.model_validate(raw)
        except ValidationError:
            continue
        if entry.version_source != "checked" or not entry.version:
            continue
        if entry.size is None or entry.mtime_ns is None:
            continue
        records.setdefault(
            entry.path,
            {
                "path": entry.path,
                "size": entry.size,
                "mtime_ns": entry.mtime_ns,
                "version": entry.version,
            },
        )
    return list(records.values())


def _known(stored: Any) -> dict[_Stamp, dict[str, Any]]:
    rows = stored if isinstance(stored, list) else []
    return {
        stamp: row
        for row in rows
        if (stamp := _stamp(row)) is not None and isinstance(row.get("version"), str)
    }


def merge_checked_versions(probe: dict[str, Any], stored: Any) -> dict[str, Any]:
    """`probe` with each "version not checked" entry answered from the stored record of the
    same path, size and mtime. Returns a new dict: the cached probe is shared."""
    known = _known(stored)

    def fill(entry: Any) -> Any:
        stamp = _stamp(entry)
        if stamp is None or entry.get("version") is not None or stamp not in known:
            return entry
        return {**entry, "version": known[stamp]["version"], "version_source": "checked"}

    merged = {**probe}
    for key in ("python", "uv"):
        if key in merged:
            merged[key] = fill(merged[key])
    if isinstance(merged.get("interpreters"), list):
        merged["interpreters"] = [fill(entry) for entry in merged["interpreters"]]
    return merged


MachineId = Annotated[str, Query(min_length=32, max_length=32, pattern=r"^[0-9a-f]{32}$")]

#: The checks running now: a second press is refused (409), never queued, and the GET
#: answers from the cache instead of waiting behind one.
# ponytail: per process, like the bridge session a check needs; a shared store if a
# check ever runs on another process than the one holding the session.
_checks_in_flight: set[_ProbeKey] = set()


async def _checked_probe(
    ctx: ProjectCtx, live: Any, call_cap: int, key: _ProbeKey
) -> dict[str, Any]:
    """The `check_versions` probe, validated, or 502. Holds the GET probe's lock, so a
    check and a view never run their probes together."""
    cache_key = (key, PROBE_TOOL)
    async with _probe_locks.setdefault(cache_key, asyncio.Lock()):
        probe = await _probe(
            live, call_cap, args={"check_versions": True}, timeout=_CHECK_TIMEOUT_SECONDS
        )
        try:
            _Probe.model_validate(probe)
        except ValidationError:
            logger.warning(
                "check versions failed project=%s user=%s answered=%s",
                ctx.project.id,
                ctx.user.id,
                probe is not None,
            )
            raise APIError(502, "probe_failed", "This machine did not answer.") from None
        assert probe is not None
        _probe_cache[cache_key] = (time.monotonic(), probe)
        return probe


def _view_probe_during_check(key: _ProbeKey) -> dict[str, Any] | None:
    """What a view shows while a check runs: the last answer, or nothing. It never waits."""
    cached = _probe_cache.get((key, PROBE_TOOL))
    return cached[1] if cached is not None else None


@router.post("/check-versions")
async def check_code_environment_versions(
    ctx: ProjectCtx,
    session: SessionDep,
    sessions: BridgeSessionsDep,
    settings: SettingsDep,
    machine_id: MachineId,
) -> dict[str, Any]:
    """The person's own "Check versions" button: the only sender of `check_versions`."""
    require_role(ctx, Role.MEMBER)
    source = await _machine_source(session, ctx, machine_id)
    if source is None:
        raise APIError(404, "not_found", "No linked folder on this machine.")
    live = _live_session(sessions, ctx, machine_id)
    if live is None or not any(spec.descriptor.name == PROBE_TOOL for spec in live.inventory):
        raise APIError(409, "bridge_offline", "This machine is not connected.")
    key = (ctx.user.id, ctx.project.id, machine_id)
    if key in _checks_in_flight:
        raise APIError(409, "check_in_progress", "A version check is already running.")
    _checks_in_flight.add(key)
    try:
        # The check can take two minutes: the request's transaction ends here, so no
        # pooled connection is held while the machine works.
        await session.commit()
        probe = await _checked_probe(ctx, live, settings.bridge_tool_call_max_bytes, key)
    finally:
        _checks_in_flight.discard(key)
    # Read again and locked: a re-link during the check is not written back stale, and a
    # folder unlinked meanwhile is gone.
    source = await _machine_source(session, ctx, machine_id, for_update=True)
    if source is None:
        raise APIError(404, "not_found", "No linked folder on this machine.")
    checked = checked_versions(probe)
    still = {_stamp(entry) for entry in _programs(probe)}
    paths = {row["path"] for row in checked}
    records = checked + [
        row
        for stamp, row in _known(source.config.get(CHECKED_VERSIONS_KEY)).items()
        if stamp in still and row["path"] not in paths
    ]
    source.config = {**source.config, CHECKED_VERSIONS_KEY: records[:_MAX_CHECKED]}
    emit_event(
        session,
        user=ctx.user,
        event_type="code.environment.versions_checked",
        team_id=ctx.team.id,
        project_id=ctx.project.id,
        payload={"count": len(checked)},
    )
    logger.info(
        "versions checked project=%s user=%s count=%d", ctx.project.id, ctx.user.id, len(checked)
    )
    view = _view(source, live, probe, await resolve_environment(session, ctx.project.id))
    await session.commit()
    return view


@router.get("")
async def get_code_environment(
    ctx: ProjectCtx,
    session: SessionDep,
    sessions: BridgeSessionsDep,
    settings: SettingsDep,
    machine_id: MachineId,
) -> dict[str, Any]:
    require_role(ctx, Role.MEMBER)
    source = await _machine_source(session, ctx, machine_id)
    live = _live_session(sessions, ctx, machine_id)
    key = (ctx.user.id, ctx.project.id, machine_id)
    if source is None:
        probe = None
    elif key in _checks_in_flight:
        probe = _view_probe_during_check(key)
    else:
        probe = await _cached_probe(key, live, settings.bridge_tool_call_max_bytes)
    proposal = await resolve_environment(session, ctx.project.id) if source else None
    emit_event(
        session,
        user=ctx.user,
        event_type="code_environment.viewed",
        team_id=ctx.team.id,
        project_id=ctx.project.id,
        payload={
            "linked": source is not None,
            "probed": probe is not None,
            "conflicts": len((proposal or {}).get("conflicts", [])),
        },
    )
    return _view(source, live, probe, proposal)


def _view(
    source: Source | None,
    live: BridgeSession | None,
    probe: dict[str, Any] | None,
    proposal: dict[str, Any] | None,
) -> dict[str, Any]:
    """The §2 answer; `probe` carries the stored checked versions that still match."""
    code_server = live is not None and any(
        spec.descriptor.name == PROBE_TOOL for spec in live.inventory
    )
    if probe is not None and source is not None:
        probe = merge_checked_versions(probe, source.config.get(CHECKED_VERSIONS_KEY))
    files = sorted(
        {
            r["source_file"]
            for env in (proposal or {}).get("environments", [])
            for r in env["requirements"]
        }
    )
    return envelope(
        {
            "source": serialize_source(source) if source is not None else None,
            "bridge": {"connected": live is not None, "code_server": code_server},
            "probe": probe,
            "requirements": {
                "count": (proposal or {}).get("requirement_count", 0),
                "files": files,
            },
            "conflicts": (proposal or {}).get("conflicts", []),
            "proposal": (
                {"environments": proposal["environments"], "split": proposal["split"]}
                if proposal
                else None
            ),
        }
    )
