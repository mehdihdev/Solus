/**
 * Adding to the bench (live-bench.md §7, §8, Appendix A). The item joins the window model first,
 * then its connection starts. A start that would restart a board is never retried here: the boards
 * are returned for the restart confirm, `confirmRestart()` retries with `allow_restart` and
 * `cancelRestart()` takes the item off again. Any other refusal takes the item off and is returned
 * as text for the header's message slot. Taking back never removes what was on the bench before.
 *
 * A robot "Show on Live Bench" added stays, Not connected, when its start is refused for hardware
 * availability (`device_not_found`, `device_busy` after the busy answer, `source_unavailable`) or
 * its restart confirm is declined; nothing more is said (8.4). `connect(item)` posts its start
 * once more, as any start; a menu add is taken back on any refusal.
 *
 * A robot's start can answer two sessions (its hardware one, then its camera one): each is handed
 * to the screen. A camera start the server refused beside a hardware plan keeps the item on the
 * bench and its text goes to the message slot; a refused start of cameras alone takes it off.
 *
 * An item can leave while its start runs. Each session that start opened is then stopped when
 * nothing it carries is on the bench any more (the take-off could not see it), the other session
 * of the same answer counted as listed; a restart is never asked for an item that is gone; a
 * confirm the person left unanswered counts as "Not now".
 */
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ApiError } from '../../../lib/api/envelope.types'
import { stopBenchSession, type BenchSession } from '../../../lib/api/resources'
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchItem, BenchItemVia, PartView } from '../benchScreen.types'
import {
  partsOnBench,
  sessionCarries,
  startBenchItem,
  stopOwnSessions,
  type BenchBusyDevice
} from '../data/benchSessionStart'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import { benchLabel } from '../layout/benchBoardModel'
import {
  useBenchLayoutStore,
  type BenchItemInput,
  type BenchLayoutState
} from '../layout/benchLayoutStore'

export interface BenchAddArgs {
  projectId: string | null
  /** The screen's one part-views read. */
  views: readonly PartView[]
  /** The sessions the screen sees (null while unknown). */
  sessions: readonly BenchSession[] | null
  /** What the start plans from, when it differs from `sessions`: what is known now (the
   *  overlay's `known`), so a stale list never skips a start (live-bench.md §7). */
  known?: readonly BenchSession[] | null
  refetchViews: () => void
  /** `device_ref` to its headline on this machine, for the board a busy answer names. */
  headlines?: ReadonlyMap<string, string>
  /** The twin read's CAD node names: a `cad` item's name wherever the add names its item. */
  cadNames?: ReadonlyMap<string, string>
  /** A start answered with this session (opened, or attached to): the session overlay's note. */
  onStarted?: (session: BenchSession) => void
  /** A session whose start answered too late was stopped again. */
  onStopped?: (sessionId: string) => void
}

export interface BenchAdd {
  /** `via` is how the item reached the bench: the menu (default) or "Show on Live Bench". */
  add: (input: BenchItemInput, via?: BenchItemVia) => Promise<void>
  /** Post the start of an item on the bench once more, as it is there (a kept robot's
   *  `[Connect]`): it may ask the restart confirm; a refusal never takes the item off. */
  connect: (item: BenchItem) => Promise<void>
  /** The boards the oldest waiting start would restart, else null. */
  restart: readonly string[] | null
  confirmRestart: () => Promise<void>
  cancelRestart: () => void
  /** The last refusal, as the server worded it. */
  error: string | null
  dismissError: () => void
}

interface Attempt {
  key: string
  projectId: string
  /** The layout scope the item was added in: nothing is touched once the bench has moved on. */
  scope: string
  /** What is started: the input, stamped. */
  item: BenchItem
  /** The same item as it was on the bench before this add, else null. */
  before: BenchItem | null
}

interface HeldRestart {
  attempt: Attempt
  boards: string[]
}

interface ScopedError {
  scope: string
  text: string
}

type Outcome =
  /** Every session the start opened or attached to (hardware, then camera), and the camera
   *  refusal's text when the camera start was refused beside a hardware plan. */
  | { kind: 'started'; sessions: BenchSession[]; cameraRefused: string | null }
  | { kind: 'restart'; boards: string[] }
  /** `code`: the server's refusal code (`device_busy` for the busy answer), else null. */
  | { kind: 'refused'; message: string; code: string | null }

/** The refusals that mean the robot's hardware is not available here (live-bench.md §7). */
const NOT_AVAILABLE: ReadonlySet<string> = new Set([
  'device_not_found',
  'device_busy',
  'source_unavailable'
])

/** The refusal that says the bench's own words, not the server's count (W1 ruling 7). */
const TOO_MANY_SESSIONS = 'too_many_sessions'

/** A robot "Show on Live Bench" put there stays, Not connected, when it cannot connect (8.4). */
const keptWhenRefused = (item: BenchItem): boolean => item.kind === 'robot' && item.via === 'show'

/**
 * True when a start that did not open leaves its item on the bench: a shown robot whose start was
 * refused for hardware availability, or whose restart nobody accepted.
 */
function keeps(attempt: Attempt, outcome: Exclude<Outcome, { kind: 'started' }>): boolean {
  if (!keptWhenRefused(attempt.item)) return false
  return outcome.kind === 'restart' || (outcome.code !== null && NOT_AVAILABLE.has(outcome.code))
}

/** What a kept robot's refusal says: the busy answer as before, else nothing more. */
const keptText = (outcome: Exclude<Outcome, { kind: 'started' }>): string | null =>
  outcome.kind === 'refused' && outcome.code === 'device_busy' ? outcome.message : null

/** True when the layout store is open on this project's bench. */
export function benchOpenFor(scope: string | null, projectId: string | null): boolean {
  if (scope === null || projectId === null) return false
  try {
    const parsed: unknown = JSON.parse(scope)
    return Array.isArray(parsed) && parsed[1] === projectId
  } catch {
    return false
  }
}

const messageOf = (error: unknown): string =>
  error instanceof Error ? error.message : String(error)

const attemptKey = (input: BenchItemInput): string =>
  `${input.kind}:${input.id}:${(input.part_ids ?? []).join(',')}`

const sameItem = (
  items: readonly BenchItem[],
  wanted: Pick<BenchItem, 'id' | 'kind'>
): BenchItem | null =>
  items.find((item) => item.kind === wanted.kind && item.id === wanted.id) ?? null

function stamped(input: BenchItemInput, via: BenchItemVia): BenchItem {
  const picked = input.part_ids?.length ? { part_ids: [...input.part_ids] } : {}
  return { id: input.id, kind: input.kind, ...picked, via, added_at: Date.now() }
}

/** The layout scope a start for this key may run in: null when the bench is elsewhere or the
 *  same start is running. */
function startScope(
  key: string,
  projectId: string | null,
  running: ReadonlySet<string>
): string | null {
  const { scope } = useBenchLayoutStore.getState()
  if (projectId === null || scope === null || running.has(key)) return null
  return benchOpenFor(scope, projectId) ? scope : null
}

/** Put the input on the bench; null when the bench is elsewhere, full, or the start is running. */
function putOnBench(
  input: BenchItemInput,
  via: BenchItemVia,
  projectId: string | null,
  running: ReadonlySet<string>
): Attempt | null {
  const key = attemptKey(input)
  const scope = startScope(key, projectId, running)
  if (projectId === null || scope === null) return null
  const store = useBenchLayoutStore.getState()
  const before = sameItem(store.model.items, input)
  if (!store.addItems([input], via)) return null
  return { key, projectId, scope, item: stamped(input, via), before }
}

/** Start an item that is on the bench again, as it is there: nothing is added or taken off. */
function startAgain(
  wanted: BenchItem,
  projectId: string | null,
  running: ReadonlySet<string>
): Attempt | null {
  const item = sameItem(useBenchLayoutStore.getState().model.items, wanted)
  if (item === null) return null
  const key = attemptKey(item)
  const scope = startScope(key, projectId, running)
  if (projectId === null || scope === null) return null
  return { key, projectId, scope, item, before: item }
}

/** A robot that was on the bench with picked parts gets exactly those parts back. */
function narrowBack(before: BenchItem, views: readonly PartView[]): void {
  if (before.kind !== 'robot' || before.part_ids === undefined) return
  const { items } = useBenchLayoutStore.getState().model
  const own = views.filter((view) => view.root_id === before.id).map((view) => view.entity_id)
  const now = sameItem(items, before)?.part_ids ?? own
  const kept = new Set(before.part_ids)
  // A part that is also on the bench by itself stays reachable either way: it is not touched.
  const lone = new Set(items.filter((item) => item.kind === 'part').map((item) => item.id))
  for (const partId of now) {
    if (kept.has(partId) || lone.has(partId)) continue
    useBenchLayoutStore.getState().removePart(partId, own, before.id)
  }
}

/** Undo an add: a new item leaves, a widened one narrows back, an untouched one stays. */
function takeBack(attempt: Attempt, views: readonly PartView[]): void {
  const store = useBenchLayoutStore.getState()
  if (store.scope !== attempt.scope) return
  if (attempt.before === null) store.removeItem(attempt.item.id)
  else narrowBack(attempt.before, views)
  const emptied = useBenchLayoutStore.getState().model.items.length === 0
  if (emptied) useBenchFindingFocusStore.getState().resetScope()
}

/** "Not now" on a restart confirm: the item is taken back, unless it is a robot kept (8.4). */
function declined(attempt: Attempt, views: readonly PartView[]): void {
  if (!keptWhenRefused(attempt.item)) takeBack(attempt, views)
}

/** The busy line: the server's own fixed sentence when it names the program holding the port
 *  (it says what to do, W1 ruling 6), else the bench's line naming the boards. */
function busyMessage(
  { busy, message }: { busy: readonly BenchBusyDevice[]; message: string | null },
  item: BenchItem,
  args: BenchAddArgs
): string {
  const said = busy.some((row) => row.program !== null) ? message : null
  if (said !== null) return said
  const boards = busy.map((row) => args.headlines?.get(row.device_ref) ?? row.device_ref)
  const named =
    boards.length > 0
      ? BENCH_COPY.picker.label(boards)
      : benchLabel({ items: [item] }, args.views, args.sessions ?? [], args.cadNames)
  return BENCH_COPY.header.busy(named)
}

async function startOutcome(
  attempt: Attempt,
  args: BenchAddArgs,
  allowRestart: boolean
): Promise<Outcome> {
  try {
    const result = await startBenchItem(
      attempt.projectId,
      attempt.item,
      args.views,
      (args.known === undefined ? args.sessions : args.known) ?? [],
      allowRestart
    )
    if ('restart' in result) return { kind: 'restart', boards: result.restart }
    if ('busy' in result) {
      const message = busyMessage(result, attempt.item, args)
      return { kind: 'refused', message, code: 'device_busy' }
    }
    const sessions = [result.session, result.camera ?? null].filter(
      (session): session is BenchSession => session !== null
    )
    const { cameraRefused, cameraRefusedCode } = result
    const camera =
      cameraRefused === undefined ? null : refusalLine(cameraRefusedCode, cameraRefused)
    return { kind: 'started', sessions, cameraRefused: camera }
  } catch (error) {
    const code = error instanceof ApiError ? error.code : null
    return { kind: 'refused', message: refusalLine(code, messageOf(error)), code }
  }
}

/** The one mapping of a refusal to what the bench says: its own words for too many sessions
 *  (W1 ruling 7), else the server's text. */
const refusalLine = (code: string | null | undefined, message: string): string =>
  code === TOO_MANY_SESSIONS ? BENCH_COPY.header.tooManySessions : message

/** What the attempt put on the bench is still there: its item and, of picked parts, one of them. */
function stillOnBench(attempt: Attempt, items: readonly BenchItem[]): boolean {
  const now = sameItem(items, attempt.item)
  if (now === null) return false
  const picked = attempt.item.part_ids
  if (picked === undefined || now.part_ids === undefined) return true
  return picked.some((id) => now.part_ids?.includes(id))
}

/**
 * The session of a start that answered after its item left, when it is the person's own and
 * nothing it carries is on the bench any more (the take-off rule, `stopOwnSessions`): the take-off
 * that removed its last part could not see it. A session that still carries a part on the bench,
 * a teammate's and one that carries nothing are kept. `answered` are every session of the same
 * answer: they count among the listed sessions.
 */
function leftBehind(
  attempt: Attempt,
  session: BenchSession,
  answered: readonly BenchSession[],
  args: BenchAddArgs
): boolean {
  const { model } = useBenchLayoutStore.getState()
  if (stillOnBench(attempt, model.items)) return false
  const fresh = new Set(answered.map((listed) => listed.id))
  const others = (args.sessions ?? []).filter((listed) => !fresh.has(listed.id))
  const onBench = partsOnBench(model.items, args.views, [...others, ...answered])
  const carried = sessionCarries(session, args.views)
  return stopOwnSessions([session], args.views, carried, onBench).length > 0
}

/** Stop a session that was left behind. Resolves to the failure's text, else null. */
async function stopLeftBehind(
  attempt: Attempt,
  session: BenchSession,
  args: BenchAddArgs
): Promise<string | null> {
  try {
    await stopBenchSession(attempt.projectId, session.id)
    args.onStopped?.(session.id)
    return null
  } catch (error) {
    return messageOf(error)
  }
}

/** One session of an answer: handed to the screen, or stopped when it was left behind. Resolves
 *  to the stop failure's text, else null. */
async function settleSession(
  attempt: Attempt,
  session: BenchSession,
  answered: readonly BenchSession[],
  args: BenchAddArgs
): Promise<string | null> {
  if (leftBehind(attempt, session, answered, args)) return stopLeftBehind(attempt, session, args)
  args.onStarted?.(session)
  return null
}

/**
 * What an answer that is not held for the restart confirm leaves behind. A refusal takes the item
 * off again, and so does a restart nobody can be asked about (the item left, or the screen did).
 * Each session (hardware first, then camera) is handed to the screen, or stopped when it was left
 * behind; the part views are read again once. A camera refusal keeps the item. Resolves to the
 * text for the header's message slot (the camera refusal, else the first stop failure), else null.
 */
async function settleAnswer(
  attempt: Attempt,
  outcome: Outcome,
  args: BenchAddArgs
): Promise<string | null> {
  if (outcome.kind !== 'started') {
    if (keeps(attempt, outcome)) return keptText(outcome)
    takeBack(attempt, args.views)
    return outcome.kind === 'refused' ? outcome.message : null
  }
  const { sessions, cameraRefused } = outcome
  const failures: string[] = []
  for (const session of sessions) {
    const failed = await settleSession(attempt, session, sessions, args)
    if (failed !== null) failures.push(failed)
  }
  if (sessions.length > 0) args.refetchViews()
  return cameraRefused ?? failures[0] ?? null
}

/**
 * The restarts that wait for the person's answer. One whose item has left the bench is dropped
 * (its start may run again); those still unanswered when the screen goes away count as "Not now".
 */
function useHeldRestarts(
  scope: string | null,
  running: React.RefObject<Set<string>>,
  latest: React.RefObject<BenchAddArgs>
): {
  head: HeldRestart | null
  setRestarts: React.Dispatch<React.SetStateAction<readonly HeldRestart[]>>
} {
  const items = useBenchLayoutStore((state) => state.model.items)
  const [restarts, setRestarts] = useState<readonly HeldRestart[]>([])
  const unanswered = useRef(restarts)
  useLayoutEffect(() => {
    unanswered.current = restarts
  })
  useEffect(() => {
    // The layout store is what a held restart follows: one whose item left it is dropped.
    const dropGone = (state: BenchLayoutState): void => {
      const gone = unanswered.current.filter(
        (held) =>
          held.attempt.scope === state.scope && !stillOnBench(held.attempt, state.model.items)
      )
      if (gone.length === 0) return
      for (const held of gone) running.current.delete(held.attempt.key)
      setRestarts((all) => all.filter((entry) => !gone.includes(entry)))
    }
    return useBenchLayoutStore.subscribe(dropGone)
  }, [running])
  useEffect(() => {
    const leave = (): void => {
      for (const held of unanswered.current) declined(held.attempt, latest.current.views)
    }
    return leave
  }, [latest])
  const asked = (held: HeldRestart): boolean =>
    held.attempt.scope === scope && stillOnBench(held.attempt, items)
  return { head: restarts.find(asked) ?? null, setRestarts }
}

/** True while the calling component is mounted. */
function useMountedRef(): React.RefObject<boolean> {
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])
  return mounted
}

export function useBenchAdd(args: BenchAddArgs): BenchAdd {
  const latest = useRef(args)
  useLayoutEffect(() => {
    latest.current = args
  })
  const mounted = useMountedRef()
  const running = useRef<Set<string>>(new Set())
  const scope = useBenchLayoutStore((state) => state.scope)
  const { head, setRestarts } = useHeldRestarts(scope, running, latest)
  const [refusal, setRefusal] = useState<ScopedError | null>(null)
  const waiting = useRef(head)
  useLayoutEffect(() => {
    waiting.current = head
  })

  const begin = useCallback(
    async (attempt: Attempt, allowRestart: boolean): Promise<void> => {
      const outcome = await startOutcome(attempt, latest.current, allowRestart)
      const store = useBenchLayoutStore.getState()
      const sameScope = store.scope === attempt.scope
      const asked = mounted.current && sameScope && stillOnBench(attempt, store.model.items)
      if (outcome.kind === 'restart' && asked) {
        setRestarts((held) => [...held, { attempt, boards: outcome.boards }])
        return
      }
      running.current.delete(attempt.key)
      // Nothing is touched once the bench has moved on to another project or account.
      if (!sameScope) return
      const text = await settleAnswer(attempt, outcome, latest.current)
      if (text !== null && mounted.current) setRefusal({ scope: attempt.scope, text })
    },
    [setRestarts, mounted]
  )

  const launch = useCallback(
    async (attempt: Attempt | null): Promise<void> => {
      if (attempt === null) return
      running.current.add(attempt.key)
      setRefusal(null)
      await begin(attempt, false)
    },
    [begin]
  )
  const add = useCallback(
    (input: BenchItemInput, via: BenchItemVia = 'menu'): Promise<void> =>
      launch(putOnBench(input, via, latest.current.projectId, running.current)),
    [launch]
  )
  const connect = useCallback(
    (item: BenchItem): Promise<void> =>
      launch(startAgain(item, latest.current.projectId, running.current)),
    [launch]
  )

  const confirmRestart = useCallback(async (): Promise<void> => {
    const held = waiting.current
    if (held === null) return
    setRestarts((all) => all.filter((entry) => entry !== held))
    await begin(held.attempt, true)
  }, [begin, setRestarts])

  const cancelRestart = useCallback((): void => {
    const held = waiting.current
    if (held === null) return
    setRestarts((all) => all.filter((entry) => entry !== held))
    running.current.delete(held.attempt.key)
    declined(held.attempt, latest.current.views)
  }, [setRestarts])

  return {
    add,
    connect,
    restart: head?.boards ?? null,
    confirmRestart,
    cancelRestart,
    error: refusal !== null && refusal.scope === scope ? refusal.text : null,
    dismissError: useCallback(() => setRefusal(null), [])
  }
}
