// SOLUSDEV-330 P2 fixes (entry 235): the limits line follows the design sentence
// (live-bench.md §6, "Limits line"): the position limits first, then the rated values in a fixed
// order (current, voltage, temperature, then the rest by name), one capital at the start, units
// as symbols. A finding's headline the bench draws writes its units the same way.
import { describe, expect, it } from 'vitest'
import type { Finding } from '../../../lib/api/findings'
import type { PartSignal, PartViewBound } from '../benchScreen.types'
import { formatAmount, limitsLine, stateLine } from './benchStateLines'

const bound = (extra: Partial<PartViewBound>): PartViewBound => ({
  slot: 'limit',
  quantity: 'position',
  channel: null,
  lo: -150,
  hi: 150,
  hz: null,
  unit: 'deg',
  source: 'config',
  ...extra
})
const POSITION = bound({})
const CURRENT = bound({ quantity: 'current', lo: null, hi: 2, unit: 'A' })
const TEMPERATURE = bound({ quantity: 'temperature', lo: null, hi: 70, unit: 'degC' })
const VOLTAGE = bound({ quantity: 'voltage', lo: 6, hi: 8.4, unit: 'V' })

describe('limitsLine: order, case and units', () => {
  it('puts the position limits first and the rated values in their fixed order', () => {
    expect(limitsLine([CURRENT, TEMPERATURE, VOLTAGE, POSITION])).toBe(
      'Limits -150° to 150°, rated current 2 A, rated voltage 6 V to 8.4 V, rated temperature 70 °C. Source: your config.'
    )
  })

  it('starts with a capital when there is no position limit', () => {
    expect(limitsLine([TEMPERATURE, VOLTAGE, CURRENT])).toBe(
      'Rated current 2 A, rated voltage 6 V to 8.4 V, rated temperature 70 °C. Source: your config.'
    )
  })

  it('orders the other quantities by name after the rated ones', () => {
    const torque = bound({ quantity: 'torque', lo: 0, hi: 3, unit: 'N·m' })
    const load = bound({ quantity: 'load', lo: 0, hi: 5, unit: 'kg' })
    expect(limitsLine([torque, load, TEMPERATURE])).toBe(
      'Rated temperature 70 °C, load limit 0 kg to 5 kg, torque limit 0 N·m to 3 N·m. Source: your config.'
    )
  })

  it('keeps the order when each source is named in place', () => {
    expect(limitsLine([{ ...CURRENT, source: 'definition' }, POSITION])).toBe(
      'Limits -150° to 150° (your config), rated current 2 A (datasheet).'
    )
    expect(limitsLine([{ ...TEMPERATURE, source: 'definition' }, CURRENT])).toBe(
      'Rated current 2 A (your config), rated temperature 70 °C (datasheet).'
    )
  })
})

describe('the unit symbols', () => {
  it('writes degC as °C and degC/s as °C/s', () => {
    expect(formatAmount(70, 'degC')).toBe('70 °C')
    expect(formatAmount(0.5, 'degC/s')).toBe('0.5 °C/s')
    expect(formatAmount(90, 'deg')).toBe('90°')
  })

  it("writes the units of a finding's headline as symbols where the bench draws it", () => {
    const signal: PartSignal = {
      deviceId: 'bus/servo3',
      signal: 'servo3.temperature',
      label: 'Temperature',
      unit: 'degC',
      display: 'plot',
      range: null,
      role: 'primary',
      live: true,
      commanded: null
    }
    const finding = {
      id: 'f1',
      headline:
        'servo 3 temperature 42.13 degC rising 0.6094 degC/s: stalls at 20.01 deg, 3 deg/s, degrees',
      evidence: { channel: 'servo3.temperature' }
    } as unknown as Finding
    expect(stateLine(signal, [], undefined, [finding], { kind: 'fresh' })).toBe(
      'servo 3 temperature 42.13 °C rising 0.6094 °C/s: stalls at 20.01°, 3 °/s, degrees'
    )
  })
})
