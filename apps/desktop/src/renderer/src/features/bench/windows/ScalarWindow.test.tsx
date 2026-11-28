// SOLUSDEV-330 P2-17: a scalar part's window (live-bench.md §6, "Scalar"): one plot with a signal
// select; a declared signal with no data reads `no data yet`; a part with no signal says so.
// P3-09: the footer ends with the link's clock word.
import { fireEvent, render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchDeviceRecent } from '../../../lib/api/resources'
import { BenchRealtimeContext, type BenchRealtimeData } from '../BenchRealtime'
import type {
  BenchPart,
  PartView,
  PartViewChannel,
  SessionLink,
  SessionLinkClock
} from '../benchScreen.types'
import { benchSampleRing } from '../data/benchSampleRing'
import type { PartWindowProps } from './ActuatorWindow'
import { ScalarWindow } from './ScalarWindow'

const CELL = '00000000-0000-4000-8000-000000000021'
const DEVICE = 'serial:ttyACM0'

const channel = (name: string): PartViewChannel => ({
  name,
  unit: 'kg',
  display: 'plot',
  range: null,
  role: null,
  declared: true,
  live: false
})
const view = (channels: PartViewChannel[]): PartView => ({
  entity_id: CELL,
  name: 'load cell',
  model: null,
  root_id: CELL,
  robot_id: null,
  robot_name: null,
  robot_in_graph: null,
  in_graph: true,
  plain: false,
  device_keys: [DEVICE],
  channels,
  limits: [],
  bands: [],
  status: { kind: 'connected', at: null, session_id: null },
  subassembly: null,
  cad_node_id: null,
  truncated: false
})
const part = (channels: PartViewChannel[]): BenchPart => ({
  partId: CELL,
  itemId: CELL,
  addedAt: 1,
  view: view(channels),
  kind: 'scalar'
})
const DEVICES: BenchDeviceRecent[] = [
  {
    device_id: DEVICE,
    resolved_entity_id: CELL,
    signals: [
      {
        signal: 'a0',
        points: [
          { timestamp: '2026-11-18T10:00:00Z', value: 1.5 },
          { timestamp: '2026-11-18T10:00:01Z', value: 2.5 }
        ]
      }
    ]
  }
]
const LINK: SessionLink = {
  source: DEVICE,
  device_ref: DEVICE,
  label: null,
  carrier: 'serial',
  status: 'connected',
  rate_hz: 10,
  packets: 20,
  dropped: 0,
  lost_pct: 0,
  last_at: null,
  resolved: true,
  brain_id: null,
  delay_ms: null,
  resets: 0,
  wraps: 0,
  clock: null
}
const CLOCK: SessionLinkClock = {
  state: 'aligned',
  basis: 'since_boot',
  stamped_by: 'device',
  offset_ms: 1_794_128_400_123.5,
  jitter_ms: 2.5,
  method: 'arrival_min',
  measured_at: '2026-11-19T08:59:58.250Z'
}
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

function renderWindow(
  props: Partial<PartWindowProps> = {},
  devices = DEVICES
): ReturnType<typeof vi.fn> {
  const onPick = vi.fn()
  const node: ReactNode = (
    <ScalarWindow
      part={part([channel('a0'), channel('a1')])}
      span={2}
      check={undefined}
      link={LINK}
      findings={[]}
      pick={undefined}
      onPick={onPick}
      mountedAt={0}
      {...props}
    />
  )
  render(
    <BenchRealtimeContext.Provider value={realtime(devices)}>{node}</BenchRealtimeContext.Provider>
  )
  return onPick
}

beforeEach(() => {
  benchSampleRing.reset()
  benchSampleRing.ingest('scope', DEVICES, Date.now())
})

describe('ScalarWindow', () => {
  it('is one sensor window with one plot and a select', () => {
    const onPick = renderWindow()
    const region = screen.getByRole('region', { name: 'load cell' })
    expect(region).toHaveAttribute('data-kind', 'scalar')
    expect(screen.getByText('sensor')).toHaveClass('bench-window__kind')
    expect(region.querySelectorAll('.bench-plot')).toHaveLength(1)
    const select = screen.getByRole('combobox', { name: 'Signal for load cell' })
    expect(select).toHaveValue('a0')
    expect(screen.getByText('2.5 kg')).toHaveClass('bench-window__value')
    fireEvent.change(select, { target: { value: 'a1' } })
    expect(onPick).toHaveBeenCalledWith(CELL, 'a1')
  })

  it('reads no data yet for a declared signal with no data', () => {
    renderWindow({ pick: 'a1' })
    expect(screen.getByRole('combobox')).toHaveValue('a1')
    expect(document.querySelector('.bench-window__value')).toHaveTextContent('no data yet')
  })

  it('says the part lists no signals when it has none and streams none', () => {
    // Nothing ever streamed: a signal the ring still holds for the part is listed (it stopped).
    benchSampleRing.reset()
    renderWindow({ part: part([]) }, [])
    expect(screen.getByText('This part lists no signals in its config yet.')).toBeInTheDocument()
    expect(screen.queryByRole('combobox')).toBeNull()
    expect(document.querySelector('.bench-plot')).toBeNull()
  })

  it('reads its rate and drops in the footer, ending with clock unknown for no clock', () => {
    renderWindow()
    expect(screen.getByText(`10 Hz · 0 dropped · via ${DEVICE} · clock unknown`)).toHaveClass(
      'bench-window__footer'
    )
  })

  it.each([
    ['aligned', 'clock ok'],
    ['host', 'clock ok'],
    ['estimating', 'estimating'],
    ['as_sent', 'as sent']
  ] as const)("ends the footer with the link's clock word for %s", (state, word) => {
    renderWindow({ link: { ...LINK, clock: { ...CLOCK, state } } })
    expect(screen.getByText(`10 Hz · 0 dropped · via ${DEVICE} · ${word}`)).toHaveClass(
      'bench-window__footer'
    )
  })

  it('reads no clock word with no link', () => {
    renderWindow({ link: null })
    const footer = document.querySelector('.bench-window__footer')
    expect(footer).toHaveTextContent('drops not counted')
    expect(footer?.textContent).not.toMatch(/clock|estimating|as sent/)
  })
})
