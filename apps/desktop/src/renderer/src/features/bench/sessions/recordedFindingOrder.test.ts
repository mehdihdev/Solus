// SOLUSDEV-330 P5 (spec 1.15 V1 to V3): the session view's finding order and times, apart from
// the component that draws them (a component file exports components only). A finding's time is
// its first occurrence from `started_at`; the order is by that time, then id, none last.
import { describe, expect, it } from 'vitest'
import type { RunFindingRecord } from '../runs/runsApi'
import { LIST_STYLE, orderedFindings, recordedFindingTimes } from './recordedFindingOrder'

const RFO_STARTED = '2026-11-20T10:00:00.000Z'

const rfoFinding = (id: string, fromSeconds: number[]): RunFindingRecord => ({
  finding_id: id,
  rule_id: 'sensor_out_of_range',
  subjects: [],
  severity: 'warning',
  count: fromSeconds.length,
  first_seen: RFO_STARTED,
  last_seen: RFO_STARTED,
  occurrences: fromSeconds.map((s) => ({
    from_at: new Date(Date.parse(RFO_STARTED) + s * 1000).toISOString(),
    to_at: new Date(Date.parse(RFO_STARTED) + (s + 1) * 1000).toISOString()
  })) as RunFindingRecord['occurrences']
})

describe('recordedFindingOrder', () => {
  it("reads a finding's earliest occurrence from started_at, and none as null", () => {
    expect(recordedFindingTimes(rfoFinding('a', [30, 5]), RFO_STARTED)).toEqual({
      fromMs: 5000,
      toMs: 6000
    })
    expect(recordedFindingTimes(rfoFinding('b', []), RFO_STARTED)).toBeNull()
  })

  it('orders by first occurrence, then id, with no occurrence last', () => {
    const order = orderedFindings(
      [
        rfoFinding('none', []),
        rfoFinding('late', [40]),
        rfoFinding('b', [5]),
        rfoFinding('a', [5])
      ],
      RFO_STARTED
    ).map((f) => f.finding_id)
    expect(order).toEqual(['a', 'b', 'late', 'none'])
  })

  it('lays the list out without bullets', () => {
    expect(LIST_STYLE).toEqual({ listStyle: 'none', margin: 0, padding: 0 })
  })
})
