// SOLUSDEV-330 P2 fixes round 4 (entry 401): a notice's hold-back window is claimed when the
// server ACCEPTS the notice, from the time of acceptance, never when it is planned
// (live-bench.md Appendix D; API-implementation.md §11, "Debounce"). While a notice is in flight
// the notices of its key wait; when it is accepted they count as told, when it is not sent or is
// refused they go.
import { describe, expect, it } from 'vitest'
import type { BenchNotice } from '@solus/shared-types'
import {
  BENCH_NOTICE_FINDING_DEBOUNCE_MS,
  claimBenchNoticeWindow,
  planBenchNotices,
  type BenchNoticeMemory,
  type BenchNoticePlan,
  type BenchNoticeSnapshot
} from './benchNoticePlanner'

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const A = uuid(70)
const B = uuid(71)
const C = uuid(72)
const D = uuid(73)

const warning = (id: string): BenchNoticeSnapshot['findings'][number] => ({
  id,
  severity: 'warning'
})
const finding = (ref: string): BenchNotice => ({ kind: 'bench', event: 'finding', ref })

const look = (over: Partial<BenchNoticeSnapshot> = {}): BenchNoticeSnapshot => ({
  scope: 'ana/project',
  since: 100,
  items: [],
  findings: [],
  tagged: new Set(),
  sidebarOpen: true,
  stopped: null,
  opened: null,
  starting: false,
  busy: false,
  settled: true,
  ...over
})

/** Feeds looks one after the other. A sent notice is answered by `answer` only: the test says
 *  when, and whether, the server accepted it. */
function bench(): {
  at: (now: number, over?: Partial<BenchNoticeSnapshot>) => BenchNoticePlan
  answer: (accepted: boolean, at: number) => void
  sent: () => BenchNotice[]
} {
  let memory: BenchNoticeMemory | null = null
  let last = look()
  let flying: BenchNoticePlan['claim'] = null
  const sent: BenchNotice[] = []
  const at = (now: number, over: Partial<BenchNoticeSnapshot> = {}): BenchNoticePlan => {
    last = { ...last, ...over, busy: flying !== null }
    const plan = planBenchNotices(memory, last, now)
    memory = plan.memory
    if (plan.send) {
      sent.push(plan.send)
      flying = plan.claim
    }
    return plan
  }
  const answer = (accepted: boolean, when: number): void => {
    if (accepted && memory !== null && flying !== null)
      memory = claimBenchNoticeWindow(memory, flying, when)
    flying = null
  }
  at(0)
  return { at, answer, sent: () => sent }
}

const tagged = (...ids: string[]): Partial<BenchNoticeSnapshot> => ({
  findings: ids.map(warning),
  tagged: new Set(ids)
})

describe('planBenchNotices: the window is claimed at acceptance (entry 401)', () => {
  it('lets the next finding of the key go when the first was not sent or was refused', () => {
    const b = bench()
    expect(b.at(1000, tagged(A)).send).toEqual(finding(A))
    // A waited behind a live turn and was dropped (its part taken off), or the server refused it.
    b.answer(false, 2000)
    b.at(2000, tagged())
    expect(b.at(4000, tagged(B)).send).toEqual(finding(B))
  })

  it('keeps a finding of the same key waiting while one is in flight, and sends it on a refusal', () => {
    const b = bench()
    b.at(1000, tagged(A))
    expect(b.at(2000, tagged(A, B)).send).toBeNull()
    b.answer(false, 3000)
    expect(b.at(3000).send).toEqual(finding(B))
  })

  it('counts what waited as told when the notice in flight is accepted', () => {
    const b = bench()
    b.at(1000, tagged(A))
    b.at(2000, tagged(A, B))
    b.answer(true, 2500)
    b.at(2500)
    b.at(60_000)
    expect(b.sent()).toEqual([finding(A)])
  })

  it('holds the key back for the server window counted from acceptance, not from planning', () => {
    const b = bench()
    b.at(1000, tagged(A))
    // A waited 10 s behind a live turn before the server accepted it.
    b.answer(true, 11_000)
    expect(b.at(20_000, tagged(A, C)).send).toBeNull()
    expect(b.at(11_000 + BENCH_NOTICE_FINDING_DEBOUNCE_MS - 1).send).toBeNull()
    expect(b.at(11_000 + BENCH_NOTICE_FINDING_DEBOUNCE_MS + 1, tagged(A, C, D)).send).toEqual(
      finding(D)
    )
    expect(b.sent()).toEqual([finding(A), finding(D)])
  })

  it('names the window to claim with the plan, and claims it for the bench it was planned on', () => {
    const plan = planBenchNotices(planBenchNotices(null, look(), 0).memory, look(tagged(A)), 1000)
    expect(plan.claim).toEqual({
      scope: 'ana/project',
      window: 'finding|project',
      span: BENCH_NOTICE_FINDING_DEBOUNCE_MS
    })
    expect(plan.memory.windows.size).toBe(0)
    const { claim } = plan
    if (claim === null) throw new Error('the plan named no window')
    const claimed = claimBenchNoticeWindow(plan.memory, claim, 5000)
    expect(claimed.windows.get('finding|project')).toBe(5000 + BENCH_NOTICE_FINDING_DEBOUNCE_MS)
    expect(plan.memory.windows.size).toBe(0)
    const elsewhere = { ...plan.memory, scope: 'ana/other' }
    expect(claimBenchNoticeWindow(elsewhere, claim, 5000)).toBe(elsewhere)
  })
})
