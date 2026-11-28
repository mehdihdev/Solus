/**
 * Starting and stopping the connection behind a bench item (live-bench.md §7 to §9;
 * bench-sessions.md §2, §4, §5). Adding hardware starts its session unless a visible session
 * whose connection is open already carries it; taking the last part a session of the person's own carries off the
 * bench stops that session. A restart is never consented to here: the caller asks the person.
 */
import { ApiError } from '../../../lib/api/envelope.types'
import {
  createBenchSession,
  stopBenchSession,
  type BenchSession,
  type CreateBenchSessionInput
} from '../../../lib/api/resources'
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchItem, PartView } from '../benchScreen.types'
import { deriveWindowKind } from '../layout/benchWindowKind'
import { robotStreamedCamera } from '../media/cameraTie'
import { withinCodePoints } from './benchText'

/** The most refusal rows read from one answer: a start opens a handful of boards at most. */
const MAX_REFUSAL_ROWS = 16
const MAX_REF_CHARS = 512
/** The server's own bound on a program name (`device_busy._PROGRAM_MAX_CHARS`). */
const MAX_PROGRAM_CHARS = 64
/** A busy sentence: a 64-character program and the server's fixed words fit well inside. */
const MAX_BUSY_SENTENCE_CHARS = 160
/** The person's camera session on this computer (bench-sessions.md §15). */
const CAMERA_PROVIDER = 'local_media'
/** Cameras one camera session starts with: one root's (the server's `MAX_SESSION_STREAMS`). */
const MAX_CAMERAS_A_START = 8

/** A board something else holds; `holder` is named only when it is the caller's own. `program`:
 *  the program outside Solus the server names as holding the port, else null. */
export interface BenchBusyDevice {
  device_ref: string
  holder: string | null
  program: string | null
}

/** The session that was opened or attached to; null when nothing had to start. `camera`: the
 *  camera session started beside a hardware session (then `session` is the hardware one).
 *  `cameraRefused`: the server's text for a camera start it refused beside a hardware plan
 *  (`session` is then the hardware one, or null), and `cameraRefusedCode` the refusal's code when
 *  the server coded it. `camera` and `cameraRefused` are never both set. */
export interface BenchStarted {
  session: BenchSession | null
  camera?: BenchSession
  cameraRefused?: string
  cameraRefusedCode?: string
}

export type BenchStart =
  | BenchStarted
  /** The boards a start would restart: ask, then call again with `allowRestart`. */
  | { restart: string[] }
  /** `message`: the server's sentence (fixed text it builds), null when past its bound. */
  | { busy: BenchBusyDevice[]; message: string | null }

export interface BenchStopResult {
  stopped: string[]
  failed: string[]
}

type RealConfig = Extract<CreateBenchSessionInput, { mode: 'real' }>['config']

const unique = (ids: readonly string[]): string[] => [...new Set(ids)]

/** Every part a session carries: what resolved, what was picked, else its whole root. */
export function sessionCarries(session: BenchSession, views: readonly PartView[]): string[] {
  const picked = session.subject?.part_ids ?? []
  const rootId = session.subject?.root_id ?? null
  const whole =
    rootId !== null && picked.length === 0
      ? views.filter((view) => view.root_id === rootId).map((view) => view.entity_id)
      : []
  return unique([...(session.part_ids ?? []), ...picked, ...whole])
}

/**
 * This session's connection is open: it is starting, or it is active with a link that is not
 * down. An active session whose link reads `disconnected` is dead (its pump has finished); the
 * server ends it at the next start (bench-sessions.md §4).
 */
export function connectionOpen(session: BenchSession): boolean {
  if (session.status === 'starting') return true
  return session.status === 'active' && session.link !== 'disconnected'
}

/** The parts one item puts on the bench; an id the item states needs no part view. */
function partsOfItem(
  item: BenchItem,
  views: readonly PartView[],
  sessions: readonly BenchSession[]
): string[] {
  if (item.kind === 'part') return [item.id]
  if (item.kind === 'session')
    return sessions.find((session) => session.id === item.id)?.part_ids ?? []
  if (item.kind !== 'robot') return []
  if (item.part_ids) return item.part_ids
  return views.filter((view) => view.root_id === item.id).map((view) => view.entity_id)
}

/** Every part the items put on the bench, each once. */
export function partsOnBench(
  items: readonly BenchItem[],
  views: readonly PartView[],
  sessions: readonly BenchSession[]
): string[] {
  return unique(items.flatMap((item) => partsOfItem(item, views, sessions)))
}

interface StartPlan {
  partIds: string[]
  config: RealConfig
}

/** What an item starts: its hardware session and its camera session, each when it needs one. */
interface ItemPlans {
  hardware: StartPlan | null
  cameras: StartPlan | null
}

const NO_PLANS: ItemPlans = { hardware: null, cameras: null }

const partsPlan = (ids: string[]): StartPlan | null =>
  ids.length === 0 ? null : { partIds: ids, config: { provider: 'parts', part_ids: ids } }

const camerasPlan = (ids: string[]): StartPlan | null =>
  ids.length === 0 ? null : { partIds: ids, config: { provider: CAMERA_PROVIDER, part_ids: ids } }

/** The ids of the parts that are this computer's cameras (`deriveWindowKind`; a camera its robot
 *  streams, a robot computer's, starts with its robot), and of the others. */
function splitCameras(ids: readonly string[], views: readonly PartView[]): [string[], string[]] {
  const here = (v: PartView): boolean =>
    deriveWindowKind(v.channels) === 'camera' && !robotStreamedCamera(v)
  const cameras = new Set(views.filter(here).map((v) => v.entity_id))
  return [ids.filter((id) => !cameras.has(id)), ids.filter((id) => cameras.has(id))]
}

/** A whole robot posts its hardware body as before, unless every part it has is a camera. */
function wholeRobotPlans(rootId: string, views: readonly PartView[]): ItemPlans {
  const own = views.filter((view) => view.root_id === rootId).map((view) => view.entity_id)
  const [others, cameras] = splitCameras(own, views)
  const robot: StartPlan = {
    partIds: others,
    config: { provider: 'robot', robot_entity_id: rootId }
  }
  const hardware = others.length > 0 || own.length === 0 ? robot : null
  return { hardware, cameras: camerasPlan(cameras) }
}

/** The parts an item puts on the bench and the configs that start them. A camera is on no
 *  brain, so it never joins a hardware body: it starts the person's camera session. */
function plansOf(item: BenchItem, views: readonly PartView[]): ItemPlans {
  if (item.kind !== 'part' && item.kind !== 'robot') return NO_PLANS
  const picked = item.kind === 'part' ? [item.id] : item.part_ids
  if (picked === undefined) return wholeRobotPlans(item.id, views)
  const [others, cameras] = splitCameras(picked, views)
  return { hardware: partsPlan(others), cameras: camerasPlan(cameras) }
}

/** A camera session is the person's own: a teammate's or a robot's never sends this camera. */
const ownCameraSession = (session: BenchSession): boolean =>
  session.mine === true && session.provider === CAMERA_PROVIDER

function alreadyCarried(
  plan: StartPlan,
  sessions: readonly BenchSession[],
  views: readonly PartView[]
): boolean {
  if (plan.partIds.length === 0) return false
  const counted =
    plan.config.provider === CAMERA_PROVIDER ? sessions.filter(ownCameraSession) : sessions
  // A dead session carries nothing: the start is posted, and the server ends the dead one.
  const carried = new Set(
    counted.filter(connectionOpen).flatMap((session) => sessionCarries(session, views))
  )
  return plan.partIds.every((id) => carried.has(id))
}

function refusalRows(error: ApiError): Record<string, unknown>[] {
  return (error.details ?? [])
    .slice(0, MAX_REFUSAL_ROWS)
    .filter(
      (row): row is Record<string, unknown> =>
        typeof row === 'object' && row !== null && !Array.isArray(row)
    )
    .filter((row) => withinCodePoints(row.device_ref, MAX_REF_CHARS, 0))
}

/** The two refusals the bench answers itself; every other error is the caller's to show. */
function refused(error: unknown): BenchStart | null {
  if (!(error instanceof ApiError) || error.status !== 409) return null
  const rows = refusalRows(error)
  if (error.code === 'restart_required')
    return { restart: unique(rows.map((row) => row.device_ref as string)) }
  if (error.code !== 'device_busy') return null
  return {
    busy: rows.map((row) => ({
      device_ref: row.device_ref as string,
      holder: typeof row.holder === 'string' ? row.holder : null,
      program: withinCodePoints(row.program, MAX_PROGRAM_CHARS) ? row.program : null
    })),
    message: withinCodePoints(error.message, MAX_BUSY_SENTENCE_CHARS) ? error.message : null
  }
}

interface StartContext {
  parts: readonly PartView[]
  sessions: readonly BenchSession[]
}

/** Post one plan unless an open session already carries it; null when nothing had to start. */
async function postPlan(
  projectId: string,
  plan: StartPlan | null,
  context: StartContext,
  allowRestart: boolean
): Promise<BenchSession | null> {
  if (plan === null || alreadyCarried(plan, context.sessions, context.parts)) return null
  const consent = allowRestart ? { allow_restart: true } : {}
  return createBenchSession(projectId, { mode: 'real', config: plan.config, ...consent })
}

/** The hardware start: restart and busy are answered, every other refusal is thrown. */
async function startHardware(
  projectId: string,
  plan: StartPlan | null,
  context: StartContext,
  allowRestart: boolean
): Promise<BenchStart> {
  try {
    return { session: await postPlan(projectId, plan, context, allowRestart) }
  } catch (error) {
    const answer = refused(error)
    if (answer === null) throw error
    return answer
  }
}

const messageOf = (error: unknown): string =>
  error instanceof Error ? error.message : String(error)

type CameraRefused = { cameraRefused: string; cameraRefusedCode?: string }
type CameraStart = { camera: BenchSession | null } | CameraRefused

/** A refusal's text and, when the server coded it, its code (the bench maps it to its line). */
const cameraRefusal = (error: unknown): CameraRefused =>
  error instanceof ApiError && error.code !== ''
    ? { cameraRefused: messageOf(error), cameraRefusedCode: error.code }
    : { cameraRefused: messageOf(error) }

/**
 * The camera start: never a restart (no `allow_restart`) and never read as restart or busy. Its
 * refusal is answered as text when the item has a hardware plan, and thrown when it has none.
 */
async function startCameras(
  projectId: string,
  plans: ItemPlans,
  context: StartContext
): Promise<CameraStart> {
  try {
    return { camera: await postPlan(projectId, plans.cameras, context, false) }
  } catch (error) {
    if (plans.hardware === null) throw error
    return cameraRefusal(error)
  }
}

/**
 * Start what an item needs. `parts` are the part views of the bench's one read. Resolves to the
 * session, to `{ restart }` (never retried here) or to `{ busy }`; any other refusal of the
 * hardware start is thrown. The hardware session starts first; the camera session (never a
 * restart) only once it did. A camera refusal never undoes the hardware side: with a hardware
 * plan (started now or already carried) it resolves to `{ session, cameraRefused }`; an item with
 * no hardware plan (cameras alone) throws it. More cameras of one root than one camera session
 * takes are refused before anything is posted.
 */
export async function startBenchItem(
  projectId: string,
  item: BenchItem,
  parts: readonly PartView[],
  sessions: readonly BenchSession[],
  allowRestart = false
): Promise<BenchStart> {
  const plans = plansOf(item, parts)
  if ((plans.cameras?.partIds.length ?? 0) > MAX_CAMERAS_A_START)
    throw new Error(BENCH_COPY.menu.tooManyCameras(MAX_CAMERAS_A_START))
  const context = { parts, sessions }
  const hardware = await startHardware(projectId, plans.hardware, context, allowRestart)
  if (!('session' in hardware)) return hardware
  const camera = await startCameras(projectId, plans, context)
  if ('cameraRefused' in camera) return { session: hardware.session, ...camera }
  if (hardware.session === null || camera.camera === null)
    return { session: hardware.session ?? camera.camera }
  return { session: hardware.session, camera: camera.camera }
}

/**
 * The person's own sessions that taking `removedPartIds` off leaves with nothing on the bench: a
 * session that carried at least one removed part and carries none that remains. A teammate's
 * session, an ended one and one that never carried anything on the bench are never returned.
 */
export function stopOwnSessions(
  sessions: readonly BenchSession[] | null,
  views: readonly PartView[],
  removedPartIds: readonly string[],
  remainingPartIds: readonly string[]
): BenchSession[] {
  const removed = new Set(removedPartIds)
  const remaining = new Set(remainingPartIds)
  return (sessions ?? []).filter((session) => {
    if (session.mine !== true || session.status === 'ended') return false
    const carried = sessionCarries(session, views)
    return carried.some((id) => removed.has(id)) && !carried.some((id) => remaining.has(id))
  })
}

/** Stop each session in turn; a stop that fails does not keep the others running. */
export async function stopSessions(
  projectId: string,
  sessions: readonly BenchSession[]
): Promise<BenchStopResult> {
  const result: BenchStopResult = { stopped: [], failed: [] }
  for (const session of sessions) {
    const ended = await stopBenchSession(projectId, session.id).then(
      () => true,
      () => false
    )
    ;(ended ? result.stopped : result.failed).push(session.id)
  }
  return result
}
