/**
 * When the Live Bench tells SOL something (live-bench.md Appendix D; action-gate.md item 4). Pure:
 * it compares two looks at the bench and says what to send now. It holds no timer (`wakeAt` asks
 * the hook to look again) and detects nothing: it only reports what was added, tagged, stopped or
 * opened. A notice is the event and an id, never a name or a number.
 */
import type { BenchNotice, BenchNoticeEvent } from '@solus/shared-types'
import type { BenchItem } from '../benchScreen.types'

/** Adds closer together than this make one notice. */
export const BENCH_NOTICE_QUIET_MS = 3000
/** The server's window for a `finding` notice per key (`bench_notice_finding_debounce_seconds`,
 *  default 15 s; API-implementation.md, "Debounce"): one sent inside it would be refused. */
export const BENCH_NOTICE_FINDING_DEBOUNCE_MS = 15_000
/** The server's window for every other event per key (2 s). */
export const BENCH_NOTICE_DEBOUNCE_MS = 2000
/** The key of a notice with no live session to carry it: the person's project. */
const PROJECT_KEY = 'project'
/** Notices that may wait behind the one in flight; one more is dropped. */
const MAX_WAITING = 8
/** Ids of things no longer on the bench that are still remembered as told. */
const MAX_REMEMBERED = 1024
const TOLD_SEVERITIES: ReadonlySet<string> = new Set(['warning', 'critical'])
const ROBOT_FIRST = 0
const PART_NEXT = 1

export interface BenchNoticeFinding {
  id: string
  severity: string
  /** The parts on the bench the finding is about (a subject, or a part of its robot). */
  parts?: readonly string[]
  /** The server's debounce key for it: `session:<id>` when its evidence names a live session,
   *  else absent (the person's project). */
  key?: string
  /** The root it is in the bench's set through, when no subject is a part on the bench: it is
   *  there only while that root is on the bench as a whole. */
  viaRoot?: string
}

/** One look at the bench. */
export interface BenchNoticeSnapshot {
  /** Whose bench this is (person and project): a change starts over and tells nothing. */
  scope: string
  /** When the hook began to watch this bench (ms). On a first look, an item stamped before it
   *  was on the bench already; one stamped since was added while the hook watched. */
  since: number
  items: readonly BenchItem[]
  /** The bench's open findings. */
  findings: readonly BenchNoticeFinding[]
  /** Every finding id that has a tag in the current tag scope. */
  tagged: ReadonlySet<string>
  sidebarOpen: boolean
  /** The parts on the bench now (their part views were read). */
  parts?: readonly string[]
  /** The roots on the bench as a whole now (a robot item that picks no single parts, a lone
   *  part): their robot-level findings are in the bench's set. Omitted: none. */
  wholeRoots?: readonly string[]
  /** The run of the person's own recording the bench saw stop last (its header's stop, or a
   *  take-off that stopped it), once its summary came back. */
  stopped: string | null
  /** The recorded session open on the bench now. */
  opened: string | null
  /** A session start of an add is still running (or waits for its restart confirm). */
  starting: boolean
  /** A notice is in flight. */
  busy: boolean
  /** The part views and the bench's findings have been read: `findings` is a completed read. */
  settled: boolean
  /** When the read `findings` came from was issued, on the client's clock; null: none yet. A part
   *  or a whole root counts as read only through a read issued at or after it joined the bench.
   *  Omitted: any completed read counts. */
  readAt?: number | null
  /** When this look's bench was drawn, on the clock of `readAt`: what is first seen in this look
   *  joined then. Omitted: the look's `now`. */
  shownAt?: number
}

interface PendingAdd {
  ref: string
  rank: number
}

/** What the planner carries from one look to the next. Never changed in place. */
export interface BenchNoticeMemory {
  scope: string
  items: readonly BenchItem[]
  starting: boolean
  /** Finding ids seen with a tag, and those the bench was found with: each is told at most once. */
  tagged: ReadonlySet<string>
  /** The first completed findings read of this bench has been taken as its starting state. */
  found: boolean
  /** The parts on the bench whose findings a completed read covered while they were on it. */
  read: ReadonlySet<string>
  /** The same for the roots on the bench as a whole. */
  wholeRead: ReadonlySet<string>
  /** When each part on the bench joined it (`shownAt` of the first look that had it). */
  joined: ReadonlyMap<string, number>
  /** The same for the roots on the bench as a whole. */
  wholeJoined: ReadonlyMap<string, number>
  /** `finding` notices held while an add's `added` notice is still due: they go after it. */
  held: readonly BenchNotice[]
  /** `<event>:<run id>` of every stop and open seen. */
  runs: ReadonlySet<string>
  /** The adds of the running quiet gap. */
  adds: readonly PendingAdd[]
  quietSince: number
  /** The gap began on an empty bench: its notice opens the sidebar. */
  opens: boolean
  waiting: readonly BenchNotice[]
  /** `<event>|<key>` of each notice the server accepted, and when its window for it ends. */
  windows: ReadonlyMap<string, number>
}

/** The server's window a sent notice claims once the server accepts it (`claimBenchNoticeWindow`). */
export interface BenchNoticeClaim {
  /** The bench the notice was planned on. */
  scope: string
  /** `<event>|<key>`. */
  window: string
  span: number
}

export interface BenchNoticePlan {
  memory: BenchNoticeMemory
  /** The one notice to send now, else null. */
  send: BenchNotice | null
  /** The window `send` claims if the server accepts it, else null. */
  claim: BenchNoticeClaim | null
  /** Open the SOL sidebar before sending. */
  openSidebar: boolean
  /** When to look again with nothing changed (the end of the quiet gap), else null. */
  wakeAt: number | null
}

type Batch = Pick<BenchNoticeMemory, 'adds' | 'quietSince' | 'opens'>

const NO_BATCH = { adds: [], opens: false } as const

const notice = (event: BenchNoticeEvent, ref: string): BenchNotice => ({
  kind: 'bench',
  event,
  ref
})
const itemKey = (item: BenchItem): string => `${item.kind}:${item.id}`
const runKey = (event: BenchNoticeEvent, ref: string): string => `${event}:${ref}`

/** A robot item: the robot when it became whole, else each part newly picked. A robot that was
 *  whole and is now narrowed lost a part to a take-off: nothing was added. */
function addedByRobot(before: BenchItem | undefined, item: BenchItem): PendingAdd[] {
  const wasWhole = before !== undefined && before.part_ids === undefined
  if (wasWhole) return []
  if (item.part_ids === undefined) return [{ ref: item.id, rank: ROBOT_FIRST }]
  const had = new Set(before?.part_ids ?? [])
  return item.part_ids.filter((id) => !had.has(id)).map((ref) => ({ ref, rank: PART_NEXT }))
}

/** What an item put on the bench since `before`. Nothing for an item SOL added, or for a kind
 *  whose notice this build does not have (a session, the scene). */
function addedBy(before: BenchItem | undefined, item: BenchItem): PendingAdd[] {
  if (item.via === 'sol') return []
  if (item.kind === 'robot') return addedByRobot(before, item)
  return item.kind === 'part' && !before ? [{ ref: item.id, rank: PART_NEXT }] : []
}

function newAdds(before: readonly BenchItem[], items: readonly BenchItem[]): PendingAdd[] {
  if (before === items) return []
  const had = new Map(before.map((item) => [itemKey(item), item]))
  return items.flatMap((item) => addedBy(had.get(itemKey(item)), item))
}

/** Every id an `added` notice may name that is on the bench now. */
function onBench(items: readonly BenchItem[]): ReadonlySet<string> {
  const refs = items.flatMap((item) => {
    if (item.kind === 'part') return [item.id]
    return item.kind === 'robot' ? (item.part_ids ?? [item.id]) : []
  })
  return new Set(refs)
}

/** `current` plus what was remembered before, the oldest of what is gone forgotten first. */
function remembered(
  previous: ReadonlySet<string>,
  current: readonly string[]
): ReadonlySet<string> {
  const here = new Set(current)
  const gone = [...previous].filter((id) => !here.has(id)).slice(-MAX_REMEMBERED)
  return new Set([...gone, ...current])
}

function runEvents(next: BenchNoticeSnapshot): BenchNotice[] {
  const stopped = next.stopped === null ? [] : [notice('stopped', next.stopped)]
  return next.opened === null ? stopped : [...stopped, notice('opened', next.opened)]
}

const runKeys = (next: BenchNoticeSnapshot): string[] =>
  runEvents(next).map((n) => runKey(n.event, n.ref))

/** The warning and critical findings that have a tag now and had none at any look before. */
function findingNotices(known: ReadonlySet<string>, next: BenchNoticeSnapshot): BenchNotice[] {
  const fresh = next.findings.filter(
    (f) => next.tagged.has(f.id) && !known.has(f.id) && TOLD_SEVERITIES.has(f.severity)
  )
  return [...new Set(fresh.map((f) => f.id))].map((id) => notice('finding', id))
}

interface FindingsStep {
  told: BenchNotice[]
  /** Every finding id that counts as known after this look. */
  known: string[]
  found: boolean
  read: ReadonlySet<string>
  wholeRead: ReadonlySet<string>
  joined: ReadonlyMap<string, number>
  wholeJoined: ReadonlyMap<string, number>
}

/** When each of `now` joined the bench: its time kept if it was there at the last look, else `at`.
 *  What left is forgotten, so a part taken off and put back joins again. */
const joinedAt = (
  now: readonly string[],
  before: ReadonlyMap<string, number>,
  at: number
): Map<string, number> => new Map(now.map((id) => [id, before.get(id) ?? at]))

/** `now`, kept only where a completed read covered it: what was covered before, and in a settled
 *  look whatever its read, issued at or after the id joined, covers. */
function covered(
  now: readonly string[],
  before: ReadonlySet<string>,
  joined: ReadonlyMap<string, number>,
  next: Pick<BenchNoticeSnapshot, 'settled' | 'readAt'>
): ReadonlySet<string> {
  const { settled, readAt } = next
  const issuedSince = (id: string): boolean =>
    readAt === undefined || (readAt !== null && readAt >= (joined.get(id) ?? Infinity))
  return new Set(now.filter((id) => before.has(id) || (settled && issuedSince(id))))
}

/** The findings about a part whose findings no completed read has covered on the bench yet, and
 *  those in the set only through a root that became whole since its last completed read. */
function joiningFindings(previous: BenchNoticeMemory, next: BenchNoticeSnapshot): string[] {
  const unread = new Set((next.parts ?? []).filter((id) => !previous.read.has(id)))
  const newlyWhole = new Set((next.wholeRoots ?? []).filter((id) => !previous.wholeRead.has(id)))
  const about = (finding: BenchNoticeFinding): boolean =>
    (finding.parts ?? []).some((id) => unread.has(id)) ||
    (finding.viaRoot !== undefined && newlyWhole.has(finding.viaRoot))
  return next.findings.filter(about).map((finding) => finding.id)
}

/**
 * The findings of this look. Until the bench's first completed findings read, what is listed is
 * the bench as it was found (a restored bench reads its findings after the first look, and their
 * tags one render later): it is remembered and never told. The same holds for a part that joins
 * later, and for a robot that becomes whole: what is open on it until its findings are first read
 * on the bench is its starting state. After that, a finding tagged for the first time is news.
 */
function findingsStep(
  previous: BenchNoticeMemory,
  next: BenchNoticeSnapshot,
  now: number
): FindingsStep {
  const at = next.shownAt ?? now
  const joined = joinedAt(next.parts ?? [], previous.joined, at)
  const wholeJoined = joinedAt(next.wholeRoots ?? [], previous.wholeJoined, at)
  const read = covered(next.parts ?? [], previous.read, joined, next)
  const wholeRead = covered(next.wholeRoots ?? [], previous.wholeRead, wholeJoined, next)
  const reads = { read, wholeRead, joined, wholeJoined }
  const tagged = [...next.tagged]
  if (!previous.found) {
    const listed = next.findings.map((f) => f.id)
    return { told: [], known: [...tagged, ...listed], found: next.settled, ...reads }
  }
  const joining = joiningFindings(previous, next)
  const known = new Set([...previous.tagged, ...joining])
  const told = findingNotices(known, next)
  return { told, known: [...tagged, ...joining], found: true, ...reads }
}

/** The quiet gap after this look: a new add, a running start and its end each restart it. */
function batchAfter(previous: BenchNoticeMemory, next: BenchNoticeSnapshot, now: number): Batch {
  const fresh = newAdds(previous.items, next.items)
  const began = previous.adds.length === 0 && fresh.length > 0
  const moved = fresh.length > 0 || next.starting || previous.starting
  return {
    adds: [...previous.adds, ...fresh],
    quietSince: moved ? now : previous.quietSince,
    opens: began ? previous.items.length === 0 : previous.opens
  }
}

interface Flushed {
  batch: Batch
  told: BenchNotice[]
  openSidebar: boolean
}

/** At the end of the gap: one notice for the first thing still on the bench, a robot before a
 *  part. With the sidebar closed it is dropped, unless the gap began on an empty bench. */
function flush(batch: Batch, next: BenchNoticeSnapshot, now: number): Flushed {
  const due = batch.adds.length > 0 && !next.starting
  if (!due || now - batch.quietSince < BENCH_NOTICE_QUIET_MS)
    return { batch, told: [], openSidebar: false }
  const here = onBench(next.items)
  const first = batch.adds.filter((add) => here.has(add.ref)).sort((a, b) => a.rank - b.rank)[0]
  const heard = first !== undefined && (next.sidebarOpen || batch.opens)
  return {
    batch: { ...NO_BATCH, quietSince: batch.quietSince },
    told: heard ? [notice('added', first.ref)] : [],
    openSidebar: heard && !next.sidebarOpen
  }
}

/** The bench as it was found, for a first look: every tag, stop and open on it counts as known,
 *  and every item but one put on it since the hook began to watch (a hand-off that arrives
 *  together with the person's restored bench). An item stamped in the future is not new. Its
 *  findings count as found until their first completed read (`findingsStep`). */
function asFound(next: BenchNoticeSnapshot, now: number): BenchNoticeMemory {
  const sinceWatching = (item: BenchItem): boolean =>
    item.added_at >= next.since && item.added_at <= now
  return {
    scope: next.scope,
    items: next.items.filter((item) => !sinceWatching(item)),
    starting: false,
    tagged: new Set(next.tagged),
    found: false,
    read: new Set(),
    wholeRead: new Set(),
    joined: new Map(),
    wholeJoined: new Map(),
    held: [],
    runs: new Set(runKeys(next)),
    ...NO_BATCH,
    quietSince: now,
    waiting: [],
    windows: new Map()
  }
}

/** The server's debounce key of a notice: a stop or an open by its run, a finding by the live
 *  session its evidence names, else the project. An `added` is keyed by the project: the quiet
 *  gap already sets two adds 3 s apart, past the server's 2 s. */
function windowOf(notice: BenchNotice, next: BenchNoticeSnapshot): string {
  if (notice.event === 'stopped' || notice.event === 'opened')
    return `${notice.event}|run:${notice.ref}`
  const finding = notice.event === 'finding' ? next.findings.find((f) => f.id === notice.ref) : null
  return `${notice.event}|${finding?.key ?? PROJECT_KEY}`
}

interface Admitted {
  send: BenchNotice | null
  claim: BenchNoticeClaim | null
  rest: BenchNotice[]
  windows: ReadonlyMap<string, number>
}

/**
 * What of `line` the server would admit: a notice inside the window of one the server accepted
 * for its event and key is dropped (it would be refused as debounced; a finding of that burst
 * counts as told), and so is a finding no longer in the bench's set (its part was taken off).
 * Sending claims no window: the notices of its key wait behind it until the hook knows the answer.
 */
function admit(
  line: readonly BenchNotice[],
  next: BenchNoticeSnapshot,
  before: ReadonlyMap<string, number>,
  now: number
): Admitted {
  const windows = new Map([...before].filter(([, until]) => until > now))
  const listed = new Set(next.findings.map((finding) => finding.id))
  const kept = line.filter(
    (notice) =>
      !windows.has(windowOf(notice, next)) && (notice.event !== 'finding' || listed.has(notice.ref))
  )
  const send = next.busy ? null : (kept[0] ?? null)
  if (send === null) return { send, claim: null, rest: kept, windows }
  const span =
    send.event === 'finding' ? BENCH_NOTICE_FINDING_DEBOUNCE_MS : BENCH_NOTICE_DEBOUNCE_MS
  const claim = { scope: next.scope, window: windowOf(send, next), span }
  return { send, claim, rest: kept.slice(1), windows }
}

/** The memory once the server accepted the notice `claim` came with, `at` the time it was sent:
 *  its event and key are held back for the server's window from then. Another bench's memory is
 *  returned as it is. */
export function claimBenchNoticeWindow(
  memory: BenchNoticeMemory,
  claim: BenchNoticeClaim,
  at: number
): BenchNoticeMemory {
  if (memory.scope !== claim.scope) return memory
  return { ...memory, windows: new Map(memory.windows).set(claim.window, at + claim.span) }
}

interface Line {
  line: BenchNotice[]
  held: readonly BenchNotice[]
}

/** The notices due this look, in order: what waited and the run events, then the `added` notice,
 *  then the findings. While an add's `added` notice is still due, the findings are held behind
 *  it. A notice that comes due while the sidebar is closed is dropped, with whatever waited. */
function lineOf(
  previous: BenchNoticeMemory,
  next: BenchNoticeSnapshot,
  due: { events: BenchNotice[]; added: BenchNotice[]; findings: BenchNotice[]; pending: boolean }
): Line {
  const findings = [...previous.held, ...due.findings]
  const heard = next.sidebarOpen ? [...previous.waiting, ...due.events] : []
  if (due.pending) return { line: [...heard, ...due.added], held: findings.slice(-MAX_WAITING) }
  const released = next.sidebarOpen ? findings : []
  return { line: [...heard, ...due.added, ...released], held: [] }
}

/** `previous` is the memory of the last plan (null on the first look), `next` the bench now. */
export function planBenchNotices(
  last: BenchNoticeMemory | null,
  next: BenchNoticeSnapshot,
  now: number
): BenchNoticePlan {
  const previous = last !== null && last.scope === next.scope ? last : asFound(next, now)
  const { batch, told, openSidebar } = flush(batchAfter(previous, next, now), next, now)
  const events = runEvents(next).filter((n) => !previous.runs.has(runKey(n.event, n.ref)))
  const findings = findingsStep(previous, next, now)
  const pending = batch.adds.length > 0
  const { line, held } = lineOf(previous, next, {
    events,
    added: told,
    findings: findings.told,
    pending
  })
  const { send, claim, rest, windows } = admit(line, next, previous.windows, now)
  const memory: BenchNoticeMemory = {
    scope: next.scope,
    items: next.items,
    starting: next.starting,
    tagged: remembered(previous.tagged, findings.known),
    found: findings.found,
    read: findings.read,
    wholeRead: findings.wholeRead,
    joined: findings.joined,
    wholeJoined: findings.wholeJoined,
    held,
    runs: remembered(previous.runs, runKeys(next)),
    ...batch,
    waiting: rest.slice(0, MAX_WAITING),
    windows
  }
  const waits = batch.adds.length > 0 && !next.starting
  return {
    memory,
    send,
    claim,
    openSidebar,
    wakeAt: waits ? batch.quietSince + BENCH_NOTICE_QUIET_MS : null
  }
}
