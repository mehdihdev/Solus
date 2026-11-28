/**
 * The camera host (SOLUSDEV-330 P5, live-bench.md §6 "Camera" and §11a; review ruling D1.1):
 * mounted once by the app shell (`ShellCameraHost`, P5B-08), outside the screen switch, it runs
 * ONE capture per camera part on the bench, keyed by the part. Whatever unmounts or regroups a
 * camera window (a session view, Replay, one camera becoming two) leaves the capture running; a
 * camera part that leaves the bench unmounts its runner. Off the Live Bench page only the kept
 * parts run (`keptAway`, decision 32): every other runner unmounts (link 1000, the part rests);
 * a kept one that ended stays mounted and inert, so its window says so on return. Unmounting
 * the host stops them all. Each runner sits in its own silent error boundary, and publishes its
 * stream and the session it streams on into the per-part
 * registry (`cameraStreamStore`); the windows only display it. The person's pick lives here: kept
 * per person, project and part under their email's key, else held in memory by the runner.
 * While the session list is unknown each runner keeps its last known session: only a list that
 * was read, a start's own answer naming the part, or the part leaving the bench, moves it
 * (rulings C3.1, E2.1). The host draws nothing.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useState, type JSX } from 'react'
import type { BenchPart } from '../benchScreen.types'
import { CameraHostBoundary } from './CameraHostBoundary'
import { pickKey, selectCameraPick, useCameraPickStore, type CameraPick } from './cameraPicks'
import { useCameraStreamStore, type CameraStreamEntry } from './cameraStreamStore'
import { streamDevice, takenDevices, tiedDevices, type CameraTie } from './cameraTie'
import type { MediaCloseReason } from './mediaSender'
import { useCameraStream } from './useCameraStream'
import { useCameraTies, type CameraTieDeps } from './useCameraTies'

export interface CameraStreamHostProps {
  projectId: string
  /** The parts on the bench: a part whose derived window kind is `camera` gets a capture. */
  parts: readonly BenchPart[]
  /** Part id to the person's own `local_media` session carrying it, from the merged list
   *  (`cameraSessionsOf`: what was read, with this screen's own starts and stops laid over it). */
  cameraSessions: ReadonlyMap<string, string>
  /** The session list itself was read. A part the map names gets that session either way (a
   *  start's own answer is knowledge); a part it does not name gets no session only from a read
   *  list, else keeps its last known one, so a failed read closes nothing (rulings C3.1, E2.1).
   *  The bench screen always hands it; left out, the map is taken as a read list. */
  sessionsRead?: boolean
  /** The signed-in person: the camera pick is theirs. */
  email: string | null
  /** Off the Live Bench page: the only parts that run (decision 32). Absent or null: the page
   *  is shown and every camera part runs. */
  keptAway?: ReadonlySet<string> | null
  /** The bench's visit: a new one clears a runner's caught render error (round 2, R4 ruling 5). */
  visit?: number
  /** How a part's stream closes when its runner goes away (round 2, R4 ruling 6). Absent: a stop. */
  closeReasonOf?: (partId: string) => MediaCloseReason
  /** A part's runner was taken away by its boundary after a render error: told in the commit,
   *  before the runner's stream hook asks `closeReasonOf` (round 3, R6 ruling 6). */
  onFault?: (partId: string) => void
  /** The stream hook (tests inject one). */
  useStream?: typeof useCameraStream
  /** P5C: the ties hook and its deps (tests inject them). */
  useTies?: typeof useCameraTies
  tieDeps?: CameraTieDeps
}

interface RunnerProps {
  projectId: string
  part: BenchPart
  /** The read list's session for the part, null for none; undefined while the list is unknown. */
  sessionId: string | null | undefined
  email: string | null
  closeReasonOf: ((partId: string) => MediaCloseReason) | undefined
  useStream: typeof useCameraStream
  /** P5C: the part's tie, Look again, the runners before this one, and whether others run. */
  tie: CameraTie
  again: () => void
  earlier: readonly string[]
  waits: boolean
  /** The devices other running parts' serial and port ties name in this render, joined. */
  tied: string
  /** Another running part's tie is still being looked up (review r2, finding 2). */
  looking: boolean
}

const CSH_UNTIED: CameraTie = { kind: 'untied' }
/** The longest a runner with no device waits on another part's tie being looked up. */
export const CSH_LOOK_WAIT_MS = 5_000

/** What other parts hold, as the store says, and the devices other parts' ties name in this
 *  very render (`tied`: a tie that changed is taken before it is published). One string, so
 *  another part's stream update re-renders nothing. */
function useCshTaken(partId: string, earlier: readonly string[], tied: string): readonly string[] {
  const stored = useCameraStreamStore((state) =>
    takenDevices(state.entries, partId, earlier).join('\n')
  )
  const key = [...new Set([stored, tied].join('\n').split('\n'))]
    .filter((id) => id !== '')
    .sort()
    .join('\n')
  return useMemo(() => (key === '' ? [] : key.split('\n')), [key])
}

/** With other runners, a runner decides its device only after its first commit (what the
 *  others hold is published then) and once every earlier runner has decided (published a
 *  `deviceId`); until then it opens nothing. A runner that has decided keeps deciding while an
 *  earlier one (back on the page) is pending: a kept camera is never closed by a return
 *  (decision 32). So no part opens a camera another keeps, not even for one commit; a runner
 *  that never published (a caught fault) holds nothing. */
function useCshDecided(
  partId: string,
  waits: boolean,
  earlier: readonly string[],
  looking: boolean
): boolean {
  // Its first commit is when its own entry is published (its layout effect, after the earlier
  // runners' own): read from the store, not set by an effect.
  const committed = useCameraStreamStore((state) => partId in state.entries)
  const settled = !waits || committed
  const lookWait = useCshLookWait(looking)
  const pending = useCameraStreamStore((state) => {
    const own = state.entries[partId]?.deviceId
    // review r2 (finding 2): no device yet, so no pick opens a camera a tie may yet claim
    if (lookWait && typeof own !== 'string') return true
    return (
      own === undefined &&
      earlier.some((id) => id in state.entries && state.entries[id].deviceId === undefined)
    )
  })
  return settled && !pending
}

/** Another running part's tie is being looked up: true until it answers or `CSH_LOOK_WAIT_MS`
 *  passed (a main process that never answers does not keep a pick shut for good). */
function useCshLookWait(looking: boolean): boolean {
  const [expired, setExpired] = useState(false)
  if (!looking && expired) setExpired(false)
  useEffect(() => {
    if (!looking) return undefined
    const timer = setTimeout(() => setExpired(true), CSH_LOOK_WAIT_MS)
    return () => clearTimeout(timer)
  }, [looking])
  return looking && !expired
}

type CshPick = Pick<CameraStreamEntry, 'pick' | 'choose' | 'forget'>

/** The person's camera for the part: stored under their email's key, else held in memory. */
function useCshPick(email: string | null, projectId: string, partId: string): CshPick {
  const key = email === null ? null : pickKey(email, projectId, partId)
  const stored = useCameraPickStore((state) => selectCameraPick(state, key))
  const [held, setHeld] = useState<CameraPick | null>(null)
  const choose = useCallback(
    (pick: CameraPick) =>
      key === null ? setHeld(pick) : useCameraPickStore.getState().setPick(key, pick),
    [key]
  )
  const forget = useCallback(
    () => (key === null ? setHeld(null) : useCameraPickStore.getState().clearPick(key)),
    [key]
  )
  return { pick: key === null ? held : stored, choose, forget }
}

/** The part's session as the last list that was read said; an unknown list changes nothing. */
function useCshKnownSession(sessionId: string | null | undefined): string | null {
  const [known, setKnown] = useState<string | null>(null)
  if (sessionId !== undefined && sessionId !== known) setKnown(sessionId)
  return sessionId === undefined ? known : sessionId
}

/** One camera part's capture, published under its part id; it leaves with the runner. */
function CameraStreamRunner(props: RunnerProps): null {
  const { projectId, part, sessionId, email, closeReasonOf, useStream, tie, again } = props
  const { partId } = part
  const { pick, choose, forget } = useCshPick(email, projectId, partId)
  const known = useCshKnownSession(sessionId)
  const taken = useCshTaken(partId, props.earlier, props.tied)
  const decided = useCshDecided(partId, props.waits, props.earlier, props.looking)
  const deviceId = decided ? streamDevice(tie, pick, new Set(taken)) : undefined
  const stream = useStream({
    projectId,
    sessionId: known,
    part: part.view,
    deviceId: deviceId ?? null,
    stopReason: () => closeReasonOf?.(partId) ?? 'stopped'
  })
  const heardRecordOn = stream.heardRecordOn === true
  // Before paint: a window drawn beside its runner reads the entry in the same frame.
  useLayoutEffect(() => {
    const ties = { tie, again, deviceId, taken } // deviceId absent: not decided yet
    const entry = { stream, pick, choose, forget, sessionId: known, heardRecordOn, ...ties }
    useCameraStreamStore.getState().publish(partId, entry)
  }, [partId, stream, pick, choose, forget, known, heardRecordOn, tie, again, deviceId, taken])
  useLayoutEffect(() => () => useCameraStreamStore.getState().remove(partId), [partId])
  return null
}

/** The part's session as the host knows it: null for none only when the list was read. */
function cshSessionOf(
  partId: string,
  cameraSessions: ReadonlyMap<string, string>,
  sessionsRead: boolean
): string | null | undefined {
  const named = cameraSessions.get(partId)
  if (named !== undefined) return named
  return sessionsRead ? null : undefined
}

export function CameraStreamHost(props: CameraStreamHostProps): JSX.Element {
  const { projectId, parts, cameraSessions, sessionsRead = true, email, keptAway } = props
  const useStream = props.useStream ?? useCameraStream
  const useTies = props.useTies ?? useCameraTies
  const runs = (part: BenchPart): boolean =>
    part.kind === 'camera' && (keptAway == null || keptAway.has(part.partId))
  const running = parts.filter(runs)
  // Read only while the page is shown (decision 32: off it the last ties hold).
  const { ties, again } = useTies(running, keptAway == null, props.tieDeps)
  const ids = running.map((part) => part.partId)
  return (
    <>
      {running.map((part, k) => (
        // One camera's render error stops that camera only (round 1, R2 ruling 3), until the
        // bench's next visit (round 2, R4 ruling 5), and closes it as a fault (round 3, R6.6).
        <CameraHostBoundary
          key={part.partId}
          resetKey={props.visit ?? 0}
          onCaught={() => props.onFault?.(part.partId)}
        >
          <CameraStreamRunner
            projectId={projectId}
            part={part}
            sessionId={cshSessionOf(part.partId, cameraSessions, sessionsRead)}
            email={email}
            closeReasonOf={props.closeReasonOf}
            useStream={useStream}
            tie={ties.get(part.partId) ?? CSH_UNTIED}
            again={again}
            earlier={ids.slice(0, k)}
            waits={running.length > 1}
            tied={tiedDevices(ties, part.partId).join('\n')}
            looking={ids.some((id) => id !== part.partId && ties.get(id)?.kind === 'looking')}
          />
        </CameraHostBoundary>
      ))}
    </>
  )
}
