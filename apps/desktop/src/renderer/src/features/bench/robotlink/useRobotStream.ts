/**
 * A window's robot computer stream (P10, spec 1.10, 1.13 R5, 1.19): the part's live row of a robot
 * session (never `local_media`: this computer's camera stays P5's), its R5 socket and a decoder of
 * the row's own codec (video) or a `ScanSource` (lidar), closed on every end path (unmount, the
 * stream's end, a codec change, an error). A socket the server closed for an expired token opens
 * again once a fresher token is held. A null `projectId` opens nothing. Names are text only.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useAuthStore } from '../../../store/authStore'
import { BENCH_COPY } from '../benchCopy.constants'
import type { SessionLink, SessionStream } from '../benchScreen.types'
import type { BenchLinkRow } from '../data/benchLinkRows'
import { useBenchSessionListStore } from '../data/benchSessionListStore'
import type { LidarScan, ScanSource } from '../windows/lidarScan'
import { browserLiveVideoDeps, createLiveVideo, type LiveDrawContext } from './liveVideo'
import type { LiveVideo, LiveVideoDeps, LiveVideoStats } from './liveVideo'
import { ROBOT_LINK_COPY } from './robotLinkCopy.constants'
import { browserRobotStreamDeps, openRobotStream, robotStreamOf } from './robotStreamSocket'
import { ROBOT_RECONNECT_MS } from './robotStreamSocket'
import type { RobotStreamDeps, RobotStreamFound, RobotStreamPhase } from './robotStreamSocket'
import type { RobotStreamSocket, RobotStreamWant } from './robotStreamSocket'

export interface RobotHookDeps {
  socket: RobotStreamDeps
  video: LiveVideoDeps
  drawContext: (canvas: HTMLCanvasElement) => LiveDrawContext | null
}
export type RobotStreamInput = { projectId: string | null; partId: string; want: RobotStreamWant }
export interface RobotStreamView extends RobotStreamFound {
  phase: RobotStreamPhase | null
  video: LiveVideoStats | null
  canvasRef: (canvas: HTMLCanvasElement | null) => void
  scans: ScanSource
}
type RshState = {
  key: string | null
  /** The renewal of the opening that reported it (`useRshRenew`). */
  renewal: number
  phase: RobotStreamPhase | null
  video: LiveVideoStats | null
}
const RSH_NONE: RshState = { key: null, renewal: 0, phase: null, video: null }
type RshShown = Partial<LiveVideoStats>
const RSH_VIDEO_ENDED: ReadonlySet<string> = new Set(['unsupported', 'failed'])
const RSH_SOCKET_ENDED: ReadonlySet<RobotStreamPhase> = new Set(['closed', 'failed', 'full'])

/** The computer's name from its brain's own `ssh:` link row, else the part's link. */
export function robotComputerName(
  links: readonly BenchLinkRow[] | undefined,
  brainId: string | null,
  partLink: SessionLink | null
): string {
  const own = (links ?? []).find(
    (r) => r.link.brain_id === brainId && r.link.device_ref?.startsWith('ssh:')
  )
  const link = (brainId === null ? undefined : own?.link) ?? partLink
  return link ? (link.label ?? link.device_ref ?? link.source) : ''
}

/** `{fps} fps · {w} x {h} · {encoder} on {computer}`, the decoder's figures first. */
export function robotCameraFooter(s: SessionStream, v: RshShown, computer: string): string {
  const encoder = s.facts?.encoder ?? null
  if (encoder === null) return ROBOT_LINK_COPY.camera.noEncoder(computer)
  const [fps, width, height] = [v.fps ?? s.fps, v.width ?? s.width, v.height ?? s.height]
  if (fps === null || width === null || height === null)
    return BENCH_COPY.camera.footer(fps, width, height, null)
  const word = ROBOT_LINK_COPY.topology.encoder[encoder]
  return ROBOT_LINK_COPY.camera.footer(fps, width, height, word, computer)
}

/** Numbers only: the robot video row names no encoder, or (no row) the computer's link none. */
export function robotNoEncoderLine(
  link: SessionLink | null,
  s: SessionStream | null,
  pc: string
): string | null {
  const linkNone = Boolean(link?.brain_id) && link?.facts?.encoders.length === 0
  const none = s === null ? linkNone : !s.facts?.encoder
  return none ? ROBOT_LINK_COPY.camera.noEncoder(pc) : null
}

function rshScanHub(stream: string | null): RshHub {
  let listeners: readonly ((scan: LidarScan) => void)[] = []
  const subscribe = (listener: (scan: LidarScan) => void): (() => void) => {
    listeners = [...listeners, listener]
    return () => void (listeners = listeners.filter((l) => l !== listener))
  }
  return { stream, subscribe, emit: (scan) => listeners.forEach((listener) => listener(scan)) }
}

export const browserRobotHookDeps = (): RobotHookDeps => ({
  socket: browserRobotStreamDeps(),
  video: browserLiveVideoDeps(),
  drawContext: (canvas) => {
    const context = canvas.getContext('2d')
    const draw: LiveDrawContext['drawImage'] = (frame, x, y, w, h) =>
      context?.drawImage(frame as unknown as CanvasImageSource, x, y, w, h)
    return context === null ? null : { canvas, drawImage: draw }
  }
})

type RshRenew = { renewal: number; expired: (fresher: boolean) => void; drop: () => void }
type RshWait = { waiting: boolean; cancel: (() => void) | null }
const RSH_IDLE: RshWait = { waiting: false, cancel: null }

/**
 * After the server closed for an expired token: one reopen (`renewal` moves on) after the
 * reconnect wait, once a token other than the one that expired is held, at once or at the next
 * refresh. Never for a policy close, never signed out; `drop` cancels a waiting one.
 */
function useRshRenew(target: { current: RshTarget }): RshRenew {
  const token = useAuthStore((state) => state.accessToken)
  const [renewal, setRenewal] = useState(0)
  const wait = useRef<RshWait>(RSH_IDLE)
  const tools = useMemo(() => {
    const schedule = (): void => {
      if (wait.current.cancel !== null) return
      const { setTimer } = (target.current.deps ?? browserRobotHookDeps()).socket
      const cancel = setTimer(() => {
        wait.current = RSH_IDLE
        setRenewal((n) => n + 1)
      }, ROBOT_RECONNECT_MS)
      wait.current = { waiting: false, cancel }
    }
    const expired = (fresher: boolean): void =>
      fresher ? schedule() : void (wait.current = { ...wait.current, waiting: true })
    const drop = (): void => (wait.current.cancel?.(), void (wait.current = RSH_IDLE))
    return { schedule, expired, drop }
  }, [target])
  useEffect(() => {
    if (token !== null && wait.current.waiting) tools.schedule()
  }, [token, tools])
  return { renewal, expired: tools.expired, drop: tools.drop }
}

/** Opens the found stream's socket (and decoder) until `key` changes, a renewal opens it again
 *  (an expired token), or the window unmounts. */
function useRshLink(
  key: string | null,
  targetRef: { current: RshTarget },
  scans: RshHub
): { state: RshState | null; canvasRef: (element: HTMLCanvasElement | null) => void } {
  const [state, setState] = useState<RshState>(RSH_NONE)
  const videoRef = useRef<LiveVideo | null>(null)
  const canvas = useRef<HTMLCanvasElement | null>(null)
  const { renewal, expired, drop } = useRshRenew(targetRef)
  useEffect(() => {
    const { found, projectId, deps = browserRobotHookDeps() } = targetRef.current
    if (key === null || found === null || projectId === null) return
    // What this opening (`key`, `renewal`) reports: a report of an earlier one is never shown.
    const note = (patch: Partial<RshState>): void =>
      setState((last) => ({
        ...(last.key === key && last.renewal === renewal ? last : { ...RSH_NONE, key, renewal }),
        ...patch
      }))
    let socket: RobotStreamSocket | null = null
    const { kind, codec, stream_id: streamId } = found.stream
    const video =
      kind !== 'video'
        ? null
        : createLiveVideo(deps.video, codec, (stats) => {
            note({ video: stats })
            if (RSH_VIDEO_ENDED.has(stats.phase)) socket?.close()
          })
    videoRef.current = video
    if (video && canvas.current) video.attach(deps.drawContext(canvas.current))
    socket = openRobotStream(
      deps.socket,
      { projectId, sessionId: found.sessionId, streamId, kind },
      {
        unit: (unit) => video?.push(unit),
        gap: () => video?.gap(),
        scan: (scan) => scans.emit(scan),
        phase: (phase) => (note({ phase }), RSH_SOCKET_ENDED.has(phase) && video?.close()),
        expired
      }
    )
    if (video && RSH_VIDEO_ENDED.has(video.stats().phase)) socket.close()
    // Forgotten last, after the closes' own reports: the next opening starts from nothing.
    return () => {
      drop()
      socket?.close()
      video?.close()
      videoRef.current = null
      setState(RSH_NONE)
    }
  }, [key, scans, targetRef, renewal, expired, drop])
  const canvasRef = useCallback(
    (element: HTMLCanvasElement | null) => {
      canvas.current = element
      const deps = targetRef.current.deps ?? browserRobotHookDeps()
      videoRef.current?.attach(element ? deps.drawContext(element) : null)
    },
    [targetRef]
  )
  return { state: state.key === key && state.renewal === renewal ? state : null, canvasRef }
}
type RshHub = ScanSource & { readonly stream: string | null; emit: (scan: LidarScan) => void }
type RshTarget = { found: RobotStreamFound | null; projectId: string | null; deps?: RobotHookDeps }

export function useRobotStream(
  input: RobotStreamInput,
  deps?: RobotHookDeps
): RobotStreamView | null {
  const { projectId, partId, want } = input
  const kept = useBenchSessionListStore((state) => state.kept)
  const found = useMemo(
    () =>
      kept && projectId !== null && kept.scope.projectId === projectId
        ? robotStreamOf(kept.sessions, partId, want)
        : null,
    [kept, projectId, partId, want]
  )
  const key =
    found && `${projectId}|${found.sessionId}|${found.stream.stream_id}|${found.stream.codec}`
  const target = useRef<RshTarget>({ found, projectId, deps })
  useLayoutEffect(() => {
    target.current = { found, projectId, deps }
  })
  const scans = useMemo(() => rshScanHub(key), [key])
  const { state, canvasRef } = useRshLink(key, target, scans)
  if (found === null) return null
  return { ...found, phase: state?.phase ?? null, video: state?.video ?? null, canvasRef, scans }
}
