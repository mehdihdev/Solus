// SOLUSDEV-330: the part windows' shared data helpers, apart from the components that draw them
// (a component file exports components only). A band needs both edges; the plot's range is the
// signal's display range; a window's rate is its link's count, never the ring's density.
import { describe, expect, it } from 'vitest'
import type { PartViewBound, SessionLink } from '../benchScreen.types'
import { bandRange, pickedSignal, plotRange, signalOptions, windowRate } from './benchWindowData'

const bwdBound = (lo: number | null, hi: number | null): PartViewBound => ({
  slot: 'nominal',
  quantity: 'position',
  channel: null,
  lo,
  hi,
  hz: null,
  unit: 'deg',
  source: 'config'
})

describe('benchWindowData', () => {
  it('draws a band only with both edges', () => {
    expect(bandRange(bwdBound(-10, 10))).toEqual({ lo: -10, hi: 10 })
    expect(bandRange(bwdBound(null, 10))).toBeNull()
    expect(bandRange(bwdBound(-10, null))).toBeNull()
    expect(bandRange(null)).toBeNull()
  })

  it("reads a display range as the plot's range, and none as null", () => {
    expect(plotRange({ min: 0, max: 5 })).toEqual({ lo: 0, hi: 5 })
    expect(plotRange(null)).toBeNull()
    expect(plotRange(undefined)).toBeNull()
  })

  it("reads a window's rate from its link only", () => {
    expect(windowRate({ rate_hz: 50 } as SessionLink)).toBe(50)
    expect(windowRate({ rate_hz: null } as SessionLink)).toBeNull()
    expect(windowRate(null)).toBeNull()
  })

  it('picks the stored signal, else the primary one', () => {
    const options = signalOptions([
      { signal: 'a', label: 'A', role: 'extra' },
      { signal: 'b', label: 'B', role: 'primary' }
    ] as unknown as Parameters<typeof signalOptions>[0])
    expect(pickedSignal(options, 'a', null)).toBe('a')
    expect(pickedSignal(options, undefined, null)).toBe('b')
    expect(pickedSignal([], undefined, null)).toBeNull()
  })
})
