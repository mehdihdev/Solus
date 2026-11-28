"""SOLUSDEV-330 P1-08: the one service that starts, lists, reads and stops bench sessions
(docs/api/bench-sessions.md §1). The REST routes and SOL's `bench.*` tools both go through it,
so a session opens, is refused and is reported the same way whoever asked.

`open_bench_session` only sequences its parts:

- `_subject_for` turns one validated config into what would open: the opener, its label and
  device, the subject it is of (§3) and the boards it needs. The graph is read, nothing opens.
- `_attach_or_open` applies the attach rule (§4), then `_restart_gate` (§5, which fails closed),
  then opens through `_mapped_start`, which maps every failure to the API's error.

Order of refusals (§2): the subject, the attach rule with its 64-part cap, the restart check, the
session cap and the open. Nothing is opened or widened before a refusal.

Every graph read is the caller's: `current_scope` is whatever the route or the tool bound, and
nothing bound hides nothing, so a tool binds its member's scope first. Who sees a session takes
its viewer as an argument (`session_hidden`). The service adds rows (data events) to the
caller's database session and never commits: the route, or the tool's turn, does.

The provider config models live in `bench_router.py`, which imports this module at its top;
they are imported here inside the functions that read them.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Final, Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.core.errors import APIError
from solus_api.hardware.local_runtime import SessionPlan, plan_session, prepare_session
from solus_api.hardware.store import hardware_entity, robot_root
from solus_api.livebench.bench_subject_types import (
    BenchActor,
    BenchDeps,
    BenchSubject,
    LocalMediaRealConfig,
    PartsRealConfig,
    RestartPolicy,
    StartedSession,
    SubjectKind,
    SubjectRecording,
)
from solus_api.livebench.bench_subjects import (
    TOO_MANY_PARTS,
    AttachPlan,
    carrying_refs,
    plan_attach,
    present_session,
    raw_devices_of_others,
    recording_shown_to,
    resolve_parts,
    restarting,
    serial_device_ref,
    session_hidden,
    stream_brains_hidden,
    subject_of,
    subject_shown_to,
)
from solus_api.livebench.replay_provider import confined_file, replay_session
from solus_api.livebench.robot_link import link_planning
from solus_api.livebench.runs.routine_stop import close_claim, stop_session_routines
from solus_api.livebench.session_link_brains import link_brains
from solus_api.livebench.sessions import (
    AmbiguousDeviceError,
    BenchSessionOut,
    DeviceBusyError,
    DeviceNotFoundError,
    SessionNotFoundError,
    SessionStillStartingError,
    TooManySessionsError,
)
from solus_api.livebench.sim_tests.sim_test_attached import SIM_TEST_SEATS, SimTestSeat
from solus_api.models import GraphEntity, utcnow
from solus_api.services.events import emit_event

if TYPE_CHECKING:
    from solus_api.livebench.bench_router import (
        BenchSessionIn,
        GazeboSimConfig,
        HardwareRealConfig,
        McapSimConfig,
        MujocoSimConfig,
        ReplayRealConfig,
        RobotRealConfig,
        SerialRealConfig,
    )

logger = logging.getLogger(__name__)

RUNNER_ABSENT: Final = "livebench is not installed on this server"
SESSION_NOT_FOUND: Final = "Session not found"
MCAP_UNCONFIGURED: Final = "MCAP replay is not configured on this server (bench_data_root unset)"
AMBIGUOUS_DEVICE: Final = "More than one device matches — pick one explicitly"
RESTART_REQUIRED: Final = "Opening this restarts a running board. Confirm, then send allow_restart."
#: What a raw serial start that names neither a serial number nor a path is called where its
#: board must be named (a refusal's details, an approval): its ref cannot be known before it opens.
UNNAMED_DEVICE: Final = "serial"


@dataclass(frozen=True)
class SessionOpening:
    """What one validated config would open, with nothing opened yet."""

    #: the opener the session manager awaits
    open_conn: Callable[[], Awaitable[Any]]
    label: str
    #: the session's device record. The manager keeps this very dict and a hardware opener
    #: completes it while it opens, so it is never copied.
    device: dict[str, Any] | None
    subject: BenchSubject
    #: the entity every part is judged under: a robot, or a part bound on its own
    root_id: UUID | None = None
    #: the picked parts of a robot; empty takes everything that resolves
    picked: tuple[UUID, ...] = ()
    #: the boards of the graph this opens (device refs): what a later start attaches to
    refs: frozenset[str] = frozenset()
    #: a raw device: the device ref the restart check asks about, when one is known
    ask: tuple[str, ...] = ()
    #: a raw device with no known ref: what counts as restarting without being asked about
    unasked: tuple[str, ...] = ()
    #: hardware of the graph: its plan, to prepare fewer brains and to say what each carries
    plan: SessionPlan | None = None
    runner: Any = None  # SOLUSDEV-330 P10: the runner planned with (a LinkRunner, or local)
    routed: Mapping[str, str | None] | None = None  # P10: prepare_session's `routed`


@dataclass(frozen=True)
class RestartPlan:
    """What an open would restart, with nothing opened: the boards (device refs, or the path of
    a device no ref is known for) and the subject's name, for SOL's hook and card."""

    refs: tuple[str, ...]
    subject_name: str


def _runner(deps: BenchDeps) -> Any:
    """The local runner; `503 source_unavailable` on an API that has none (a hosted API)."""
    if deps.local is None:
        raise APIError(503, "source_unavailable", RUNNER_ABSENT)
    return deps.local


def _mujoco_opening(local: Any, project_id: UUID, cfg: MujocoSimConfig) -> SessionOpening:
    async def open_mujoco() -> Any:
        return await local.open_mujoco(
            project_id=project_id,
            xml=cfg.mjcf_xml,
            scene_name=cfg.scene_name,
            sample_hz=cfg.sample_hz,
            duration_seconds=cfg.duration_seconds,
        )

    label = f"MuJoCo {cfg.scene_name}"
    return SessionOpening(open_mujoco, label, None, subject_of("scene", root=None, name=label))


def _gazebo_opening(local: Any, project_id: UUID, cfg: GazeboSimConfig) -> SessionOpening:
    async def open_gazebo() -> Any:
        return await local.open_gazebo(
            list(cfg.topics),
            project_id=project_id,
            family=cfg.family,
            world=cfg.world,
            model=cfg.model,
        )

    label = (
        f"Gazebo {cfg.world}/{cfg.model}" if cfg.world else f"Gazebo ({len(cfg.topics)} topic(s))"
    )
    return SessionOpening(open_gazebo, label, None, subject_of("scene", root=None, name=label))


def _mcap_opening(
    local: Any, settings: Any, project_id: UUID, cfg: McapSimConfig
) -> SessionOpening:
    """A recording confined under the configured data root; `503` while no root is set. Its
    subject names the file, never its place on the server."""
    root = settings.bench_data_root
    if not root:
        raise APIError(503, "source_unavailable", MCAP_UNCONFIGURED)
    path = confined_file(
        root, cfg.mcap_path, field="mcap_path", root_name="bench data root", suffix=".mcap"
    )

    async def open_mcap() -> Any:
        return await local.open_mcap(path, project_id=project_id, topics=cfg.topics)

    subject = subject_of(
        "recording", root=None, name=path.name, recording=SubjectRecording(name=path.name)
    )
    return SessionOpening(open_mcap, f"MCAP replay {path.name}", None, subject)


async def _serial_opening(local: Any, actor: BenchActor, cfg: SerialRealConfig) -> SessionOpening:
    """A raw serial device, claimed for the requesting member (SOLUSDEV-326). It is a `device`
    subject with no root and holds no board of the graph, so no later start attaches to it. The
    restart check asks about its device ref; a start whose ref cannot be known (a path no
    detected device has) counts as restarting, with the path named."""

    async def open_serial() -> Any:
        try:
            return await local.open_serial(
                cfg.serial_number,
                project_id=actor.project_id,
                user_id=actor.user.id,
                baud=cfg.baud,
                confirmed_device_path=cfg.confirmed_device_path,
                driver_id=cfg.driver_id,
                driver_params=cfg.driver_params,
            )
        except DeviceBusyError as exc:  # SOLUSDEV-326: busy is never "could not be started"
            raise APIError(409, "device_busy", str(exc), details=exc.details()) from exc

    # Wire contract with the desktop's session-to-device matching: an explicit pick rides
    # `device_path`; serial-bound sessions leave it None.
    device = {
        "serial_number": cfg.serial_number,
        "device_path": cfg.confirmed_device_path,
        "baud": cfg.baud,
        "driver_id": cfg.driver_id,
    }
    label = f"Serial {cfg.serial_number or cfg.confirmed_device_path}"
    ref = await serial_device_ref(local, cfg.serial_number, cfg.confirmed_device_path)
    return SessionOpening(
        open_serial,
        label,
        device,
        subject_of("device", root=None, name=label),
        ask=() if ref is None else (ref,),
        unasked=(cfg.confirmed_device_path or UNNAMED_DEVICE,) if ref is None else (),
    )


async def _replay_opening(
    local: Any, settings: Any, db: AsyncSession, project_id: UUID, cfg: ReplayRealConfig
) -> SessionOpening:
    """A recording replayed as one of the project's robots (dev only): a `robot` subject that
    opens no board, so it holds none and the restart check never asks about it."""
    open_conn, label, device, robot_id = await replay_session(local, db, project_id, cfg, settings)
    robot = await robot_root(db, project_id, robot_id)
    subject = subject_of("robot", root=robot_id, name=robot.name)
    return SessionOpening(open_conn, label, device, subject, root_id=robot_id)


async def _hardware_opening(
    local: Any,
    db: AsyncSession,
    actor: BenchActor,
    root: GraphEntity,
    picked: tuple[UUID, ...] = (),
) -> SessionOpening:
    """A robot or a part bound on its own, opened from its config through the one shared opener
    (SOLUSDEV-326): the host check, then each brain this host reaches, the others reported on
    the session's device. With `picked` parts only the brains that carry them are prepared."""
    plan = await plan_session(local, db, actor.project_id, root, computers=True)
    runner, routed = await link_planning.plan_links(local, db, actor, plan)
    only_refs = carrying_refs(plan.owner, picked) if picked else None
    opener = await prepare_session(runner, plan, actor.user.id, only_refs=only_refs, routed=routed)
    kind: SubjectKind = "parts" if picked else "robot" if plan.robot else "part"
    return SessionOpening(
        opener.open,
        opener.label,
        opener.device,
        subject_of(kind, root=root.id, name=root.name, part_ids=picked),
        root_id=root.id,
        picked=picked,
        refs=frozenset(ref for _, ref, _ in opener.documents),
        plan=plan,
        runner=runner,
        routed=routed,
    )


async def _graph_opening(
    local: Any,
    settings: Any,
    db: AsyncSession,
    actor: BenchActor,
    cfg: ReplayRealConfig | RobotRealConfig | HardwareRealConfig | PartsRealConfig,
) -> SessionOpening:
    """A session of hardware in the graph. The picked parts of one robot open as that robot
    filtered to them; one lone part picked opens exactly as the `hardware` provider opens it."""
    from solus_api.livebench.bench_router import ReplayRealConfig, RobotRealConfig

    project_id = actor.project_id
    if isinstance(cfg, ReplayRealConfig):
        return await _replay_opening(local, settings, db, project_id, cfg)
    if isinstance(cfg, PartsRealConfig):
        parts = await resolve_parts(db, project_id, cfg.part_ids)
        picked = tuple(part.id for part in parts.parts) if parts.robot else ()
        return await _hardware_opening(local, db, actor, parts.root, picked)
    root = (
        await robot_root(db, project_id, cfg.robot_entity_id)
        if isinstance(cfg, RobotRealConfig)
        else await hardware_entity(db, project_id, cfg.entity_id)
    )
    return await _hardware_opening(local, db, actor, root)


async def _subject_for(
    deps: BenchDeps, db: AsyncSession, actor: BenchActor, body: BenchSessionIn
) -> SessionOpening:
    """What the validated config opens and what it is of. Nothing is opened here: the graph is
    read (an unknown, another team's and a hidden robot or part are one `404`; parts of two
    roots `422 subject_split`; a picked part on no brain `422`) and the opener is prepared."""
    from solus_api.livebench.bench_router import (
        GazeboSimConfig,
        McapSimConfig,
        MujocoSimConfig,
        SerialRealConfig,
    )

    local, cfg = _runner(deps), body.config
    if isinstance(cfg, MujocoSimConfig):
        return _mujoco_opening(local, actor.project_id, cfg)
    if isinstance(cfg, GazeboSimConfig):
        return _gazebo_opening(local, actor.project_id, cfg)
    if isinstance(cfg, McapSimConfig):
        return _mcap_opening(local, deps.settings, actor.project_id, cfg)
    if isinstance(cfg, SerialRealConfig):
        return await _serial_opening(local, actor, cfg)
    if isinstance(cfg, LocalMediaRealConfig):  # P5: `local_media_start` alone opens cameras
        raise APIError(422, "validation_error", "Cameras on this computer open no board to plan.")
    return await _graph_opening(local, deps.settings, db, actor, cfg)


async def _mapped_start(
    start: Callable[[], Awaitable[BenchSessionOut]], provider: str
) -> BenchSessionOut:
    """Run a session start, each failure mapped to the API's error."""
    from solus_api.livebench.bench_router import _device_wire

    try:
        return await start()
    except TooManySessionsError as exc:
        raise APIError(409, "too_many_sessions", str(exc)) from exc
    except AmbiguousDeviceError as exc:
        raise APIError(
            409,
            "device_ambiguous",
            AMBIGUOUS_DEVICE,
            details=[_device_wire(candidate) for candidate in exc.candidates],
        ) from exc
    except DeviceNotFoundError as exc:
        raise APIError(404, "device_not_found", str(exc)) from exc
    except APIError:
        raise
    except ValueError as exc:
        raise APIError(422, "validation_error", str(exc)) from exc
    except Exception as exc:
        # Honest degradation (§7): a source that cannot start is unavailable — log the cause,
        # never crash the caller on device or simulator input.
        logger.exception("bench session start failed: provider=%s", provider)
        raise APIError(503, "source_unavailable", f"{provider} could not be started") from exc


async def _restart_gate(
    local: Any,
    policy: RestartPolicy,
    refs: Iterable[str],
    approved_refs: frozenset[str],
    *,
    unasked: tuple[str, ...] = (),
) -> tuple[str, ...]:
    """The boards this open restarts: those among `refs` the runner says restart (`restarting`,
    which fails closed) and every `unasked` one. `allow` returns them; `refuse` raises
    `409 restart_required` when there is any; `approved` raises unless each is in
    `approved_refs`. The refusal names every restarting board, and nothing was opened."""
    found = (*await restarting(local, refs), *unasked)
    allowed = policy == "allow" or (policy == "approved" and approved_refs.issuperset(found))
    if found and not allowed:
        logger.info(
            "bench session start refused, restart required: policy=%s boards=%s", policy, found
        )
        raise APIError(
            409,
            "restart_required",
            RESTART_REQUIRED,
            details=[{"device_ref": ref} for ref in found],
        )
    return found


def _refs_to_ask(opening: SessionOpening, open_refs: frozenset[str]) -> tuple[str, ...]:
    """The device refs the restart check asks about: for hardware of the graph the boards still
    to open, for a raw device its own ref (none for a provider that opens no board)."""
    return opening.ask if opening.plan is None else tuple(sorted(open_refs))


async def _presented(
    deps: BenchDeps,
    db: AsyncSession,
    project_id: UUID,
    record: BenchSessionOut,
    viewer_id: UUID,
    owner_id: UUID | None,
) -> BenchSessionOut:
    """The record as one viewer reads it (§7): `mine`, the running recording naming it when
    theirs to read, no unresolved device of another member (§6), `last_summary` for its owner
    only, its root as its subject where it states none (§3), each link row's brain in an active
    real session, and no link or stream row of a brain hidden from them (decision 17, K34 a)."""
    live = record.status != "ended" and record.mode == "real"
    theirs = record.mode == "real" and owner_id not in (None, viewer_id)
    try:  # P7: read before the awaits; a session that left the ended ring counts none
        calls = deps.manager.model_calls(project_id, record.id)
    except SessionNotFoundError:
        calls = {}
    seen = await link_brains(db, project_id, record.links) if live or theirs else {}
    return present_session(
        record,
        viewer_id=viewer_id,
        owner_id=owner_id,
        recording=await recording_shown_to(db, deps.captures, project_id, viewer_id, record.id),
        others_raw=raw_devices_of_others(deps.manager, project_id, viewer_id),
        subject=await subject_shown_to(db, project_id, viewer_id, record),
        brains=seen if live else {},
        hidden_refs=frozenset(ref for ref, brain in seen.items() if brain.brain_id is None),
        hidden_brains=await stream_brains_hidden(db, project_id, record, viewer_id, owner_id),
        model_calls=calls,
        looks=None if deps.looks is None else deps.looks.status(project_id, record.id),
    )


def _carried(opening: SessionOpening, held: frozenset[str]) -> list[UUID] | None:
    """The picked parts that ride on one of `held`, the boards one session holds. None for
    hardware of the graph that picked nothing: its holders take everything."""
    if opening.plan is None:
        return []
    if not opening.picked:
        return None
    owner = opening.plan.owner
    return [part for part in opening.picked if carrying_refs(owner, [part]) & held]


def _not_widened(
    deps: BenchDeps,
    project_id: UUID,
    opening: SessionOpening,
    session_id: UUID,
    held: frozenset[str] | None,
) -> str | None:
    """Widen one session over the boards it holds (`held`; None: it holds none of them any
    more). Returns why it was left as it was, or None once it is widened."""
    if held is None:
        return "NotAHolder"
    try:
        deps.manager.widen(project_id, session_id, _carried(opening, held))
    except (SessionNotFoundError, ValueError) as exc:
        return type(exc).__name__
    return None


def _widen(
    deps: BenchDeps, actor: BenchActor, opening: SessionOpening, session_ids: Iterable[UUID]
) -> tuple[UUID, ...]:
    """Each of the caller's holding sessions takes the picked parts it carries, or everything
    where the start picked nothing. Returns those widened: a holder that ended or died
    meanwhile, or is full, is logged and left as it was (the 64-part cap was refused before
    anything opened, so this is a race, never the rule)."""
    project_id = actor.project_id
    held = dict(deps.manager.holders(project_id, actor.user.id, opening.refs))
    widened: list[UUID] = []
    for session_id in session_ids:
        reason = _not_widened(deps, project_id, opening, session_id, held.get(session_id))
        if reason is None:
            widened.append(session_id)
            continue
        logger.warning(
            "bench session not widened: project=%s session=%s error=%s",
            project_id,
            session_id,
            reason,
        )
    return tuple(widened)


def _attached(
    deps: BenchDeps, actor: BenchActor, opening: SessionOpening, plan: AttachPlan
) -> StartedSession:
    """An attach (§4): the caller's sessions already hold every board, so nothing opens, no
    restart is asked about and no slot is taken; the holders take the picked parts."""
    manager, project_id = deps.manager, actor.project_id
    assert plan.attach_to is not None  # the caller attaches only to a session the plan names
    if not _widen(deps, actor, opening, (plan.attach_to,)):
        raise APIError(422, "validation_error", TOO_MANY_PARTS)  # before any other is widened
    others = _widen(deps, actor, opening, plan.widen)
    link_planning.session_for(opening.runner, plan.attach_to)  # K31 (c): the session it is in
    record = manager.get(project_id, plan.attach_to)
    logger.info(
        "bench session attached: project=%s session=%s widened=%d",
        project_id,
        record.id,
        len(others),
    )
    return StartedSession(record=record, attached=True, widened=others)


async def _narrowed(
    local: Any, actor: BenchActor, opening: SessionOpening, open_refs: frozenset[str]
) -> SessionOpening:
    """The opening cut down to the boards still to open, where the caller's sessions already
    hold some of them (a partial overlap, §4): the opener is prepared again for those alone."""
    if opening.plan is None or open_refs == opening.refs:
        return opening
    runner = opening.runner or local
    opener = await prepare_session(
        runner, opening.plan, actor.user.id, only_refs=open_refs, routed=opening.routed
    )
    return replace(
        opening,
        open_conn=opener.open,
        label=opener.label,
        device=opener.device,
        refs=frozenset(ref for _, ref, _ in opener.documents),
    )


async def _start(
    deps: BenchDeps, actor: BenchActor, body: BenchSessionIn, opening: SessionOpening
) -> BenchSessionOut:
    """The session manager's start for one opening. Every session is judged (§9)."""
    assert not isinstance(body.config, LocalMediaRealConfig)  # dispatched first (P5)
    return await deps.manager.start(
        actor.project_id,
        mode=body.mode,
        provider=body.config.provider,
        label=opening.label,
        open_conn=opening.open_conn,
        window_seconds=body.config.window_seconds,
        device=opening.device,
        robot_entity_id=opening.root_id,
        owner_user_id=actor.user.id,
        evaluate=True,
        subject=opening.subject,
        device_refs=opening.refs,
        started_via=actor.via,
        only_parts=opening.picked or None,
        session_id=link_planning.session_for(opening.runner),  # K31 (c): its link's stills
    )


async def _attach_plan(
    deps: BenchDeps, actor: BenchActor, opening: SessionOpening, provider: str
) -> AttachPlan:
    """The attach rule over the sessions that are live now. The project's dead sessions are
    ended first, as every start ends them: a dead session holds no board, and the restart
    check must never be asked while one still claims a board (a held board is answered "no
    restart", and the open would then end the dead session and restart the board unasked). A
    sweep that fails refuses the start (`503 source_unavailable`): nothing is planned on a
    set of sessions that is not known to be live."""
    project_id = actor.project_id
    try:
        await deps.manager.sweep(project_id)
    except Exception as exc:
        logger.exception("bench session sweep failed: project=%s provider=%s", project_id, provider)
        raise APIError(503, "source_unavailable", f"{provider} could not be started") from exc
    return plan_attach(
        deps.manager, project_id, actor.user.id, opening.refs, part_ids=opening.picked
    )


def _scene_session(
    deps: BenchDeps, actor: BenchActor, body: BenchSessionIn, opening: SessionOpening
) -> BenchSessionOut | None:
    """The caller's own oldest ACTIVE session on the scene a sim open names (P9-11b): the same
    provider, world and model, compared as the stored session holds them (its provider and its
    label). Never another person's, never an ended one, never one a test's end is closing (it is
    as absent: a new session opens); None for an open naming no world and model, so for another
    person's scene the open goes on exactly as if none existed."""
    cfg, manager, project_id = body.config, deps.manager, actor.project_id
    if body.mode != "sim" or None in (getattr(cfg, "world", None), getattr(cfg, "model", None)):
        return None
    return next(
        (
            record
            for record in manager.list(project_id, status="active", mode="sim")
            if (record.status, record.provider, record.label)
            == ("active", cfg.provider, opening.label)
            and manager.owner_of(project_id, record.id) == actor.user.id
            and SIM_TEST_SEATS.attachable(project_id, record.id)
        ),
        None,
    )


async def _attach_or_open(
    deps: BenchDeps,
    actor: BenchActor,
    body: BenchSessionIn,
    needed: SessionOpening,
    policy: RestartPolicy,
    approved_refs: frozenset[str],
) -> StartedSession:
    """The attach rule over the caller's own sessions, then the restart check on the boards
    still to open, then the open; the caller's other holders take the picked parts last."""
    plan = await _attach_plan(deps, actor, needed, body.config.provider)
    scene = _scene_session(deps, actor, body, needed)
    if scene is not None:  # P9-11b: the caller's own session on this scene; nothing changes
        logger.info("bench session attached: project=%s session=%s", actor.project_id, scene.id)
        return StartedSession(record=scene, attached=True)
    if plan.attach_to is not None:
        return _attached(deps, actor, needed, plan)
    opening = await _narrowed(deps.local, actor, needed, plan.open_refs)
    restarted = await _restart_gate(
        opening.runner or deps.local,
        policy,
        _refs_to_ask(opening, plan.open_refs),
        approved_refs,
        unasked=opening.unasked,
    )
    if restarted and opening.device is not None:
        opening.device["restarted"] = list(restarted)  # on the dict the manager keeps
    record = await _mapped_start(lambda: _start(deps, actor, body, opening), body.config.provider)
    return StartedSession(
        record=record, restarted=restarted, widened=_widen(deps, actor, needed, plan.widen)
    )


def _emit_session(
    db: AsyncSession, actor: BenchActor, event_type: str, record: BenchSessionOut
) -> None:
    """One data event for a session that started or stopped: identifiers only."""
    emit_event(
        db,
        user=actor.user,
        event_type=event_type,
        team_id=actor.team_id,
        project_id=actor.project_id,
        payload={"provider": record.provider, "mode": record.mode, "session_id": str(record.id)},
    )


async def open_bench_session(
    deps: BenchDeps,
    db: AsyncSession,
    actor: BenchActor,
    body: BenchSessionIn,
    *,
    restart: RestartPolicy = "allow",
    approved_refs: frozenset[str] = frozenset(),
    for_test: SimTestSeat | None = None,
) -> StartedSession:
    """Start the session the validated body asks for, for `actor`, and say what happened: a new
    session (with the boards it restarted and the caller's sessions it widened), or an attach
    to a session the caller already has. `bench.session_started` is emitted for a new session
    only. The record answered is presented for `actor` (§7). A person's attach (not a running
    test's, `for_test`) makes the session theirs: no test's cleanup closes it after that. A
    running test's seat is entered in the step the open or attach returns (`sim_test_attached`),
    and a session a test's end is closing is never attached to."""
    if isinstance(body.config, LocalMediaRealConfig):  # P5: cameras on this computer (§15)
        from solus_api.livebench.local_media import local_media_start

        return await local_media_start(deps, db, actor, body.config)
    opening = await _subject_for(deps, db, actor, body)
    started = await _attach_or_open(deps, actor, body, opening, restart, approved_refs)
    project_id, session_id, opened = actor.project_id, started.record.id, not started.attached
    if for_test is not None:  # no await since the attach rule picked the session
        SIM_TEST_SEATS.enter(
            deps.manager, project_id, session_id, for_test, utcnow(), opened=opened
        )
    viewer = actor.user.id  # the caller started it, or attached to a session of their own
    try:
        if opened:
            _emit_session(db, actor, "bench.session_started", started.record)
        elif for_test is None:
            deps.manager.person_attached(project_id, session_id, mark=True)
        shown = await _presented(deps, db, project_id, started.record, viewer, viewer)
    except (Exception, asyncio.CancelledError):
        if await _failed_tail(deps, db, actor, started, for_test):
            raise asyncio.CancelledError from None
        raise
    return replace(started, record=shown)


async def _failed_tail(
    deps: BenchDeps,
    db: AsyncSession,
    actor: BenchActor,
    started: StartedSession,
    seat: SimTestSeat | None,
) -> bool:
    """The answer of an open failed (or was cancelled) once the session was picked. A session a
    person's call created is closed again; an attach of a person closes nothing. A test's seat is
    left, and the session closed only when that leave says so (a test opened it, no other live
    test and no person is on it). Answers whether a cancel arrived meanwhile."""
    project_id, session_id = actor.project_id, started.record.id
    if seat is None:
        return not started.attached and await _unopened(deps, project_id, session_id)
    left = SIM_TEST_SEATS.leave(
        deps.manager, project_id, session_id, seat, utcnow(), opened=not started.attached
    )
    if left != "close":
        return False
    if started.attached:  # the test that opened it committed its start event
        _emit_session(db, actor, "bench.session_stopped", started.record)
    try:
        return await _unopened(deps, project_id, session_id)
    finally:
        SIM_TEST_SEATS.closed(project_id, session_id)


async def _unopened(deps: BenchDeps, project_id: UUID, session_id: UUID) -> bool:
    """A session this call opened, whose answer then failed or was cancelled, is closed again,
    shielded (nothing else knows it is open). Answers whether a cancel arrived meanwhile."""
    stop = asyncio.ensure_future(deps.manager.stop(project_id, session_id))
    cancelled = False
    while not stop.done():
        try:
            await asyncio.shield(stop)
        except asyncio.CancelledError:
            cancelled = True
        except Exception as exc:  # noqa: BLE001 — the failure that led here is what surfaces
            logger.warning(
                "bench session not closed after a failed open: project=%s session=%s error=%s",
                project_id,
                session_id,
                type(exc).__name__,
            )
    return cancelled


async def planned_restart(
    deps: BenchDeps, db: AsyncSession, actor: BenchActor, body: BenchSessionIn
) -> RestartPlan:
    """What `open_bench_session` would restart for this body, with nothing opened and nothing
    widened: the same planning, so it raises what the open would raise before it opens (a
    hidden or foreign subject `404`, `subject_split`, the 64-part cap) and, like the open,
    ends the project's dead sessions first. A start that would attach restarts nothing."""
    opening = await _subject_for(deps, db, actor, body)
    plan = await _attach_plan(deps, actor, opening, body.config.provider)
    if plan.attach_to is not None:
        return RestartPlan(refs=(), subject_name=opening.subject.name)
    asked = await restarting(opening.runner or deps.local, _refs_to_ask(opening, plan.open_refs))
    return RestartPlan(refs=(*asked, *opening.unasked), subject_name=opening.subject.name)


async def visible_sessions(
    deps: BenchDeps,
    db: AsyncSession,
    project_id: UUID,
    viewer_id: UUID,
    *,
    status: Literal["active", "ended"] | None = None,
    mode: Literal["sim", "real"] | None = None,
) -> list[BenchSessionOut]:
    """The project's sessions the viewer may see (§6), presented for them (§7): not a session of
    hardware another member keeps out of the graph, nor another member's raw device session."""
    manager, shown = deps.manager, []
    for record in manager.list(project_id, status=status, mode=mode):
        try:
            owner = manager.owner_of(project_id, record.id)
        except SessionNotFoundError:  # it left the ended ring while this list was read
            continue
        if not await session_hidden(db, project_id, viewer_id, record, owner):
            shown.append(await _presented(deps, db, project_id, record, viewer_id, owner))
    return shown


async def visible_session(
    deps: BenchDeps, db: AsyncSession, project_id: UUID, viewer_id: UUID, session_id: UUID
) -> BenchSessionOut:
    """One session, presented for the viewer; `404 not_found` for an unknown one and for one
    the viewer may not see, which are the same answer."""
    try:
        record = deps.manager.get(project_id, session_id)
        owner = deps.manager.owner_of(project_id, session_id)
    except SessionNotFoundError as exc:
        raise APIError(404, "not_found", SESSION_NOT_FOUND) from exc
    if await session_hidden(db, project_id, viewer_id, record, owner):
        raise APIError(404, "not_found", SESSION_NOT_FOUND)
    return await _presented(deps, db, project_id, record, viewer_id, owner)


async def close_bench_session(
    deps: BenchDeps, db: AsyncSession, actor: BenchActor, session_id: UUID
) -> BenchSessionOut:
    """Stop one session `actor` may see (idempotent) and emit `bench.session_stopped` when THIS
    call's stop ended it: one already ended, or ended by a concurrent stop, is answered as it is
    with no second event. `409 session_starting` while it starts; `404` when hidden from `actor`."""
    key = (actor.project_id, session_id)
    await visible_session(deps, db, actor.project_id, actor.user.id, session_id)
    try:  # of concurrent stops one ends the session (a waiter decides again after its wait)
        async with close_claim(db, key, lambda: deps.manager.get(*key).status == "ended") as ends:
            if ends:  # M2-03: a routine recording it stops first (ends `stopped`), no lock held
                await stop_session_routines(deps.captures, *key, db)
            record = await deps.manager.stop(*key)
        owner = deps.manager.owner_of(*key)
    except SessionNotFoundError as exc:
        raise APIError(404, "not_found", SESSION_NOT_FOUND) from exc
    except SessionStillStartingError as exc:
        raise APIError(409, "session_starting", "Session is still starting") from exc
    if ends:
        _emit_session(db, actor, "bench.session_stopped", record)
    return await _presented(deps, db, actor.project_id, record, actor.user.id, owner)
