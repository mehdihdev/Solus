/**
 * The Live Bench tells SOL (live-bench.md Appendix D): what was added, a new finding, a recording
 * that stopped, a recorded session that was opened. The planner decides (`benchNoticePlanner.ts`);
 * this hook owns the timer of the quiet gap and the one notice in flight, and sends through the
 * bench chat's `sendBenchNotice` only. A notice is the event and an id, nothing else.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useReducer, useRef } from 'react'
import type { BenchNotice } from '@solus/shared-types'
import type { Finding } from '../../../lib/api/findings'
import type { BenchSession } from '../../../lib/api/resources'
import { openSidebar } from '../../sol/sidebar/sidebarActions'
import { useSolSidebarStore } from '../../sol/sidebar/solSidebarStore'
import { useSolChat } from '../../sol/useSolChat'
import type { BenchLayoutV1, BenchPart, PartView } from '../benchScreen.types'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import { wholeRoots } from '../findings/useBenchFindings'
import { benchClockNow } from '../findings/useRobotFindings'
import { useBenchLayoutStore } from '../layout/benchLayoutStore'
import {
  claimBenchNoticeWindow,
  planBenchNotices,
  type BenchNoticeFinding,
  type BenchNoticeMemory,
  type BenchNoticePlan
} from './benchNoticePlanner'

/** What the screen's "recording stopped" and "run opened" callbacks last said. */
export interface BenchRunEvents {
  /** The run of the person's own recording the bench saw stop last (its header's stop, or a
   *  take-off that stopped it), once its final summary came back. */
  stopped: string | null
  /** The recorded session open on the bench now (from the sessions bar or the add menu). */
  opened: string | null
}

/** A part on the bench, as the planner needs it: its id and its robot. */
export type BenchNoticePart = Pick<BenchPart, 'partId'> & { view: Pick<PartView, 'root_id'> }

export interface BenchNoticeInputs {
  model: Pick<BenchLayoutV1, 'items'>
  /** The bench's open findings (`useBenchFindings`); their tags are read from the focus store.
   *  A finding's subjects and robot say which parts on the bench it is about. */
  findings: readonly (Pick<Finding, 'id' | 'severity'> &
    Partial<Pick<Finding, 'subjects' | 'robot_id' | 'evidence'>>)[]
  /** The sessions the screen sees: a finding whose evidence names one that is live is keyed on
   *  it by the server's debounce, else on the project. Omitted or null: none. */
  sessions?: readonly Pick<BenchSession, 'id' | 'status'>[] | null
  /** The parts on the bench (`benchParts`). What is open on a part when its findings are first
   *  read on the bench is its starting state, never told. Omitted: no part. */
  parts?: readonly BenchNoticePart[]
  /** `useSolSidebarStore` `open`: a notice goes only while SOL's sidebar is open. */
  sidebarOpen: boolean
  events: BenchRunEvents
  /** A session start of an add is still running, or waits for its restart confirm: the `added`
   *  notice waits for its end. Omitted, only the quiet gap is waited for. */
  starting?: boolean
  /** The part views and the bench's findings have been read. Until the first such read, the
   *  findings listed are the bench as it was found, and none is told. Omitted: they are read. */
  findingsSettled?: boolean
  /** When the read `findings` came from was issued (`useBenchFindings().issuedAt`, on the clock of
   *  `benchClockNow`); null while none is served. A part counts as read only through a read issued
   *  after it joined the bench. Omitted: any completed read counts. */
  findingsIssuedAt?: number | null
}

const NO_PARTS: readonly BenchNoticePart[] = []

/** The server's debounce key of a finding notice: the live session its evidence names, else none
 *  (the project). */
function findingKey(
  evidence: Finding['evidence'] | undefined,
  live: ReadonlySet<string>
): string | undefined {
  const stated = evidence?.session_id
  return typeof stated === 'string' && live.has(stated) ? `session:${stated}` : undefined
}

/** Each finding with the parts on the bench it is about (a subject, or a part of its robot), its
 *  debounce key, and its robot when no subject is on the bench (it is in the set through that
 *  robot being whole). */
function findingRows(
  findings: BenchNoticeInputs['findings'],
  parts: readonly BenchNoticePart[],
  sessions: BenchNoticeInputs['sessions']
): BenchNoticeFinding[] {
  const onBench = new Set(parts.map((part) => part.partId))
  const live = new Set((sessions ?? []).filter((s) => s.status === 'active').map((s) => s.id))
  return findings.map(({ id, severity, subjects = [], robot_id: robotId = null, evidence }) => {
    const named = subjects.filter((subject) => onBench.has(subject))
    const ofRobot = parts.filter((part) => part.view.root_id === robotId).map((p) => p.partId)
    const key = findingKey(evidence, live)
    const viaRoot = named.length === 0 && robotId !== null ? { viaRoot: robotId } : {}
    const row = { id, severity, parts: [...new Set([...named, ...ofRobot])], ...viaRoot }
    return key ? { ...row, key } : row
  })
}

/** The bench chat's sender with the check a queued notice is asked again when its turn comes: a
 *  notice that is no longer wanted then is dropped, with no line and no request. */
type NoticeSender = (
  event: BenchNotice['event'],
  ref: string,
  stillWanted?: () => boolean
) => Promise<boolean>

/** Send one notice. Resolves with the time its request went (its turn came and it was still
 *  wanted) when the server accepted it, else null: a notice dropped at its turn, one the server
 *  declines (409, 422, 503) and a send that failed are all silent here; the chat store has
 *  already taken the line out of the thread or painted the failure there. */
function tell(
  send: NoticeSender,
  notice: BenchNotice,
  stillWanted: () => boolean
): Promise<number | null> {
  let sentAt: number | null = null
  const asked = (): boolean => {
    const wanted = stillWanted()
    if (wanted) sentAt = Date.now()
    return wanted
  }
  return send(notice.event, notice.ref, asked).then(
    (accepted) => (accepted ? (sentAt ?? Date.now()) : null),
    () => null
  )
}

/** The hook's one flight: its memory, whether a notice is in flight, and the look again. */
interface Flight {
  memory: { current: BenchNoticeMemory | null }
  flying: { current: boolean }
  wake: () => void
}

/** Sends the plan's notice, if any, as the one in flight. Once the server accepted it, its window
 *  is claimed in the memory from the time it was sent (live-bench.md Appendix D); then the hook
 *  looks again. */
function sendPlanned(
  plan: BenchNoticePlan,
  tellIt: (notice: BenchNotice) => Promise<number | null>,
  flight: Flight
): void {
  const { send: notice, claim } = plan
  if (notice === null) return
  const { memory, flying } = flight
  flying.current = true
  void tellIt(notice).then((sentAt) => {
    flying.current = false
    if (sentAt !== null && claim !== null && memory.current !== null)
      memory.current = claimBenchNoticeWindow(memory.current, claim, sentAt)
    flight.wake()
  })
}

/**
 * Makes the check that goes with a notice. It is true only while SOL's sidebar is open, the bench
 * is the screen showing and the project is the one the notice was made for: a notice that waited
 * behind a live turn is not sent after the person closed the sidebar or went elsewhere.
 */
function useNoticeWanted(projectId: string | null): () => () => boolean {
  const shown = useRef(false)
  const watched = useRef(projectId)
  useLayoutEffect(() => {
    watched.current = projectId
  })
  useEffect(() => {
    shown.current = true
    return () => {
      shown.current = false
    }
  }, [])
  return useCallback(() => {
    const madeFor = watched.current
    return () => shown.current && watched.current === madeFor && useSolSidebarStore.getState().open
  }, [])
}

/** The check of a `finding` notice also asks that the finding is still in the bench's set when
 *  its turn comes: its part may have been taken off while it waited behind a live turn. */
function useStillListed(
  findings: BenchNoticeInputs['findings']
): (notice: BenchNotice, wanted: () => boolean) => () => boolean {
  const current = useRef<ReadonlySet<string>>(new Set())
  useLayoutEffect(() => {
    current.current = new Set(findings.map((finding) => finding.id))
  })
  return useCallback(
    (notice, wanted) =>
      notice.event === 'finding' ? () => wanted() && current.current.has(notice.ref) : wanted,
    []
  )
}

/** Two layout stamps, set before any effect of the same commit runs. `since`: when this hook began
 *  to watch the project's bench (before the shell's hand-off, drained on mount, can add an item).
 *  `shownAt`: when this render's bench was drawn, on the findings reads' clock, so the read a part
 *  that joins asks for in the same commit counts as issued after the join. */
function useWatchClock(projectId: string | null): {
  since: { current: number }
  shownAt: { current: number }
} {
  const since = useRef(0)
  const shownAt = useRef(0)
  useLayoutEffect(() => {
    since.current = Date.now()
  }, [projectId])
  useLayoutEffect(() => {
    shownAt.current = benchClockNow()
  })
  return { since, shownAt }
}

/** Mount once on the bench screen. */
export function useBenchNotices(projectId: string | null, inputs: BenchNoticeInputs): void {
  const { model, findings, sidebarOpen, events, starting = false, findingsSettled = true } = inputs
  const readAt = inputs.findingsIssuedAt
  const parts = inputs.parts ?? NO_PARTS
  const send: NoticeSender = useSolChat(projectId, 'bench').sendBenchNotice
  const wantedCheck = useNoticeWanted(projectId)
  // The bench's own scope (person and project): when it changes, the model is another bench's
  // (or one just restored from this computer), and nothing on it was added just now.
  const layoutScope = useBenchLayoutStore((s) => s.scope)
  const tags = useBenchFindingFocusStore((s) => s.tags)
  const tagged = useMemo(() => new Set(tags.keys()), [tags])
  const memory = useRef<BenchNoticeMemory | null>(null)
  const flying = useRef(false)
  const { since, shownAt } = useWatchClock(projectId)
  const [tick, wake] = useReducer((n: number) => n + 1, 0)
  const listed = JSON.stringify(findingRows(findings, parts, inputs.sessions))
  const stillListed = useStillListed(findings)
  const partIds = JSON.stringify(parts.map((part) => part.partId))
  const { items } = model
  const whole = JSON.stringify([...wholeRoots(items, parts)])
  const { stopped, opened } = events

  useEffect(() => {
    if (!projectId) {
      memory.current = null
      return undefined
    }
    const now = Date.now()
    const plan = planBenchNotices(
      memory.current,
      {
        scope: JSON.stringify([projectId, layoutScope]),
        since: since.current,
        items,
        parts: JSON.parse(partIds) as string[],
        wholeRoots: JSON.parse(whole) as string[],
        findings: JSON.parse(listed) as BenchNoticeFinding[],
        tagged,
        sidebarOpen,
        stopped,
        opened,
        starting,
        busy: flying.current,
        settled: findingsSettled,
        ...(readAt === undefined ? {} : { readAt, shownAt: shownAt.current })
      },
      now
    )
    memory.current = plan.memory
    // The add came from a button (the add menu's or "Show on Live Bench"): the open is recorded so.
    if (plan.openSidebar) openSidebar('bench', 'button')
    const tellIt = (notice: BenchNotice): Promise<number | null> =>
      tell(send, notice, stillListed(notice, wantedCheck()))
    sendPlanned(plan, tellIt, { memory, flying, wake })
    if (plan.wakeAt === null) return undefined
    const timer = setTimeout(wake, Math.max(0, plan.wakeAt - now))
    return () => clearTimeout(timer)
  }, [
    projectId,
    layoutScope,
    items,
    listed,
    partIds,
    whole,
    tagged,
    sidebarOpen,
    stopped,
    opened,
    starting,
    findingsSettled,
    readAt,
    since,
    shownAt,
    send,
    wantedCheck,
    stillListed,
    tick
  ])
}
