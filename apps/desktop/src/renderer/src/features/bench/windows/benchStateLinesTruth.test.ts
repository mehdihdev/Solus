// SOLUSDEV-330 P2 fixes (entries 7 and 23): `in range` is said only for a `limit` or `warn`
// reference a server rule compares the value with (`judged`), and never while the findings could
// not be read. The desktop never compares a value with a bound itself.
import { describe, expect, it } from 'vitest'
import type { Finding } from '../../../lib/api/findings'
import type { PartSignal, PartViewBound } from '../benchScreen.types'
import type { CheckReference, PartCheck } from '../data/benchChecksApi'
import { stateLine, type Freshness } from './benchStateLines'

const PART = '00000000-0000-4000-8000-000000000012'
const FRESH: Freshness = { kind: 'fresh' }

const signal = (name: string, unit: string): PartSignal => ({
  deviceId: 'bus/elbow',
  signal: name,
  label: name,
  unit,
  display: 'plot',
  range: null,
  role: 'primary',
  live: true,
  commanded: null
})
const bound = (quantity: string, unit: string, hi: number): PartViewBound => ({
  slot: 'limit',
  quantity,
  channel: null,
  lo: null,
  hi,
  hz: null,
  unit,
  source: 'config'
})
/**
 * A checks-read reference; `judged` is the server's word (interface I1). The server marks a
 * reference judged only when it names one channel (session_checks.py), so the default is the
 * shape it sends: the channel named, with its quantity.
 */
const reference = (
  quantity: string,
  slot: CheckReference['slot'],
  judged?: boolean,
  channel: string | null = `elbow.${quantity}`
): CheckReference =>
  ({
    channel,
    quantity,
    slot,
    source: 'config',
    ...(judged === undefined ? {} : { judged })
  }) as CheckReference
const check = (references: CheckReference[]): PartCheck => ({
  part_id: PART,
  root_id: PART,
  channels: [],
  references,
  unmet: [],
  dropped: { off_unit: [], future: [] },
  rules_skipped: 0,
  truncated: false
})
const finding = (evidence: Record<string, unknown>, headline: string): Finding => ({
  id: 'f1',
  rule_id: 'current_over_rating',
  severity: 'warning',
  source: 'observer',
  status: 'open',
  headline,
  explanation: '',
  detail: null,
  subjects: [PART],
  evidence,
  count: 1,
  first_seen: '2026-11-18T10:00:00Z',
  last_seen: '2026-11-18T10:00:00Z',
  matrix_cell: null,
  domain: null,
  dismissed_until: null,
  created_at: '2026-11-18T10:00:00Z',
  updated_at: '2026-11-18T10:00:00Z'
})

const VOLTAGE = signal('elbow.voltage', 'V')
const POSITION = signal('elbow.position', 'deg')
const VOLTAGE_LIMIT = [bound('voltage', 'V', 12.6)]
const POSITION_LIMIT = [bound('position', 'deg', 90)]

describe('stateLine: in range only for a bound a rule judges', () => {
  it('is not checked yet for a voltage limit no rule compares the value with', () => {
    const listed = check([
      reference('voltage', 'limit', false),
      reference('voltage', 'warn', false)
    ])
    expect(stateLine(VOLTAGE, VOLTAGE_LIMIT, listed, [], FRESH)).toBe('voltage · not checked yet')
  })

  it('is in range for a judged position limit', () => {
    const judged = check([reference('position', 'limit', true)])
    expect(stateLine(POSITION, POSITION_LIMIT, judged, [], FRESH)).toBe('position · in range')
  })

  it('is in range for a judged warn reference', () => {
    const judged = check([reference('position', 'warn', true)])
    expect(stateLine(POSITION, POSITION_LIMIT, judged, [], FRESH)).toBe('position · in range')
  })

  it('reads a reference with no judged word as not judged', () => {
    const silent = check([reference('position', 'limit')])
    expect(stateLine(POSITION, POSITION_LIMIT, silent, [], FRESH)).toBe(
      'position · not checked yet'
    )
  })

  it('is not checked yet when only a judged nominal reference names the quantity', () => {
    const nominal = check([reference('position', 'nominal', true)])
    expect(stateLine(POSITION, POSITION_LIMIT, nominal, [], FRESH)).toBe(
      'position · not checked yet'
    )
  })
})

describe('stateLine: the judged reference names its channel (the server shape)', () => {
  it('is in range for a judged limit naming the shown channel', () => {
    const named = check([reference('position', 'limit', true, 'elbow.position')])
    expect(stateLine(POSITION, POSITION_LIMIT, named, [], FRESH)).toBe('position · in range')
  })

  it('is not checked yet when the judged reference names another channel', () => {
    const other = check([reference('position', 'limit', true, 'wrist.position')])
    expect(stateLine(POSITION, POSITION_LIMIT, other, [], FRESH)).toBe('position · not checked yet')
    const current = check([reference('current', 'limit', true, 'elbow.current')])
    expect(stateLine(POSITION, POSITION_LIMIT, current, [], FRESH)).toBe(
      'position · not checked yet'
    )
  })

  it('is not checked yet beside an unmet channel need or a dropped signal', () => {
    const named = check([reference('position', 'limit', true)])
    const need = { rule_id: 'stall', kind: 'channel', name: 'elbow.position', set_in: null }
    const unmet: PartCheck = { ...named, unmet: [{ ...need, kind: 'channel', text: '' }] }
    expect(stateLine(POSITION, POSITION_LIMIT, unmet, [], FRESH)).toBe('position · not checked yet')
    const dropped = { ...named, dropped: { off_unit: ['elbow.position'], future: [] } }
    expect(stateLine(POSITION, POSITION_LIMIT, dropped, [], FRESH)).toBe(
      'position · not checked yet'
    )
  })
})

describe('stateLine: findings that could not be read', () => {
  const judged = check([reference('position', 'limit', true)])

  it('never says in range while the findings are not known', () => {
    expect(stateLine(POSITION, POSITION_LIMIT, judged, [], FRESH, false)).toBe(
      'position · not checked yet'
    )
  })

  it('still says in range once the findings were read', () => {
    expect(stateLine(POSITION, POSITION_LIMIT, judged, [], FRESH, true)).toBe('position · in range')
  })

  it('still gives the headline of a finding that was read', () => {
    const named = finding({ channel: 'elbow.position' }, 'elbow over its limit')
    expect(stateLine(POSITION, POSITION_LIMIT, judged, [named], FRESH, false)).toBe(
      'elbow over its limit'
    )
  })

  it('keeps the freshness lines while the findings are not known', () => {
    expect(stateLine(POSITION, POSITION_LIMIT, judged, [], { kind: 'none' }, false)).toBe(
      'position · no data yet'
    )
  })
})
