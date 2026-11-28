// SOLUSDEV-330 P2 fixes R7 (entry 701): a part's findings count as read on the bench only through a
// read issued after the part joined it (live-bench.md Appendix D). A read the bench still holds
// from before the join (the bench was emptied and the robot comes back, or a part joins a robot
// already read) is not that part's first read: what the next read brings open on it is its
// starting state, never news. Issue times and join times are on the client's clock only.
import { describe, expect, it } from 'vitest'
import type { BenchNotice } from '@solus/shared-types'
import type { BenchItem } from '../benchScreen.types'
import {
  planBenchNotices,
  type BenchNoticeMemory,
  type BenchNoticePlan,
  type BenchNoticeSnapshot
} from './benchNoticePlanner'

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const ROBOT = uuid(1)
const SERVO1 = uuid(2)
const SERVO3 = uuid(3)
const OPEN = [uuid(80), uuid(81), uuid(82)]
const NEW = uuid(90)

const part = (id: string, addedAt = 1): BenchItem => ({
  id,
  kind: 'part',
  via: 'menu',
  added_at: addedAt
})
/** A warning finding naming one part on the bench. */
const on = (id: string, partId: string): BenchNoticeSnapshot['findings'][number] => ({
  id,
  severity: 'warning',
  parts: [partId]
})
const finding = (ref: string): BenchNotice => ({ kind: 'bench', event: 'finding', ref })
const added = (ref: string): BenchNotice => ({ kind: 'bench', event: 'added', ref })

/** Feeds looks one after the other, each with the memory the last plan left. `shownAt` is the
 *  look's own time unless a look says otherwise. */
function bench(first: Partial<BenchNoticeSnapshot>): {
  at: (now: number, over?: Partial<BenchNoticeSnapshot>) => BenchNoticePlan
  sent: () => BenchNotice[]
  memory: () => BenchNoticeMemory | null
} {
  let memory: BenchNoticeMemory | null = null
  let last: BenchNoticeSnapshot = {
    scope: 'ana/project',
    since: 0,
    items: [],
    findings: [],
    tagged: new Set(),
    sidebarOpen: true,
    stopped: null,
    opened: null,
    starting: false,
    busy: false,
    settled: true,
    ...first
  }
  const sent: BenchNotice[] = []
  const at = (now: number, over: Partial<BenchNoticeSnapshot> = {}): BenchNoticePlan => {
    last = { ...last, shownAt: now, ...over }
    const plan = planBenchNotices(memory, last, now)
    memory = plan.memory
    if (plan.send) sent.push(plan.send)
    return plan
  }
  at(0)
  return { at, sent: () => sent, memory: () => memory }
}

/** Looks long after, one per notice that may still wait. */
const drain = (b: ReturnType<typeof bench>): void => {
  for (let t = 0; t < 4; t += 1) b.at(60_000 + t * 20_000)
}

/** The fake arm was on the bench and read at 10; the bench was then emptied. */
function emptiedBench(): ReturnType<typeof bench> {
  const b = bench({ items: [part(SERVO1)], parts: [SERVO1], readAt: 10 })
  b.at(1000, { items: [], parts: [] })
  return b
}

describe('planBenchNotices: a part whose first read was issued before it joined', () => {
  it('is not read through the held read; the read issued after its join folds what is open', () => {
    const b = emptiedBench()
    // Servo 3 is added alone; the held read of its robot (issued at 10) is served at once.
    b.at(5000, { items: [part(SERVO3, 5000)], parts: [SERVO3] })
    expect(b.memory()?.read.has(SERVO3)).toBe(false)
    // The read the add issued lands: three findings open on servo 3, one raised before the add.
    const three = OPEN.map((id) => on(id, SERVO3))
    b.at(5400, { findings: three, tagged: new Set(OPEN), readAt: 5001 })
    expect(b.memory()?.read.has(SERVO3)).toBe(true)
    drain(b)
    expect(b.sent()).toEqual([added(SERVO3)])
  })

  it('tells a finding first seen in a later read once, after the added notice', () => {
    const b = emptiedBench()
    b.at(5000, { items: [part(SERVO3, 5000)], parts: [SERVO3] })
    const three = OPEN.map((id) => on(id, SERVO3))
    b.at(5400, { findings: three, tagged: new Set(OPEN), readAt: 5001 })
    const four = [...three, on(NEW, SERVO3)]
    b.at(7000, { findings: four, tagged: new Set([...OPEN, NEW]), readAt: 6900 })
    drain(b)
    expect(b.sent()).toEqual([added(SERVO3), finding(NEW)])
  })

  it('folds what a part joining a robot already read brings in the next read', () => {
    const b = bench({ items: [part(SERVO1)], parts: [SERVO1], readAt: 10 })
    b.at(1000)
    // Servo 3 joins; the robot's read from 10 still stands, and lists nothing on servo 3.
    b.at(5000, { items: [part(SERVO1), part(SERVO3, 5000)], parts: [SERVO1, SERVO3] })
    b.at(5400, { findings: [on(OPEN[0], SERVO3)], tagged: new Set([OPEN[0]]), readAt: 5000 })
    drain(b)
    expect(b.sent()).toEqual([added(SERVO3)])
  })

  it('takes a read issued in the same instant as the join as issued after it', () => {
    const b = emptiedBench()
    b.at(5000, { items: [part(SERVO3, 5000)], parts: [SERVO3], readAt: 5000 })
    expect(b.memory()?.read.has(SERVO3)).toBe(true)
  })

  it('reads nothing while no read has been issued', () => {
    const b = bench({ items: [part(SERVO1)], parts: [SERVO1], readAt: null })
    b.at(1000)
    expect(b.memory()?.read.size).toBe(0)
  })

  it('reads a part afresh when it is taken off and put back', () => {
    const b = bench({ items: [part(SERVO1), part(SERVO3)], parts: [SERVO1, SERVO3], readAt: 10 })
    b.at(1000, { items: [part(SERVO1)], parts: [SERVO1] })
    b.at(5000, { items: [part(SERVO1), part(SERVO3, 5000)], parts: [SERVO1, SERVO3] })
    expect(b.memory()?.read.has(SERVO3)).toBe(false)
    b.at(5400, { findings: [on(OPEN[0], SERVO3)], tagged: new Set([OPEN[0]]), readAt: 5100 })
    drain(b)
    expect(b.sent()).toEqual([added(SERVO3)])
  })
})

describe('planBenchNotices: a robot that becomes whole after its last read', () => {
  it('folds the robot-level findings the read issued after it became whole brings', () => {
    const picked: BenchItem = {
      id: ROBOT,
      kind: 'robot',
      part_ids: [SERVO1],
      via: 'menu',
      added_at: 1
    }
    const whole: BenchItem = { id: ROBOT, kind: 'robot', via: 'menu', added_at: 1 }
    const b = bench({ items: [picked], parts: [SERVO1], wholeRoots: [], readAt: 10 })
    b.at(1000)
    b.at(5000, { items: [whole], wholeRoots: [ROBOT] })
    expect(b.memory()?.wholeRead.has(ROBOT)).toBe(false)
    const ofRobot = { id: OPEN[0], severity: 'warning', parts: [SERVO1], viaRoot: ROBOT }
    b.at(5400, { findings: [ofRobot], tagged: new Set([OPEN[0]]), readAt: 5001 })
    drain(b)
    expect(b.sent()).toEqual([added(ROBOT)])
  })
})
