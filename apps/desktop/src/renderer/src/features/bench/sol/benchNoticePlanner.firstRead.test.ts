// SOLUSDEV-330 P2 fixes (DA1): the bench's first completed findings read is its starting state,
// not news (live-bench.md Appendix D). The findings of a restored bench load after the first look,
// and their tags one render later still: none of them is told. A finding that appears after that
// first read is told as before.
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
const ELBOW = uuid(2)
const WRIST = uuid(3)
const OLD = uuid(70)
const OLDER = uuid(71)
const NEW = uuid(72)

const part = (id: string): BenchItem => ({ id, kind: 'part', via: 'menu', added_at: 1 })
const warning = (id: string): BenchNoticeSnapshot['findings'][number] => ({
  id,
  severity: 'warning'
})
const finding = (ref: string): BenchNotice => ({ kind: 'bench', event: 'finding', ref })
const added = (ref: string): BenchNotice => ({ kind: 'bench', event: 'added', ref })
/** A warning finding naming one part on the bench. */
const on = (id: string, partId: string): BenchNoticeSnapshot['findings'][number] => ({
  ...warning(id),
  parts: [partId]
})

/** A restored bench as the screen first sees it: its parts and findings are not read yet. */
const restored = (over: Partial<BenchNoticeSnapshot> = {}): BenchNoticeSnapshot => ({
  scope: 'ana/project',
  since: 100,
  items: [part(ELBOW)],
  findings: [],
  tagged: new Set(),
  sidebarOpen: true,
  stopped: null,
  opened: null,
  starting: false,
  busy: false,
  settled: false,
  ...over
})

/** Feeds looks one after the other, each with the memory the last plan left. */
function bench(first: Partial<BenchNoticeSnapshot> = {}): {
  at: (now: number, over?: Partial<BenchNoticeSnapshot>) => BenchNoticePlan
  sent: () => BenchNotice[]
  memory: () => BenchNoticeMemory | null
} {
  let memory: BenchNoticeMemory | null = null
  let last = restored(first)
  const sent: BenchNotice[] = []
  const at = (now: number, over: Partial<BenchNoticeSnapshot> = {}): BenchNoticePlan => {
    last = { ...last, ...over }
    const plan = planBenchNotices(memory, last, now)
    memory = plan.memory
    if (plan.send) sent.push(plan.send)
    return plan
  }
  at(0)
  return { at, sent: () => sent, memory: () => memory }
}

describe('planBenchNotices: the findings a bench is found with', () => {
  it('tells nothing about the findings of the first read, whose tags arrive after it', () => {
    const b = bench()
    // The part views and the findings answer: the read is complete, the tags are not set yet.
    expect(b.at(1000, { findings: [warning(OLD)], settled: true }).send).toBeNull()
    // One render later the tags are there.
    expect(b.at(1001, { tagged: new Set([OLD]) }).send).toBeNull()
    b.at(60_000)
    expect(b.sent()).toEqual([])
    expect(b.memory()?.waiting).toEqual([])
  })

  it('tells a finding that appears after the first read', () => {
    const b = bench()
    b.at(1000, { findings: [warning(OLD)], settled: true })
    b.at(1001, { tagged: new Set([OLD]) })

    const news = b.at(5000, {
      findings: [warning(OLD), warning(NEW)],
      tagged: new Set([OLD, NEW])
    })
    expect(news.send).toEqual(finding(NEW))
    expect(b.sent()).toEqual([finding(NEW)])
  })

  it('counts findings listed and tagged before the read is complete as found too', () => {
    // Two robots: the first robot's findings answer and are tagged while the second still loads.
    const b = bench()
    expect(
      b.at(1000, { findings: [warning(OLD)], tagged: new Set([OLD]), settled: false }).send
    ).toBeNull()
    expect(
      b.at(2000, {
        findings: [warning(OLD), warning(OLDER)],
        tagged: new Set([OLD]),
        settled: true
      }).send
    ).toBeNull()
    b.at(2001, { tagged: new Set([OLD, OLDER]) })
    b.at(60_000)
    expect(b.sent()).toEqual([])
  })

  it('tells nothing while the read has not completed, however long that takes', () => {
    const b = bench()
    b.at(1000, { findings: [warning(OLD)], tagged: new Set([OLD]) })
    b.at(120_000)
    expect(b.sent()).toEqual([])
    // A read that failed and then succeeds is the first completed one: still the starting state.
    b.at(121_000, { findings: [warning(OLD), warning(OLDER)], settled: true })
    b.at(121_001, { tagged: new Set([OLD, OLDER]) })
    expect(b.sent()).toEqual([])
  })
})

describe('planBenchNotices: after the first read', () => {
  it('does not tell the older finding of a part that is added after the first read', () => {
    const b = bench({ settled: true, parts: [ELBOW] })
    b.at(1000, {
      items: [part(ELBOW), part(WRIST)],
      parts: [ELBOW, WRIST],
      findings: [on(OLD, WRIST)],
      tagged: new Set([OLD]),
      starting: true
    })
    b.at(2000, { starting: false })
    b.at(60_000)
    expect(b.sent()).toEqual([added(WRIST)])
  })

  it("takes another project's first read as found again", () => {
    const b = bench({ settled: true })
    b.at(1000, { scope: 'ana/other', settled: false })
    b.at(2000, { findings: [warning(OLD)], settled: true })
    b.at(2001, { tagged: new Set([OLD]) })
    expect(b.sent()).toEqual([])
    b.at(3000, { findings: [warning(OLD), warning(NEW)], tagged: new Set([OLD, NEW]) })
    expect(b.sent()).toEqual([finding(NEW)])
  })
})

describe('planBenchNotices: a part that joins the bench', () => {
  it('tells the findings open on a part that joins as the starting state: added first, once', () => {
    const NEWER = uuid(73)
    const b = bench({ settled: true, parts: [ELBOW], findings: [on(OLD, ELBOW)] })
    b.at(1, { tagged: new Set([OLD]) })
    // The person adds the wrist; its part view and its findings are read in the same look.
    const three = [on(uuid(80), WRIST), on(uuid(81), WRIST), on(uuid(82), WRIST)]
    b.at(1000, {
      items: [part(ELBOW), { ...part(WRIST), added_at: 1000 }],
      parts: [ELBOW, WRIST],
      findings: [on(OLD, ELBOW), ...three],
      tagged: new Set([OLD, ...three.map((f) => f.id)])
    })
    // One read later a fourth finding appears on the wrist, before the added notice is due.
    const fourth = [on(OLD, ELBOW), ...three, on(NEWER, WRIST)]
    expect(b.at(2000, { findings: fourth, tagged: new Set(fourth.map((f) => f.id)) }).send).toBe(
      null
    )
    const due = b.at(4000)
    expect(due.send).toEqual(added(WRIST))
    // The finding waits behind the added notice in flight, then goes once.
    b.at(4001, { busy: true })
    expect(b.at(4002, { busy: false }).send).toEqual(finding(NEWER))
    b.at(60_000)
    expect(b.sent()).toEqual([added(WRIST), finding(NEWER)])
  })

  it('folds the findings of a part whose findings are still being read when it joins', () => {
    const b = bench({ settled: true, parts: [ELBOW] })
    // A part of its own robot: the read of its root starts, nothing is listed meanwhile.
    b.at(1000, { items: [part(ELBOW), part(WRIST)], parts: [ELBOW, WRIST], settled: false })
    b.at(1500, { findings: [on(OLD, WRIST)], settled: true })
    b.at(1501, { tagged: new Set([OLD]) })
    b.at(60_000)
    expect(b.sent()).toEqual([added(WRIST)])
  })

  it('folds them again when a part taken off comes back', () => {
    const b = bench({ settled: true, parts: [ELBOW, WRIST] })
    b.at(1000, { items: [part(ELBOW)], parts: [ELBOW] })
    b.at(5000, {
      items: [part(ELBOW), { ...part(WRIST), added_at: 5000 }],
      parts: [ELBOW, WRIST],
      findings: [on(OLD, WRIST)],
      tagged: new Set([OLD])
    })
    b.at(60_000)
    expect(b.sent()).toEqual([added(WRIST)])
  })
})

describe('planBenchNotices: a robot that becomes whole on the bench (entry 405)', () => {
  const ROBOT = uuid(1)
  const picked: BenchItem = {
    id: ROBOT,
    kind: 'robot',
    part_ids: [ELBOW],
    via: 'menu',
    added_at: 1
  }
  const whole: BenchItem = { id: ROBOT, kind: 'robot', via: 'menu', added_at: 1 }
  /** A warning about the robot itself: in the bench's set only while the robot is whole. */
  const ofRobot = (id: string): BenchNoticeSnapshot['findings'][number] => ({
    ...warning(id),
    parts: [ELBOW],
    viaRoot: ROBOT
  })
  const pickedBench = (): ReturnType<typeof bench> =>
    bench({ settled: true, items: [picked], parts: [ELBOW], wholeRoots: [] })
  /** Looks long after, one per notice that may still wait. */
  const drain = (b: ReturnType<typeof bench>): void => {
    for (let t = 0; t < 4; t += 1) b.at(60_000 + t * 20_000)
  }

  it('takes the robot-level findings it brings as its starting state, never as news', () => {
    const b = pickedBench()
    b.at(1)
    b.at(1000, { items: [whole], wholeRoots: [ROBOT], findings: [ofRobot(OLD)] })
    b.at(1001, { tagged: new Set([OLD]) })
    drain(b)
    expect(b.sent()).toEqual([added(ROBOT)])
    expect(b.memory()?.tagged.has(OLD)).toBe(true)
  })

  it('folds them while the whole robot’s findings are still being read', () => {
    const b = pickedBench()
    b.at(1)
    b.at(1000, { items: [whole], wholeRoots: [ROBOT], settled: false })
    b.at(1500, { findings: [ofRobot(OLD)], settled: true })
    b.at(1501, { tagged: new Set([OLD]) })
    drain(b)
    expect(b.sent()).toEqual([added(ROBOT)])
  })

  it('still tells a robot-level finding raised after it became whole', () => {
    const b = pickedBench()
    b.at(1)
    b.at(1000, { items: [whole], wholeRoots: [ROBOT], findings: [ofRobot(OLD)] })
    b.at(1001, { tagged: new Set([OLD]) })
    b.at(5000, { findings: [ofRobot(OLD), ofRobot(NEW)], tagged: new Set([OLD, NEW]) })
    drain(b)
    expect(b.sent()).toEqual([added(ROBOT), finding(NEW)])
  })

  it('still tells a new finding naming a part already on the bench, in the look it becomes whole', () => {
    const b = pickedBench()
    b.at(1)
    b.at(1000, {
      items: [whole],
      wholeRoots: [ROBOT],
      findings: [on(NEW, ELBOW)],
      tagged: new Set([NEW])
    })
    drain(b)
    // The finding waits behind the added notice, then goes.
    expect(b.sent()).toEqual([added(ROBOT), finding(NEW)])
  })
})

describe('planBenchNotices: the tag scope', () => {
  it('does not tell a found finding when the tag scope starts again (a recording starts)', () => {
    const b = bench()
    b.at(1000, { findings: [warning(OLD)], settled: true })
    b.at(1001, { tagged: new Set([OLD]) })
    b.at(2000, { tagged: new Set() })
    b.at(2001, { tagged: new Set([OLD]) })
    expect(b.sent()).toEqual([])
  })
})
