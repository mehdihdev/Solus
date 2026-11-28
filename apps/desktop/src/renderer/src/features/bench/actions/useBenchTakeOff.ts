/**
 * Taking things off the bench (live-bench.md §9). A part or an item of any kind leaves the window
 * model, and each session of the person's own that then carries nothing left on the bench is
 * stopped: never a teammate's, never one that carried nothing on the bench. A `session` item is no
 * exception: its own session, ended or not, and any other own session only it kept on the bench
 * (a replay of its parts, the person's own hardware) are stopped alike. A connection that is being recorded is
 * asked about first (`confirm`); when it is the recording's last one, the recording is stopped
 * before the session. A recorded camera is asked about too, even while its session goes on: its
 * capture stops with its part, and so does its video. An emptied bench starts its finding tags
 * afresh.
 */
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { stopBenchSession, type BenchSession } from '../../../lib/api/resources'
import type { BenchItem, BenchLayoutV1, PartView } from '../benchScreen.types'
import { partsOnBench, stopOwnSessions } from '../data/benchSessionStart'
import { cameraSessionsOf } from '../data/benchStreams'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import { benchLabel } from '../layout/benchBoardModel'
import { useBenchLayoutStore } from '../layout/benchLayoutStore'
import { cameraStreamRecording } from '../media/cameraHostStore'
import { stopRun, type RunSummary } from '../runs/runsApi'
import { benchOpenFor } from './useBenchAdd'

export interface BenchTakeOffArgs {
  projectId: string | null
  /** The screen's one part-views read. */
  views: readonly PartView[]
  /** The sessions the screen sees (null while unknown). */
  sessions: readonly BenchSession[] | null
  refetchViews: () => void
  /** The twin read's CAD node names: a `cad` item's name in the confirm. */
  cadNames?: ReadonlyMap<string, string>
  /** A take-off stopped a recording: its final summary (the recording hook's `noteStopped`). */
  onRunStopped?: (run: RunSummary) => void
  /** A take-off stopped this session: the session overlay's note, so it no longer counts. */
  onSessionStopped?: (sessionId: string) => void
}

/** What leaves: a whole item of the window model, or one part. */
export type TakeOffTarget = { item: BenchItem } | { partId: string }

export interface TakeOffPlan {
  /** The parts that leave the bench, and those that stay. */
  removed: string[]
  remaining: string[]
  /** The person's own sessions left with nothing on the bench. */
  stop: BenchSession[]
  /** A session to stop is being recorded: the person is asked first. */
  recorded: boolean
  /** A camera that leaves is recorded by the person's own camera session: its capture stops with
   *  its part, so its video stops even while the session goes on. The person is asked first. */
  cameraRecorded: boolean
  /** The recordings that lose their last connection: each is stopped before its sessions. */
  runIds: string[]
  /** What the confirm names. */
  name: string
}

/** The take-off confirm's facts (`BenchTakeOffConfirm`). */
export interface BenchTakeOffAsk {
  name: string
  /** It is the recording's last connection: the recording stops too. */
  last: boolean
  /** No recorded connection stops, but a recorded camera leaves: only its video stops. */
  video: boolean
}

export interface BenchTakeOff {
  takeOffItem: (item: BenchItem) => Promise<void>
  takeOffPart: (partId: string) => Promise<void>
  /** Set while a recorded connection waits for the person's answer. */
  confirm: BenchTakeOffAsk | null
  confirmTakeOff: () => Promise<void>
  keep: () => void
  /** The first stop that failed, as the server worded it. */
  error: string | null
  dismissError: () => void
}

interface Waiting extends BenchTakeOffAsk {
  target: TakeOffTarget
  scope: string
}

interface ScopedFailure {
  scope: string
  text: string
}

type Items = Pick<BenchLayoutV1, 'items'>

const unique = (ids: readonly string[]): string[] => [...new Set(ids)]

const messageOf = (error: unknown): string =>
  error instanceof Error ? error.message : String(error)

/** What stays once the target has left, as `removeItem` and `removePart` leave the model. */
function partsLeft(
  model: Items,
  target: TakeOffTarget,
  views: readonly PartView[],
  sessions: readonly BenchSession[]
): string[] {
  if ('item' in target) {
    const rest = model.items.filter((item) => item.id !== target.item.id)
    return partsOnBench(rest, views, sessions)
  }
  const before = partsOnBench(model.items, views, sessions)
  // Taking a part off narrows part and robot items; a session item still shows what it resolves.
  const feeds = model.items.filter((item) => item.kind === 'session')
  const held = partsOnBench(feeds, views, sessions).includes(target.partId)
  return held ? before : before.filter((id) => id !== target.partId)
}

/** The recordings whose every live session is among those to stop. */
function runsLosingAll(stop: readonly BenchSession[], sessions: readonly BenchSession[]): string[] {
  const stopping = new Set(stop.map((session) => session.id))
  const runIds = unique(stop.flatMap((session) => session.recording?.run_id ?? []))
  return runIds.filter((runId) =>
    sessions
      .filter((session) => session.status !== 'ended' && session.recording?.run_id === runId)
      .every((session) => stopping.has(session.id))
  )
}

/** Whether a camera part's own stream says it records (the camera host's reader). */
export type StreamRecording = (partId: string) => boolean

const NO_STREAM_RECORDING: StreamRecording = () => false

/** A leaving part is a camera the person's own camera session is recording: the session the
 * camera host sends it on (`cameraSessionsOf`), or the camera's own stream says so. */
function camerasRecorded(
  removed: readonly string[],
  sessions: readonly BenchSession[],
  streamRecording: StreamRecording
): boolean {
  const cameras = cameraSessionsOf(sessions)
  const recording = new Set(sessions.filter((s) => Boolean(s.recording)).map((s) => s.id))
  return removed.some((id) => recording.has(cameras.get(id) ?? '') || streamRecording(id))
}

function targetName(
  target: TakeOffTarget,
  views: readonly PartView[],
  sessions: readonly BenchSession[],
  stop: readonly BenchSession[],
  cadNames?: ReadonlyMap<string, string>
): string {
  const own =
    'item' in target
      ? benchLabel({ items: [target.item] }, views, sessions, cadNames)
      : (views.find((view) => view.entity_id === target.partId)?.name ?? '')
  return own || (stop[0]?.subject?.name ?? stop[0]?.label ?? '')
}

/** What taking the target off does, before anything changes. Pure over the list it is given (the
 *  screen lays its own recording over it) and the stream reader. */
export function planTakeOff(
  model: Items,
  target: TakeOffTarget,
  views: readonly PartView[],
  sessions: readonly BenchSession[],
  streamRecording: StreamRecording = NO_STREAM_RECORDING,
  cadNames?: ReadonlyMap<string, string>
): TakeOffPlan {
  const before = partsOnBench(model.items, views, sessions)
  const remaining = partsLeft(model, target, views, sessions)
  const left = new Set(remaining)
  const removed = before.filter((id) => !left.has(id))
  // every item kind, a `session` item too: each own session left with nothing on the bench
  const stop = stopOwnSessions(sessions, views, removed, remaining)
  return {
    removed,
    remaining,
    stop,
    recorded: stop.some((session) => Boolean(session.recording)),
    cameraRecorded: camerasRecorded(removed, sessions, streamRecording),
    runIds: runsLosingAll(stop, sessions),
    name: targetName(target, views, sessions, stop, cadNames)
  }
}

function removeFromBench(target: TakeOffTarget, views: readonly PartView[]): void {
  const store = useBenchLayoutStore.getState()
  if ('item' in target) store.removeItem(target.item.id)
  else {
    const rootId = views.find((view) => view.entity_id === target.partId)?.root_id ?? null
    const own = views.filter((view) => view.root_id === rootId).map((view) => view.entity_id)
    store.removePart(target.partId, own, rootId)
  }
  const emptied = useBenchLayoutStore.getState().model.items.length === 0
  if (emptied) useBenchFindingFocusStore.getState().resetScope()
}

/** Stop the recordings, then the sessions; one failure does not keep the rest running. */
async function stopConnections(
  projectId: string,
  plan: TakeOffPlan,
  { onRunStopped, onSessionStopped }: Pick<BenchTakeOffArgs, 'onRunStopped' | 'onSessionStopped'>
): Promise<string | null> {
  const failures: string[] = []
  for (const runId of plan.runIds) {
    await stopRun(projectId, runId).then(
      (run) => onRunStopped?.(run),
      (error: unknown) => failures.push(messageOf(error))
    )
  }
  for (const session of plan.stop) {
    await stopBenchSession(projectId, session.id).then(
      () => onSessionStopped?.(session.id),
      (error: unknown) => failures.push(messageOf(error))
    )
  }
  return failures[0] ?? null
}

export function useBenchTakeOff(args: BenchTakeOffArgs): BenchTakeOff {
  const latest = useRef(args)
  useLayoutEffect(() => {
    latest.current = args
  })
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])
  const scope = useBenchLayoutStore((state) => state.scope)
  const [waiting, setWaiting] = useState<Waiting | null>(null)
  const [failure, setFailure] = useState<ScopedFailure | null>(null)
  const asked = waiting !== null && waiting.scope === scope ? waiting : null
  const held = useRef(asked)
  useLayoutEffect(() => {
    held.current = asked
  })

  const takeOff = useCallback(async (target: TakeOffTarget, confirmed: boolean): Promise<void> => {
    const { projectId, views, sessions, refetchViews, cadNames } = latest.current
    const store = useBenchLayoutStore.getState()
    if (projectId === null || store.scope === null) return
    if (!benchOpenFor(store.scope, projectId)) return
    const recordingOf = (partId: string): boolean => cameraStreamRecording(partId)
    const plan = planTakeOff(store.model, target, views, sessions ?? [], recordingOf, cadNames)
    if ((plan.recorded || plan.cameraRecorded) && !confirmed) {
      const last = plan.runIds.length > 0
      const video = !plan.recorded
      setWaiting({ target, scope: store.scope, name: plan.name, last, video })
      return
    }
    setWaiting(null)
    setFailure(null)
    removeFromBench(target, views)
    const failed = await stopConnections(projectId, plan, latest.current)
    refetchViews()
    if (failed !== null && mounted.current) setFailure({ scope: store.scope, text: failed })
  }, [])

  return {
    takeOffItem: useCallback((item: BenchItem) => takeOff({ item }, false), [takeOff]),
    takeOffPart: useCallback((partId: string) => takeOff({ partId }, false), [takeOff]),
    confirm: asked === null ? null : { name: asked.name, last: asked.last, video: asked.video },
    confirmTakeOff: useCallback(async (): Promise<void> => {
      if (held.current !== null) await takeOff(held.current.target, true)
    }, [takeOff]),
    keep: useCallback(() => setWaiting(null), []),
    error: failure !== null && failure.scope === scope ? failure.text : null,
    dismissError: useCallback(() => setFailure(null), [])
  }
}
