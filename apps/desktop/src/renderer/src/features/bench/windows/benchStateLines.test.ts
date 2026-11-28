// SOLUSDEV-330 P2-17: a window's state, band and limits lines (live-bench.md §6, "State line",
// "Source words", "Limits line"). Drawn from the checks read and open findings only.
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'
import type { Finding } from '../../../lib/api/findings'
import type { PartSignal, PartViewBound } from '../benchScreen.types'
import type { CheckReference, PartCheck } from '../data/benchChecksApi'
import {
  bandFor,
  bandLine,
  findingNamesChannel,
  formatAmount,
  freshnessOf,
  limitsLine,
  stateLine,
  type Freshness
} from './benchStateLines'

const PART = '00000000-0000-4000-8000-000000000012'
const FRESH: Freshness = { kind: 'fresh' }

const signal = (name = 'elbow.position', extra: Partial<PartSignal> = {}): PartSignal => ({
  deviceId: 'bus/elbow',
  signal: name,
  label: 'Position',
  unit: 'deg',
  display: 'plot',
  range: null,
  role: 'primary',
  live: true,
  commanded: null,
  ...extra
})
const bound = (extra: Partial<PartViewBound> = {}): PartViewBound => ({
  slot: 'limit',
  quantity: 'position',
  channel: null,
  lo: -90,
  hi: 90,
  hz: null,
  unit: 'deg',
  source: 'definition',
  ...extra
})
/** A reference a server rule compares the value with (interface I1, `judged`). */
const judged = (ref: Omit<CheckReference, 'judged'>): CheckReference => ({ ...ref, judged: true })
/** The server marks a reference judged only when it names one channel (with its quantity). */
const ELBOW_POSITION = { channel: 'elbow.position', quantity: 'position' } as const
const check = (extra: Partial<PartCheck> = {}): PartCheck => ({
  part_id: PART,
  root_id: PART,
  channels: [{ name: 'elbow.position', unit: 'deg' }],
  references: [
    judged({ channel: 'elbow.position', quantity: 'position', slot: 'limit', source: 'definition' })
  ],
  unmet: [],
  dropped: { off_unit: [], future: [] },
  rules_skipped: 0,
  truncated: false,
  ...extra
})
const finding = (evidence: Record<string, unknown>, headline = 'elbow drifts'): Finding => ({
  id: 'f1',
  rule_id: 'position_drift',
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

describe('freshnessOf', () => {
  it('is none before anything arrived, fresh inside 3 s and stale after', () => {
    expect(freshnessOf(null, 10_000)).toEqual({ kind: 'none' })
    expect(freshnessOf(9_000, 10_000)).toEqual({ kind: 'fresh' })
    expect(freshnessOf(6_000, 10_000)).toEqual({ kind: 'stale', ms: 4_000 })
  })
})

describe('stateLine', () => {
  it("gives the open finding's headline, on one line, when a finding names the channel", () => {
    const named = finding({ channel: 'elbow.position' }, 'elbow  drifts\nby 4°')
    expect(stateLine(signal(), [bound()], check(), [named], FRESH)).toBe('elbow drifts by 4°')
  })

  it('reads a finding naming the channel in its channels list, and ignores one naming another', () => {
    const listed = finding({ channels: ['elbow.current', 'elbow.position'] })
    expect(stateLine(signal(), [bound()], check(), [listed], FRESH)).toBe('elbow drifts')
    const other = finding({ channel: 'elbow.current' })
    expect(stateLine(signal(), [bound()], check(), [other], FRESH)).toBe('position · in range')
  })

  it('is in range only when the check lists a limit or warn reference and nothing is unmet', () => {
    expect(stateLine(signal(), [bound()], check(), [], FRESH)).toBe('position · in range')
    const warn = check({
      references: [judged({ ...ELBOW_POSITION, slot: 'warn', source: 'config' })]
    })
    expect(stateLine(signal(), [bound()], warn, [], FRESH)).toBe('position · in range')
  })

  it('is not checked yet for a live part with no check yet', () => {
    expect(stateLine(signal(), [bound()], undefined, [], FRESH)).toBe('position · not checked yet')
  })

  it('is not checked yet with an unmet row for the channel', () => {
    const unmet = check({
      unmet: [
        {
          rule_id: 'position_drift',
          kind: 'channel',
          name: 'position',
          set_in: null,
          text: 'A position channel.'
        }
      ]
    })
    expect(stateLine(signal(), [bound()], unmet, [], FRESH)).toBe('position · not checked yet')
  })

  it('is not checked yet with a limit in the view that the check does not list', () => {
    const nominalOnly = check({
      references: [
        { channel: null, quantity: 'position', slot: 'nominal', source: 'measured', judged: false }
      ]
    })
    expect(stateLine(signal(), [bound()], nominalOnly, [], FRESH)).toBe(
      'position · not checked yet'
    )
  })

  it('is not checked yet while the channel is among the dropped ones', () => {
    const dropped = check({ dropped: { off_unit: ['elbow.position'], future: [] } })
    expect(stateLine(signal(), [bound()], dropped, [], FRESH)).toBe('position · not checked yet')
  })

  it('reads the last data when stale and no data yet when nothing arrived', () => {
    const stale: Freshness = { kind: 'stale', ms: 4_000 }
    expect(stateLine(signal(), [bound()], check(), [], stale)).toBe('position · last data 4 s ago')
    expect(stateLine(signal(), [bound()], check(), [], { kind: 'none' })).toBe(
      'position · no data yet'
    )
  })

  it('reads no limit set when the part view has no limit for the quantity', () => {
    const current = bound({ quantity: 'current', lo: null, hi: 1.2, unit: 'A' })
    expect(stateLine(signal(), [], check(), [], FRESH)).toBe('position · no limit set')
    expect(stateLine(signal(), [current], check(), [], FRESH)).toBe('position · no limit set')
  })

  it('takes no value: nothing in the module compares a value with a bound', () => {
    expect(stateLine.length).toBe(5)
    const source = fs.readFileSync(
      path.join(path.dirname(fileURLToPath(import.meta.url)), 'benchStateLines.ts'),
      'utf8'
    )
    expect(source).not.toMatch(/\.(lo|hi)\s*[<>]/)
    expect(source).not.toMatch(/[<>]=?\s*[\w.]+\.(lo|hi)\b/)
  })
})

// The evidence the server's range rules write (packages/api/.../findings/rules): no `channel`.
const OUT_OF_RANGE = {
  position: 97,
  bound: 90,
  side: 'hi',
  bounds_source: 'definition',
  commanded: 80,
  tolerance: 2,
  unit: 'deg',
  samples: 6
}
const OVER_RATING = {
  current_a: 1.6,
  bound: 1.2,
  limit: 1.2,
  bounds_source: 'definition',
  unit: 'A',
  samples: 4
}
const TO_LIMIT = {
  quantity: 'temperature',
  value: 61,
  limit: 70,
  bound: 70,
  bounds_source: 'definition',
  seconds_to_limit: 40,
  unit: 'C',
  samples: 30
}

describe('findingNamesChannel', () => {
  it('matches evidence.channel or evidence.channels when the evidence has them', () => {
    expect(findingNamesChannel(finding({ channel: 'a.b' }), 'a.b')).toBe(true)
    expect(findingNamesChannel(finding({ channels: ['a.b'] }), 'a.b')).toBe(true)
    expect(findingNamesChannel(finding({}), 'a.b')).toBe(false)
    expect(findingNamesChannel(finding({ channels: 'a.b' }), 'a.b')).toBe(false)
    expect(
      findingNamesChannel(finding({ channel: 'elbow.current', position: 1 }), 'elbow.position')
    ).toBe(false)
  })

  it("matches the channel's quantity when the evidence names no channel", () => {
    expect(findingNamesChannel(finding(OUT_OF_RANGE), 'elbow.position')).toBe(true)
    expect(findingNamesChannel(finding(OUT_OF_RANGE), 'elbow.commanded_position')).toBe(true)
    expect(findingNamesChannel(finding({ commanded: 80 }), 'elbow.position')).toBe(true)
    expect(findingNamesChannel(finding(OVER_RATING), 'elbow.current')).toBe(true)
    expect(findingNamesChannel(finding(OVER_RATING), 'elbow.position')).toBe(false)
    expect(findingNamesChannel(finding(TO_LIMIT), 'board.temperature')).toBe(true)
    expect(findingNamesChannel(finding({ quantity: 'voltage' }), 'board.temperature')).toBe(false)
    expect(findingNamesChannel(finding({ voltage: 6.1 }), 'rail.voltage')).toBe(true)
  })

  it('takes no ordinary evidence key for a quantity', () => {
    expect(findingNamesChannel(finding({ samples: 3 }), 'elbow.samples')).toBe(false)
    expect(findingNamesChannel(finding({}), 'elbow.constructor')).toBe(false)
    expect(findingNamesChannel(finding({}), 'elbow.toString')).toBe(false)
  })
})

describe('stateLine with the range rules', () => {
  const temperature = signal('board.temperature', { unit: 'C' })
  const tempLimit = bound({ quantity: 'temperature', lo: null, hi: 70, unit: 'C' })
  const tempCheck = check({
    // No rule compares a temperature with its limit (only the forecast reads it).
    references: [
      {
        channel: null,
        quantity: 'temperature',
        slot: 'limit',
        source: 'definition',
        judged: false
      }
    ]
  })
  const currentSignal = signal('elbow.current', { unit: 'A' })
  const currentLimit = bound({ quantity: 'current', lo: null, hi: 1.2, unit: 'A' })
  const currentCheck = check({
    references: [
      judged({ channel: 'elbow.current', quantity: 'current', slot: 'limit', source: 'definition' })
    ]
  })

  it("shows a sensor_out_of_range finding's headline, never in range", () => {
    const open = finding(OUT_OF_RANGE, 'elbow position 97° past its 90° limit')
    expect(stateLine(signal(), [bound()], check(), [open], FRESH)).toBe(
      'elbow position 97° past its 90° limit'
    )
  })

  it("shows a current_over_rating finding's headline, never in range", () => {
    const open = finding(OVER_RATING, 'elbow draws 1.6 A over its 1.2 A rating')
    expect(stateLine(currentSignal, [currentLimit], currentCheck, [open], FRESH)).toBe(
      'elbow draws 1.6 A over its 1.2 A rating'
    )
  })

  it("shows a time_to_limit finding's headline, never in range", () => {
    const open = finding(TO_LIMIT, 'board reaches 70 C in 40 s')
    expect(stateLine(temperature, [tempLimit], tempCheck, [open], FRESH)).toBe(
      'board reaches 70 C in 40 s'
    )
  })

  it('never says in range while a finding names no channel and no quantity', () => {
    const unplaced = finding({ commanded_velocity: 300, speed: 200 }, 'elbow commanded too fast')
    expect(stateLine(signal(), [bound()], check(), [unplaced], FRESH)).toBe(
      'elbow commanded too fast'
    )
    expect(stateLine(currentSignal, [currentLimit], currentCheck, [unplaced], FRESH)).toBe(
      'elbow commanded too fast'
    )
  })

  it("keeps in range on a channel whose quantity another finding's evidence does not name", () => {
    const open = finding(OVER_RATING, 'elbow draws 1.6 A over its 1.2 A rating')
    expect(stateLine(signal(), [bound()], check(), [open], FRESH)).toBe('position · in range')
  })
})

describe('limitsLine', () => {
  it('gives the one-source form', () => {
    const current = bound({ quantity: 'current', lo: null, hi: 1.2, unit: 'A' })
    expect(limitsLine([bound(), current])).toBe(
      'Limits -90° to 90°, rated current 1.2 A. Source: datasheet.'
    )
  })

  it('names each source in place when the sources differ', () => {
    const current = bound({ quantity: 'current', lo: null, hi: 1.2, unit: 'A' })
    expect(limitsLine([bound({ source: 'config' }), current])).toBe(
      'Limits -90° to 90° (your config), rated current 1.2 A (datasheet).'
    )
  })

  it('has a phrase per quantity, one per quantity, the limit before the warn bound', () => {
    const lines = limitsLine([
      bound({ slot: 'warn', lo: -80, hi: 80 }),
      bound(),
      bound({ quantity: 'temperature', lo: null, hi: 70, unit: 'C' }),
      bound({ quantity: 'voltage', lo: 6, hi: 8.4, unit: 'V' }),
      bound({ quantity: 'load', lo: 0, hi: 5, unit: 'kg' })
    ])
    expect(lines).toBe(
      // Position, current, voltage, temperature, then the rest by name (entry 235).
      'Limits -90° to 90°, rated voltage 6 V to 8.4 V, rated temperature 70 C, load limit 0 kg to 5 kg. Source: datasheet.'
    )
  })

  it('is null with no limit it can phrase', () => {
    expect(limitsLine([])).toBeNull()
    expect(limitsLine([bound({ lo: null, hi: null })])).toBeNull()
  })
})

describe('bandLine and bandFor', () => {
  it("gives each source's band form", () => {
    const forms: [string, string][] = [
      ['config', 'expected band from your config'],
      ['definition', 'expected band from the datasheet'],
      ['scene', 'expected band from the scene model'],
      ['sim', 'expected band from the simulation'],
      ['measured', 'expected band from a recorded baseline'],
      ['learned', 'expected band from earlier sessions'],
      ['derived', 'expected band derived from the limit']
    ]
    for (const [source, line] of forms)
      expect(bandLine(bound({ slot: 'nominal', source }))).toBe(line)
  })

  it('is null with no band', () => {
    expect(bandLine(null)).toBeNull()
  })

  it("finds the channel's own band first, then the quantity's", () => {
    const quantity = bound({ slot: 'nominal', lo: -10, hi: 10 })
    const own = bound({ slot: 'nominal', channel: 'elbow.position', lo: -5, hi: 5 })
    const rate = bound({ slot: 'rate', hz: 50 })
    expect(bandFor([quantity, own, rate], 'elbow.position')).toBe(own)
    expect(bandFor([quantity, rate], 'elbow.position')).toBe(quantity)
    expect(bandFor([rate], 'elbow.position')).toBeNull()
  })
})

describe('formatAmount', () => {
  it('writes degrees with the symbol and other units after a space', () => {
    expect(formatAmount(-90, 'deg')).toBe('-90°')
    expect(formatAmount(1.2, 'A')).toBe('1.2 A')
    expect(formatAmount(0.4, 'deg/s')).toBe('0.4 °/s')
    expect(formatAmount(3, null)).toBe('3')
  })
})
