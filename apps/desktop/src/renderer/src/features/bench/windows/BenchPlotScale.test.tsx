// SOLUSDEV-330 P2 fixes: one vertical scale for the band and every trace, widened by the data so a
// reading outside the band or the display range is drawn, never clipped (entries 31 and 59); a
// value in the unit its sample states (entry 30); a rate only from the session link (entry 5).
import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { SessionLink } from '../benchScreen.types'
import type { BenchSeriesWindow } from '../data/benchSampleRing'
import { BenchPlot, BenchWindowFrame, type BenchPlotProps } from './BenchWindowFrame'
import {
  seriesInUnit,
  shownPlot,
  shownValue,
  windowRate,
  type ShownSignal
} from './benchWindowData'

const H = 64

function plot(props: Partial<BenchPlotProps> & Pick<BenchPlotProps, 'values'>): void {
  render(<BenchPlot range={null} band={null} h={H} {...props} />)
}

const traceYs = (name = 'measured'): number[] =>
  (document.querySelector(`[data-trace="${name}"] polyline`)?.getAttribute('points') ?? '')
    .split(' ')
    .map((point) => Number(point.split(',')[1]))

const band = (): HTMLElement => document.querySelector('.bench-plot__band') as HTMLElement
const px = (percent: string): number => (Number.parseFloat(percent) * H) / 100

/** A ring window with the unit of its newest sample (interface I8). */
const series = (values: number[], unit: string | null): BenchSeriesWindow =>
  ({
    values,
    last: values.length > 0 ? { t: values.length, v: values[values.length - 1] } : null,
    lastArrival: 1,
    rateHz: 20,
    unit
  }) as BenchSeriesWindow

describe('BenchPlot: one scale, widened by the data', () => {
  it('draws a stall far above the band inside the box and moves the band down', () => {
    plot({ values: [1.6, 1.6, 1.6], band: { lo: 0.2, hi: 0.4 }, tinted: true })
    for (const y of traceYs()) {
      expect(y).toBeGreaterThanOrEqual(0)
      expect(y).toBeLessThanOrEqual(H)
    }
    expect(Number.parseFloat(band().style.top)).toBeGreaterThan(0)
  })

  it('treats a display range as a minimum, never a bound', () => {
    plot({ values: [0.5, 2], range: { lo: 0, hi: 1 } })
    const newest = traceYs().at(-1) ?? Number.NaN
    expect(newest).toBeGreaterThanOrEqual(0)
    expect(newest).toBeLessThanOrEqual(H)
  })

  it('keeps the display range when every reading is inside it', () => {
    plot({ values: [0, 0], range: { lo: -10, hi: 10 } })
    expect(traceYs()[0]).toBeCloseTo(H / 2)
  })

  it('widens the commanded trace and the measured one alike', () => {
    plot({ values: [0, 1], commanded: [3, 3], range: { lo: 0, hi: 1 } })
    for (const y of [...traceYs('measured'), ...traceYs('commanded')]) {
      expect(y).toBeGreaterThanOrEqual(0)
      expect(y).toBeLessThanOrEqual(H)
    }
    expect(traceYs('commanded')[0]).toBeCloseTo(2)
  })
})

describe('BenchPlot: the band sits where the trace draws its edges', () => {
  const range = { lo: -180, hi: 180 }
  const edges = { lo: -90, hi: 90 }

  it('puts a reading on the top edge exactly on the band top', () => {
    plot({ values: [90, 90], range, band: edges })
    expect(px(band().style.top)).toBeCloseTo(traceYs()[0], 2)
    expect(px(band().style.top)).toBeCloseTo(17, 2)
  })

  it('puts a reading on the bottom edge exactly on the band bottom', () => {
    plot({ values: [-90, -90], range, band: edges })
    expect(H - px(band().style.bottom)).toBeCloseTo(traceYs()[0], 2)
  })

  it('draws a reading just past the edge above the band', () => {
    plot({ values: [95, 95], range, band: edges })
    expect(traceYs()[0]).toBeLessThan(px(band().style.top))
  })
})

describe('seriesInUnit and shownValue: the unit the sample states', () => {
  it('converts a sample in rad to the declared deg', () => {
    const shown = seriesInUnit(series([0, Math.PI / 2], 'rad'), 'deg')
    expect(shown.unit).toBe('deg')
    expect(shown.comparable).toBe(true)
    expect(shown.values[1]).toBeCloseTo(90)
    expect(shownValue(series([0, Math.PI / 2], 'rad'), 'deg')).toBe('90°')
  })

  it('shows a sample in a unit nothing converts to with its own unit, and not on the band', () => {
    const shown = seriesInUnit(series([40, 45], 'degC'), 'deg')
    expect(shown).toEqual({ values: [40, 45], last: 45, unit: 'degC', comparable: false })
    // Its own unit, written as a symbol (entry 235: degC as °C).
    expect(shownValue(series([40, 45], 'degC'), 'deg')).toBe('45 °C')
  })

  it('reads a sample with no unit, or the declared one, in the declared unit', () => {
    expect(shownValue(series([1, 22], null), 'deg')).toBe('22°')
    expect(shownValue(series([1, 22], 'deg'), 'deg')).toBe('22°')
    expect(seriesInUnit(series([1, 22], null), 'deg').comparable).toBe(true)
  })

  it("keeps a sample's own unit where the channel declares none", () => {
    expect(shownValue(series([1, 2], 'A'), null)).toBe('2 A')
    expect(seriesInUnit(series([1, 2], 'A'), null).comparable).toBe(true)
  })

  it('reads no data yet with nothing in the ring', () => {
    expect(shownValue(series([], 'rad'), 'deg')).toBe('no data yet')
  })
})

describe('shownPlot: the commanded trace shares the measured trace’s unit or is not drawn', () => {
  const shown = (measured: BenchSeriesWindow, commanded: BenchSeriesWindow): ShownSignal => ({
    options: [],
    signal: {
      deviceId: 'bus/elbow',
      signal: 'elbow.position',
      label: 'Position',
      unit: 'deg',
      display: 'plot',
      range: null,
      role: 'primary',
      live: true,
      commanded: 'elbow.commanded_position'
    },
    series: measured,
    commanded,
    freshness: { kind: 'fresh' }
  })

  it('draws a commanded series in rad converted to the measured deg', () => {
    const plotted = shownPlot(shown(series([10, 20], 'deg'), series([0, Math.PI / 2], 'rad')), null)
    expect(plotted.commanded).toHaveLength(2)
    expect(plotted.commanded?.[1]).toBeCloseTo(90)
  })

  it('draws no commanded trace in a unit that does not convert', () => {
    const plotted = shownPlot(shown(series([10, 20], 'deg'), series([1, 2], 'A')), null)
    expect(plotted.commanded).toBeUndefined()
    expect(plotted.values).toEqual([10, 20])
  })

  it('follows a measured trace shown in its own unit: a commanded deg is not drawn on °C', () => {
    const plotted = shownPlot(shown(series([40, 45], 'degC'), series([20, 20], 'deg')), null)
    expect(plotted.commanded).toBeUndefined()
    const same = shownPlot(shown(series([40, 45], 'degC'), series([41, 41], 'degC')), null)
    expect(same.commanded).toEqual([41, 41])
  })

  it('draws a commanded series with no stated unit as before', () => {
    const plotted = shownPlot(shown(series([10, 20], 'deg'), series([15, 15], null)), null)
    expect(plotted.commanded).toEqual([15, 15])
  })

  it('reads a commanded series with no stated unit in the declared deg: not drawn on °C', () => {
    const plotted = shownPlot(shown(series([40, 45], 'degC'), series([15, 15], null)), null)
    expect(plotted.commanded).toBeUndefined()
    expect(plotted.values).toEqual([40, 45])
  })
})

describe('windowRate: the link counts the rate, the ring never does', () => {
  const link = (rate: number | null): SessionLink => ({
    source: 'serial:ttyUSB0',
    device_ref: 'serial:ttyUSB0',
    label: null,
    carrier: 'serial',
    status: 'connected',
    rate_hz: rate,
    packets: 0,
    dropped: 0,
    lost_pct: 0,
    last_at: null,
    resolved: true,
    brain_id: null,
    delay_ms: null,
    resets: 0,
    wraps: 0,
    clock: null
  })

  it("is the link's rate_hz", () => {
    expect(windowRate(link(50))).toBe(50)
  })

  it('is no rate with no link or a link that has not counted one', () => {
    expect(windowRate(null)).toBeNull()
    expect(windowRate(link(null))).toBeNull()
  })
})

describe('BenchWindowFrame: identifying with no link rate', () => {
  it('shows no rate while data arrives, and no data yet before anything did', () => {
    const { unmount } = render(
      <BenchWindowFrame
        kind="actuator"
        title="elbow"
        span={3}
        partIds={[]}
        findingIds={[]}
        identifying
        rateHz={null}
        freshness={{ kind: 'fresh' }}
      />
    )
    expect(document.querySelector('.bench-window__rate')).toBeNull()
    expect(document.body.textContent).not.toMatch(/Hz|no data yet/)
    unmount()
    render(
      <BenchWindowFrame
        kind="actuator"
        title="elbow"
        span={3}
        partIds={[]}
        findingIds={[]}
        identifying
        rateHz={null}
        freshness={{ kind: 'none' }}
      />
    )
    expect(document.querySelector('.bench-window__rate')).toHaveTextContent('no data yet')
  })
})
