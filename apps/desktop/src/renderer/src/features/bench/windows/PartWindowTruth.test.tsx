// SOLUSDEV-330 P2 fixes, through the real ring → signals → window path: a part that stops keeps a
// greyed window (entry 29, the freshness never handed in), a value in the unit its sample states
// (entry 30), and no band line beside a one-sided bound (entry 57).
import { act, render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchDeviceRecent, BenchSignalSeries } from '../../../lib/api/resources'
import { BenchRealtimeContext, type BenchRealtimeData } from '../BenchRealtime'
import type { BenchPart, PartView, PartViewBound, PartViewChannel } from '../benchScreen.types'
import { benchSampleRing } from '../data/benchSampleRing'
import { ActuatorWindow, type PartWindowProps } from './ActuatorWindow'
import { ScalarWindow } from './ScalarWindow'

const ELBOW = '00000000-0000-4000-8000-000000000012'
const T0 = Date.UTC(2026, 10, 19, 10, 0, 0)

const channel = (name: string, unit: string | null): PartViewChannel => ({
  name,
  unit,
  display: 'plot',
  range: null,
  role: null,
  declared: true,
  live: true
})
const view = (
  keys: string[],
  channels: PartViewChannel[],
  extra: Partial<PartView> = {}
): PartView =>
  ({
    entity_id: ELBOW,
    name: 'elbow',
    model: null,
    root_id: ELBOW,
    robot_id: null,
    robot_name: null,
    robot_in_graph: null,
    in_graph: true,
    plain: false,
    device_keys: keys,
    channels,
    limits: [],
    bands: [],
    status: { kind: 'connected', at: null, session_id: null },
    subassembly: null,
    cad_node_id: null,
    truncated: false,
    ...extra
  }) satisfies PartView
const part = (pv: PartView, kind: BenchPart['kind'] = 'actuator'): BenchPart => ({
  partId: ELBOW,
  itemId: ELBOW,
  addedAt: 1,
  view: pv,
  kind
})
const series = (signal: string, values: number[], unit?: string): BenchSignalSeries => ({
  signal,
  points: values.map((value, i) => ({
    timestamp: new Date(T0 - (values.length - i) * 100).toISOString(),
    value,
    ...(unit ? { unit } : {})
  }))
})
const device = (id: string, signals: BenchSignalSeries[]): BenchDeviceRecent => ({
  device_id: id,
  resolved_entity_id: ELBOW,
  signals
})
const realtime = (devices: BenchDeviceRecent[]): BenchRealtimeData => ({
  project: 'p1',
  ready: true,
  blocked: false,
  clock: 0,
  devices,
  receivedAt: 0,
  focused: null,
  events: [],
  eventsFailed: false
})

type Window = (props: PartWindowProps) => ReactNode
function windowOf(Shown: Window, p: BenchPart, devices: BenchDeviceRecent[]): ReactNode {
  return (
    <BenchRealtimeContext.Provider value={realtime(devices)}>
      <Shown
        part={p}
        span={3}
        check={undefined}
        link={null}
        findings={[]}
        pick={undefined}
        onPick={vi.fn()}
        mountedAt={0}
      />
    </BenchRealtimeContext.Provider>
  )
}

const region = (): HTMLElement => screen.getByRole('region')
const later = (ms: number): void => act(() => void vi.advanceTimersByTime(ms))

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] })
  vi.setSystemTime(T0)
  benchSampleRing.reset()
})
afterEach(() => {
  vi.useRealTimers()
})

describe('a part that stops streaming keeps a greyed window', () => {
  it('greys once no sample arrived for 4 s, the device still listed', () => {
    const streaming = [device('bus/elbow', [series('elbow.position', [10, 22])])]
    benchSampleRing.ingest('scope', streaming, Date.now())
    const pv = view(['bus/elbow'], [channel('elbow.position', 'deg')])
    render(windowOf(ActuatorWindow, part(pv), streaming))
    expect(region()).not.toHaveAttribute('data-stale')
    later(4_000)
    expect(region()).toHaveAttribute('data-stale')
    expect(screen.getByText('22°').closest('.bench-window__body--stale')).not.toBeNull()
    expect(screen.getByText('last data 4 s ago')).toHaveClass('bench-window__footer')
    expect(screen.getByText('position · last data 4 s ago')).toHaveClass('bench-window__state')
    later(296_000)
    expect(screen.getByText('last data 5 min ago')).toHaveClass('bench-window__footer')
  })

  it("keeps greying after the session ends, the ring's device on the part's second key", () => {
    const streaming = [device('brainB/1', [series('elbow.position', [10, 22])])]
    benchSampleRing.ingest('scope', streaming, Date.now())
    const pv = view(['brainA/1', 'brainB/1'], [channel('elbow.position', 'deg')])
    const { rerender } = render(windowOf(ActuatorWindow, part(pv), streaming))
    const ended = { ...pv, status: { kind: 'not_connected' as const, at: null, session_id: null } }
    rerender(windowOf(ActuatorWindow, part(ended), []))
    later(4_000)
    expect(region()).toHaveAttribute('data-stale')
    expect(screen.getByText('22°')).toHaveClass('bench-window__value')
    expect(screen.getByText('last data 4 s ago')).toHaveClass('bench-window__footer')
    expect(screen.queryByText('position · no data yet')).toBeNull()
  })

  it('keeps an undeclared signal that streamed, greyed, after its device left', () => {
    const streaming = [device('usb/board', [series('a0', [1, 512])])]
    benchSampleRing.ingest('scope', streaming, Date.now())
    const pv = view(['usb/board'], [])
    const { rerender } = render(windowOf(ScalarWindow, part(pv, 'scalar'), streaming))
    rerender(windowOf(ScalarWindow, part(pv, 'scalar'), []))
    later(4_000)
    expect(region()).toHaveAttribute('data-stale')
    expect(screen.getByText('last data 4 s ago')).toHaveClass('bench-window__footer')
    expect(screen.queryByText('This part lists no signals in its config yet.')).toBeNull()
  })
})

describe('a value in the unit its sample states', () => {
  const band: PartViewBound = {
    slot: 'nominal',
    quantity: 'position',
    channel: null,
    lo: -45,
    hi: 45,
    hz: null,
    unit: 'deg',
    source: 'config'
  }

  it('converts a sample in rad to the declared deg, on the band', () => {
    const streaming = [device('bus/elbow', [series('elbow.position', [0, Math.PI / 2], 'rad')])]
    benchSampleRing.ingest('scope', streaming, Date.now())
    const pv = view(['bus/elbow'], [channel('elbow.position', 'deg')], { bands: [band] })
    render(windowOf(ActuatorWindow, part(pv), streaming))
    expect(screen.getByText('90°')).toHaveClass('bench-window__value')
    expect(document.querySelector('.bench-plot__band')).not.toBeNull()
  })

  it('shows a sample nothing converts with its own unit, with no band under it', () => {
    const streaming = [device('bus/elbow', [series('elbow.position', [40, 45], 'degC')])]
    benchSampleRing.ingest('scope', streaming, Date.now())
    const pv = view(['bus/elbow'], [channel('elbow.position', 'deg')], { bands: [band] })
    render(windowOf(ActuatorWindow, part(pv), streaming))
    // Its own unit, written as a symbol (entry 235: degC as °C).
    expect(screen.getByText('45 °C')).toHaveClass('bench-window__value')
    expect(document.querySelector('.bench-plot__band')).toBeNull()
    expect(screen.queryByText(/expected band/)).toBeNull()
  })
})

describe('a one-sided bound is not a band', () => {
  it('has no band layer and no band line for a rated current with no lower edge', () => {
    const streaming = [device('bus/elbow', [series('elbow.current', [0.3, 0.5])])]
    benchSampleRing.ingest('scope', streaming, Date.now())
    const rated: PartViewBound = {
      slot: 'nominal',
      quantity: 'current',
      channel: null,
      lo: null,
      hi: 1.2,
      hz: null,
      unit: 'A',
      source: 'definition'
    }
    const pv = view(['bus/elbow'], [channel('elbow.current', 'A')], { bands: [rated] })
    render(windowOf(ActuatorWindow, part(pv), streaming))
    expect(screen.getByText('0.5 A')).toHaveClass('bench-window__value')
    expect(document.querySelector('.bench-plot__band')).toBeNull()
    expect(screen.queryByText(/expected band/)).toBeNull()
  })
})
