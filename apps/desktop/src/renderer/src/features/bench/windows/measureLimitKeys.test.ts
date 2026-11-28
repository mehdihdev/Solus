// SOLUSDEV-330 P5 (live-bench.md §6; decision 25): the measure limit keys a part's check lists as
// unmet, apart from the form that asks for them (a component file exports components only). The
// `sensor_out_of_range` fact `<quantity>.limit` maps to that quantity's config keys, in config
// order.
import { describe, expect, it } from 'vitest'
import type { PartCheck, UnmetNeed } from '../data/benchChecksApi'
import { unmetLimitKeys } from './measureLimitKeys'

const mlkCheck = (names: string[]): PartCheck =>
  ({
    unmet: names.map(
      (name): UnmetNeed => ({
        rule_id: 'sensor_out_of_range',
        kind: 'fact',
        name,
        set_in: null,
        text: `${name} is not set`
      })
    )
  }) as unknown as PartCheck

describe('unmetLimitKeys', () => {
  it('lists the keys in config order, whatever order the check gives', () => {
    expect(unmetLimitKeys(mlkCheck(['closest_range.limit', 'frame_rate.limit']))).toEqual([
      'frame_rate_min_hz',
      'closest_range_min_m'
    ])
  })

  it('reads none for a quantity with no measure keys', () => {
    expect(unmetLimitKeys(mlkCheck(['temperature.limit']))).toEqual([])
  })
})
