// SOLUSDEV-330 P2-19 — when the Live Bench tells SOL something (live-bench.md Appendix D,
// action-gate.md item 4): a pure planner over two looks at the bench. It holds no timer; the hook
// (`useBenchNotices`) owns them and calls it again at `wakeAt`.
import { describe, expect, it } from 'vitest'
import type { BenchNotice } from '@solus/shared-types'
import type { BenchItem, BenchItemVia } from '../benchScreen.types'
import {
  BENCH_NOTICE_DEBOUNCE_MS,
  BENCH_NOTICE_FINDING_DEBOUNCE_MS,
  BENCH_NOTICE_QUIET_MS,
  claimBenchNoticeWindow,
  planBenchNotices,
  type BenchNoticeMemory,
  type BenchNoticePlan,
  type BenchNoticeSnapshot
} from './benchNoticePlanner'

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const ROBOT = uuid(1)
const ELBOW = uuid(2)
const WRIST = uuid(3)
const GRIP = uuid(4)
const RUN = uuid(50)
const FINDING = uuid(70)

const robot = (id: string, partIds?: string[], via: BenchItemVia = 'menu'): BenchItem =>
  partIds
    ? { id, kind: 'robot', part_ids: partIds, via, added_at: 1 }
    : { id, kind: 'robot', via, added_at: 1 }
const part = (id: string, via: BenchItemVia = 'menu'): BenchItem => ({
  id,
  kind: 'part',
  via,
  added_at: 1
})

/** The items of these tests carry `added_at: 1`: on the bench before anyone looked (`since`). */
const SINCE = 100
const look = (over: Partial<BenchNoticeSnapshot> = {}): BenchNoticeSnapshot => ({
  scope: 'ana/project',
  since: SINCE,
  items: [],
  findings: [],
  tagged: new Set(),
  sidebarOpen: true,
  stopped: null,
  opened: null,
  starting: false,
  busy: false,
  // The bench's findings have been read: a finding that appears after the first look is news.
  settled: true,
  ...over
})

const added = (ref: string): BenchNotice => ({ kind: 'bench', event: 'added', ref })
const warning = (id: string): BenchNoticeSnapshot['findings'][number] => ({
  id,
  severity: 'warning'
})

/** Feeds looks one after the other, each with the memory the last plan left. Every notice sent
 *  is accepted by the server at once (`benchNoticePlanner.accepted.test.ts` answers otherwise). */
function bench(first: Partial<BenchNoticeSnapshot> = {}): {
  at: (now: number, over?: Partial<BenchNoticeSnapshot>) => BenchNoticePlan
  sent: () => BenchNotice[]
} {
  let memory: BenchNoticeMemory | null = null
  let last = look(first)
  const sent: BenchNotice[] = []
  const at = (now: number, over: Partial<BenchNoticeSnapshot> = {}): BenchNoticePlan => {
    last = { ...last, ...over }
    const plan = planBenchNotices(memory, last, now)
    memory = plan.claim ? claimBenchNoticeWindow(plan.memory, plan.claim, now) : plan.memory
    if (plan.send) sent.push(plan.send)
    return plan
  }
  at(0)
  return { at, sent: () => sent }
}

describe('planBenchNotices — the first look', () => {
  it('tells nothing about a bench it finds as it is', () => {
    const found = look({
      items: [robot(ROBOT), part(ELBOW)],
      findings: [warning(FINDING)],
      tagged: new Set([FINDING]),
      opened: RUN,
      stopped: RUN
    })
    const plan = planBenchNotices(null, found, 1000)
    expect(plan.send).toBeNull()
    expect(plan.openSidebar).toBe(false)
    expect(plan.wakeAt).toBeNull()
    // and nothing of it is told on the next look either
    const again = planBenchNotices(plan.memory, found, 9000)
    expect(again.send).toBeNull()
    expect(again.wakeAt).toBeNull()
  })

  it("treats another person's or project's bench as a first look, not as adds", () => {
    const b = bench({ sidebarOpen: false })
    const plan = b.at(1000, { scope: 'ben/project', items: [robot(ROBOT), part(ELBOW)] })
    expect(plan.wakeAt).toBeNull()
    b.at(1000 + BENCH_NOTICE_QUIET_MS)
    expect(b.sent()).toEqual([])
    expect(plan.openSidebar).toBe(false)
  })

  it('counts an item put on the bench after the look began as an add (Show on Live Bench)', () => {
    // the person's bench and the hand-off's item arrive together, on a first visit
    const fresh: BenchItem = { ...part(WRIST, 'show'), added_at: SINCE + 5 }
    const found = look({ sidebarOpen: false, items: [fresh] })
    const first = planBenchNotices(null, found, SINCE + 10)
    expect(first.send).toBeNull()
    expect(first.wakeAt).toBe(SINCE + 10 + BENCH_NOTICE_QUIET_MS)
    const due = planBenchNotices(first.memory, found, SINCE + 10 + BENCH_NOTICE_QUIET_MS)
    expect(due.send).toEqual(added(WRIST))
    // the bench was empty before it: the sidebar opens
    expect(due.openSidebar).toBe(true)
  })

  it('keeps a restored item apart from one added after the look began', () => {
    const fresh: BenchItem = { ...part(WRIST, 'show'), added_at: SINCE }
    const b = bench({ scope: 'reset' })
    b.at(SINCE + 10, { scope: 'ana/project', items: [part(ELBOW), fresh] })
    b.at(SINCE + 10 + BENCH_NOTICE_QUIET_MS)
    expect(b.sent()).toEqual([added(WRIST)])
  })

  it('does not take an item stamped in the future for a new one (a clock set back)', () => {
    const odd: BenchItem = { ...part(WRIST), added_at: SINCE + 10_000 }
    const first = planBenchNotices(null, look({ items: [odd] }), SINCE + 10)
    expect(first.wakeAt).toBeNull()
  })

  it('tells nothing about a finding tagged before this look, even when it is listed later', () => {
    const b = bench({ tagged: new Set([FINDING]) })
    b.at(1000, { findings: [warning(FINDING)] })
    expect(b.sent()).toEqual([])
  })
})

describe('planBenchNotices — added', () => {
  it('emits one `added` after 3 s of quiet for a menu add', () => {
    const b = bench()
    const first = b.at(1000, { items: [part(ELBOW)] })
    expect(first.send).toBeNull()
    expect(first.wakeAt).toBe(1000 + BENCH_NOTICE_QUIET_MS)
    expect(b.at(3999).send).toBeNull()
    const due = b.at(4000)
    expect(due.send).toEqual(added(ELBOW))
    expect(due.wakeAt).toBeNull()
    b.at(60_000)
    expect(b.sent()).toEqual([added(ELBOW)])
  })

  it('emits one notice, for the robot, when a robot and three parts are added together', () => {
    const b = bench()
    b.at(1000, { items: [part(ELBOW)] })
    const later = b.at(2500, { items: [part(ELBOW), part(WRIST), robot(ROBOT), part(GRIP)] })
    // each add inside the gap restarts the quiet clock
    expect(later.wakeAt).toBe(2500 + BENCH_NOTICE_QUIET_MS)
    expect(b.at(4000).send).toBeNull()
    b.at(5500)
    b.at(60_000)
    expect(b.sent()).toEqual([added(ROBOT)])
  })

  it('names the first part when no robot was added', () => {
    const b = bench()
    b.at(1000, { items: [part(WRIST), part(ELBOW)] })
    b.at(4000)
    expect(b.sent()).toEqual([added(WRIST)])
  })

  it('emits for an add from "Show on Live Bench" and never for an item SOL added', () => {
    const b = bench()
    b.at(1000, { items: [robot(ROBOT, undefined, 'sol'), part(ELBOW, 'sol')] })
    expect(b.at(1000).wakeAt).toBeNull()
    b.at(5000, { items: [robot(ROBOT, undefined, 'sol'), part(ELBOW, 'sol'), part(WRIST, 'show')] })
    b.at(8000)
    expect(b.sent()).toEqual([added(WRIST)])
  })

  it('names the picked part of a robot, a part picked later, and the robot once it is whole', () => {
    const b = bench()
    b.at(1000, { items: [robot(ROBOT, [ELBOW])] })
    b.at(4000)
    b.at(10_000, { items: [robot(ROBOT, [ELBOW, WRIST])] })
    b.at(13_000)
    b.at(20_000, { items: [robot(ROBOT)] })
    b.at(23_000)
    expect(b.sent()).toEqual([added(ELBOW), added(WRIST), added(ROBOT)])
  })
})

describe('planBenchNotices — what is not an add', () => {
  it('emits nothing when a part is taken off a whole robot or off the bench', () => {
    const b = bench({ items: [robot(ROBOT), part(GRIP)] })
    const narrowed = b.at(1000, { items: [robot(ROBOT, [ELBOW, WRIST]), part(GRIP)] })
    expect(narrowed.wakeAt).toBeNull()
    b.at(2000, { items: [robot(ROBOT, [ELBOW])] })
    b.at(9000)
    expect(b.sent()).toEqual([])
  })

  it('emits nothing for a session or a scene item (their notice is not in this build)', () => {
    const b = bench()
    const plan = b.at(1000, {
      items: [
        { id: uuid(90), kind: 'session', via: 'menu', added_at: 1 },
        { id: 'scene', kind: 'scene', via: 'menu', added_at: 1 }
      ]
    })
    expect(plan.wakeAt).toBeNull()
    b.at(9000)
    expect(b.sent()).toEqual([])
  })

  it('emits nothing for an item that was taken off again inside the gap (a refused start)', () => {
    const b = bench()
    b.at(1000, { items: [part(ELBOW)] })
    b.at(2000, { items: [] })
    const due = b.at(4000)
    expect(due.send).toBeNull()
    expect(due.wakeAt).toBeNull()
    expect(b.sent()).toEqual([])
  })

  it('names what is left of the batch when its robot was taken off again', () => {
    const b = bench()
    b.at(1000, { items: [robot(ROBOT), part(GRIP)] })
    b.at(2000, { items: [part(GRIP)] })
    b.at(4000)
    expect(b.sent()).toEqual([added(GRIP)])
  })
})

describe('planBenchNotices — added: the session start and the sidebar', () => {
  it('waits for the session start to finish, then for the quiet gap', () => {
    const b = bench()
    const waiting = b.at(1000, { items: [part(ELBOW)], starting: true })
    // no timer while a start is running: its end is the next look
    expect(waiting.wakeAt).toBeNull()
    expect(b.at(30_000).send).toBeNull()
    const done = b.at(31_000, { starting: false })
    expect(done.send).toBeNull()
    expect(done.wakeAt).toBe(31_000 + BENCH_NOTICE_QUIET_MS)
    b.at(34_000)
    expect(b.sent()).toEqual([added(ELBOW)])
  })

  it('opens the sidebar with the notice for the first add on an empty bench', () => {
    const b = bench({ sidebarOpen: false })
    const first = b.at(1000, { items: [part(ELBOW)] })
    expect(first.openSidebar).toBe(false)
    const due = b.at(4000)
    expect(due.openSidebar).toBe(true)
    expect(due.send).toEqual(added(ELBOW))
    // told once: the sidebar is open now and nothing more is asked of it
    const after = b.at(5000, { sidebarOpen: true })
    expect(after.openSidebar).toBe(false)
    expect(b.sent()).toEqual([added(ELBOW)])
  })

  it('does not open the sidebar for a first add that was refused', () => {
    const b = bench({ sidebarOpen: false })
    b.at(1000, { items: [part(ELBOW)] })
    b.at(2000, { items: [] })
    expect(b.at(4000).openSidebar).toBe(false)
  })

  it('drops an add on a bench that had something while the sidebar is closed', () => {
    const b = bench({ sidebarOpen: false, items: [part(ELBOW)] })
    b.at(1000, { items: [part(ELBOW), part(WRIST)] })
    const due = b.at(4000)
    expect(due.send).toBeNull()
    expect(due.openSidebar).toBe(false)
    // nothing was kept for later
    b.at(5000, { sidebarOpen: true })
    b.at(60_000)
    expect(b.sent()).toEqual([])
  })
})

describe('planBenchNotices — finding', () => {
  it('emits `finding` for a warning or a critical finding tagged for the first time', () => {
    const b = bench()
    const listed = b.at(1000, { findings: [warning(FINDING)] })
    // listed but not tagged yet: nothing
    expect(listed.send).toBeNull()
    const tagged = b.at(1100, { tagged: new Set([FINDING]) })
    expect(tagged.send).toEqual({ kind: 'bench', event: 'finding', ref: FINDING })
    // After the server's finding window (15 s), so the next one is not held back.
    b.at(1100 + BENCH_NOTICE_FINDING_DEBOUNCE_MS, {
      findings: [warning(FINDING), { id: uuid(71), severity: 'critical' }],
      tagged: new Set([FINDING, uuid(71)])
    })
    expect(b.sent().map((n) => n.ref)).toEqual([FINDING, uuid(71)])
  })

  it('emits nothing for an `info` finding, also when its severity rises later', () => {
    const b = bench()
    b.at(1000, { findings: [{ id: FINDING, severity: 'info' }], tagged: new Set([FINDING]) })
    b.at(2000, { findings: [warning(FINDING)] })
    expect(b.sent()).toEqual([])
  })

  it('never tells the same finding twice, also when the tag scope starts again', () => {
    const b = bench()
    b.at(1000, { findings: [warning(FINDING)], tagged: new Set([FINDING]) })
    b.at(2000)
    // a recording starts: the tags are cleared and given again
    b.at(3000, { tagged: new Set() })
    b.at(3100, { tagged: new Set([FINDING]) })
    // it leaves the list and comes back
    b.at(4000, { findings: [] })
    b.at(5000, { findings: [warning(FINDING)] })
    expect(b.sent()).toEqual([{ kind: 'bench', event: 'finding', ref: FINDING }])
  })

  it('tells a finding listed twice once', () => {
    const b = bench()
    b.at(1000, { findings: [warning(FINDING), warning(FINDING)], tagged: new Set([FINDING]) })
    b.at(2000)
    expect(b.sent()).toHaveLength(1)
  })
})

describe('planBenchNotices — what the server would refuse is held back (entry 308)', () => {
  const ids = Array.from({ length: 6 }, (_, i) => uuid(80 + i))

  it('gives one notice for five findings in one second, and a second for a sixth 16 s later', () => {
    const b = bench()
    for (let i = 0; i < 5; i += 1)
      b.at(1000 + i * 200, {
        findings: ids.slice(0, i + 1).map(warning),
        tagged: new Set(ids.slice(0, i + 1))
      })
    for (let t = 2000; t < 15_000; t += 1000) b.at(t)
    expect(b.sent().map((n) => n.ref)).toEqual([ids[0]])

    b.at(17_000, { findings: ids.map(warning), tagged: new Set(ids) })
    b.at(18_000)
    expect(b.sent().map((n) => n.ref)).toEqual([ids[0], ids[5]])
    // The burst counts as told: nothing of it goes later.
    b.at(40_000)
    expect(b.sent()).toHaveLength(2)
  })

  it('keeps findings of different keys apart: each live session has its own window', () => {
    const b = bench()
    const findings = [
      { ...warning(ids[0]), key: 'session:a' },
      { ...warning(ids[1]), key: 'session:b' },
      { ...warning(ids[2]), key: 'session:a' }
    ]
    b.at(1000, { findings, tagged: new Set(ids.slice(0, 3)) })
    b.at(1100)
    b.at(1200)
    expect(b.sent().map((n) => n.ref)).toEqual([ids[0], ids[1]])
  })

  it('sends no notice for a finding that left the bench’s set before its turn', () => {
    const b = bench({ busy: true })
    b.at(1000, { findings: [warning(FINDING)], tagged: new Set([FINDING]) })
    // The part was taken off while a notice was in flight.
    b.at(2000, { findings: [], busy: false })
    b.at(3000)
    expect(b.sent()).toEqual([])
  })

  it('keys a stop by its run, as the server does: two runs inside 2 s are both told', () => {
    const b = bench()
    b.at(1000, { stopped: RUN })
    b.at(1000 + BENCH_NOTICE_DEBOUNCE_MS / 2, { stopped: uuid(51) })
    expect(b.sent().map((n) => n.ref)).toEqual([RUN, uuid(51)])
  })
})

describe('planBenchNotices — stopped and opened', () => {
  it('emits `stopped` with the run id, once', () => {
    const b = bench()
    expect(b.at(1000, { stopped: RUN }).send).toEqual({ kind: 'bench', event: 'stopped', ref: RUN })
    b.at(2000)
    b.at(3000, { stopped: uuid(51) })
    expect(b.sent().map((n) => [n.event, n.ref])).toEqual([
      ['stopped', RUN],
      ['stopped', uuid(51)]
    ])
  })

  it('emits `opened` for an opened run, and none for opening it again', () => {
    const b = bench()
    expect(b.at(1000, { opened: RUN }).send).toEqual({ kind: 'bench', event: 'opened', ref: RUN })
    b.at(2000, { opened: null })
    b.at(3000, { opened: RUN })
    b.at(4000, { opened: uuid(51) })
    expect(b.sent().map((n) => [n.event, n.ref])).toEqual([
      ['opened', RUN],
      ['opened', uuid(51)]
    ])
  })

  it('tells a run that stopped and was then opened as two events', () => {
    const b = bench()
    b.at(1000, { stopped: RUN })
    b.at(2000, { opened: RUN })
    expect(b.sent().map((n) => n.event)).toEqual(['stopped', 'opened'])
  })
})

describe('planBenchNotices — the sidebar and the one flight', () => {
  it('emits nothing with the sidebar closed and keeps nothing for later', () => {
    const b = bench({ sidebarOpen: false, items: [part(GRIP)] })
    b.at(1000, {
      findings: [warning(FINDING)],
      tagged: new Set([FINDING]),
      stopped: RUN,
      opened: RUN,
      items: [part(GRIP), part(ELBOW)]
    })
    b.at(4000)
    b.at(5000, { sidebarOpen: true })
    b.at(60_000)
    expect(b.sent()).toEqual([])
  })

  it('sends one notice at a time, the next when the flight is over', () => {
    const b = bench()
    const first = b.at(1000, {
      stopped: RUN,
      opened: RUN,
      findings: [warning(FINDING)],
      tagged: new Set([FINDING])
    })
    expect(first.send?.event).toBe('stopped')
    expect(b.at(1100, { busy: true }).send).toBeNull()
    expect(b.at(1200).send).toBeNull()
    expect(b.at(2000, { busy: false }).send?.event).toBe('opened')
    expect(b.at(2100, { busy: true }).send).toBeNull()
    expect(b.at(3000, { busy: false }).send?.event).toBe('finding')
    expect(b.at(4000).send).toBeNull()
    expect(b.sent()).toHaveLength(3)
  })

  it('holds a notice that comes due during a flight', () => {
    const b = bench({ busy: true })
    expect(b.at(1000, { stopped: RUN }).send).toBeNull()
    expect(b.at(2000, { busy: false }).send).toEqual({ kind: 'bench', event: 'stopped', ref: RUN })
  })

  it('drops what waits when the sidebar closes', () => {
    const b = bench({ busy: true })
    b.at(1000, { stopped: RUN })
    b.at(2000, { sidebarOpen: false })
    b.at(3000, { sidebarOpen: true, busy: false })
    expect(b.sent()).toEqual([])
  })

  it('keeps at most eight notices waiting behind a flight', () => {
    const ids = Array.from({ length: 20 }, (_, i) => uuid(100 + i))
    const b = bench({ busy: true })
    // Each raised by its own live session: no two share the server's debounce key.
    const findings = ids.map((id) => ({ ...warning(id), key: `session:${id}` }))
    b.at(1000, { findings, tagged: new Set(ids) })
    for (let t = 0; t < 30; t += 1) b.at(2000 + t, { busy: false })
    expect(b.sent().map((n) => n.ref)).toEqual(ids.slice(0, 8))
  })

  it('puts only the kind, the event and an id into a notice', () => {
    const b = bench()
    b.at(1000, { items: [robot(ROBOT)], stopped: RUN })
    b.at(4000)
    for (const notice of b.sent())
      expect(Object.keys(notice).sort()).toEqual(['event', 'kind', 'ref'])
    expect(b.sent()).toHaveLength(2)
  })

  it('does not change the memory it was given', () => {
    const start = planBenchNotices(null, look(), 0).memory
    const frozen = JSON.stringify([start.items, start.adds, start.waiting])
    planBenchNotices(start, look({ items: [part(ELBOW)], stopped: RUN, busy: true }), 1000)
    expect(JSON.stringify([start.items, start.adds, start.waiting])).toBe(frozen)
    expect(start.runs.size).toBe(0)
  })
})
