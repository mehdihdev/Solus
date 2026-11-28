// SOLUSDEV-330 P2-17: one actuator's window (live-bench.md §6, "Actuator"): one window per part,
// a second signal is a dropdown, the commanded trace under the measured one, the band from the
// part view, the red band only while an open finding names the shown channel, the link footer
// (P3-09: ending with the link's clock word).
import { act, fireEvent, render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { DetectedDeviceOut } from '../../../lib/api/hardware'
import type { Finding } from '../../../lib/api/findings'
import type { BenchDeviceRecent } from '../../../lib/api/resources'
import { useDeviceStore } from '../../hardware/deviceStore'
import { BenchRealtimeContext, type BenchRealtimeData } from '../BenchRealtime'
import type {
  BenchPart,
  PartView,
  PartViewBound,
  SessionClockState,
  SessionLink
} from '../benchScreen.types'
import type { PartCheck } from '../data/benchChecksApi'
import { benchSampleRing } from '../data/benchSampleRing'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import { ActuatorWindow, type PartWindowProps } from './ActuatorWindow'

const ELBOW = '00000000-0000-4000-8000-000000000012'
const ROOT = '00000000-0000-4000-8000-000000000010'
const DEVICE = 'serial:ttyUSB0/elbow'

const view = (extra: Partial<PartView> = {}): PartView => ({
  entity_id: ELBOW,
  name: 'elbow',
  model: 'servo A',
  root_id: ROOT,
  robot_id: ROOT,
  robot_name: 'arm',
  robot_in_graph: true,
  in_graph: true,
  plain: false,
  device_keys: [DEVICE],
  channels: [
    {
      name: 'elbow.position',
      unit: 'deg',
      display: 'angle',
      range: null,
      role: null,
      declared: true,
      live: true
    },
    {
      name: 'elbow.current',
      unit: 'A',
      display: 'plot',
      range: null,
      role: null,
      declared: true,
      live: true
    },
    {
      name: 'elbow.commanded_position',
      unit: 'deg',
      display: 'plot',
      range: null,
      role: null,
      declared: true,
      live: true
    }
  ],
  limits: [],
  bands: [],
  status: { kind: 'connected', at: null, session_id: null },
  subassembly: null,
  cad_node_id: null,
  truncated: false,
  ...extra
})
const part = (extra: Partial<PartView> = {}): BenchPart => ({
  partId: ELBOW,
  itemId: ROOT,
  addedAt: 1,
  view: view(extra),
  kind: 'actuator'
})
const points = (values: number[]): { timestamp: string; value: number }[] =>
  values.map((value, i) => ({
    timestamp: new Date(Date.UTC(2026, 10, 18, 10, 0, i)).toISOString(),
    value
  }))
const DEVICES: BenchDeviceRecent[] = [
  {
    device_id: DEVICE,
    resolved_entity_id: ELBOW,
    signals: [
      { signal: 'elbow.position', points: points([10, 12, 22]) },
      { signal: 'elbow.current', points: points([0.3, 0.4, 0.5]) },
      { signal: 'elbow.commanded_position', points: points([20, 20, 20]) }
    ]
  }
]
const LINK: SessionLink = {
  source: 'serial:ttyUSB0',
  device_ref: 'serial:ttyUSB0',
  label: null,
  carrier: 'serial',
  status: 'connected',
  rate_hz: 50,
  packets: 500,
  dropped: 0,
  lost_pct: 0,
  last_at: '2026-11-18T10:00:02Z',
  resolved: true,
  brain_id: null,
  delay_ms: null,
  resets: 0,
  wraps: 0,
  clock: {
    state: 'host',
    basis: 'wall',
    stamped_by: 'host',
    offset_ms: 0,
    jitter_ms: null,
    method: null,
    measured_at: null
  }
}
/** The link with its clock in another state, or with no clock. */
const clocked = (state: SessionClockState | null): SessionLink => ({
  ...LINK,
  clock: state === null || LINK.clock === null ? null : { ...LINK.clock, state }
})
const BAND: PartViewBound = {
  slot: 'nominal',
  quantity: 'position',
  channel: null,
  lo: -45,
  hi: 45,
  hz: null,
  unit: 'deg',
  source: 'config'
}
const LIMIT: PartViewBound = { ...BAND, slot: 'limit', lo: -90, hi: 90, source: 'definition' }
const CHECK: PartCheck = {
  part_id: ELBOW,
  root_id: ROOT,
  channels: [{ name: 'elbow.position', unit: 'deg' }],
  // A limit a server rule compares the position with (interface I1, `judged`).
  references: [
    {
      channel: 'elbow.position',
      quantity: 'position',
      slot: 'limit',
      source: 'definition',
      judged: true
    }
  ],
  unmet: [],
  dropped: { off_unit: [], future: [] },
  rules_skipped: 0,
  truncated: false
}
const finding = (channel: string): Finding => ({
  id: 'fa',
  rule_id: 'position_drift',
  severity: 'warning',
  source: 'observer',
  status: 'open',
  headline: 'elbow position drifts from its command',
  explanation: '',
  detail: null,
  subjects: [ELBOW],
  evidence: { channel },
  count: 1,
  first_seen: '2026-11-18T10:00:00Z',
  last_seen: '2026-11-18T10:00:00Z',
  matrix_cell: null,
  domain: null,
  dismissed_until: null,
  created_at: '2026-11-18T10:00:00Z',
  updated_at: '2026-11-18T10:00:00Z'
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
const withRealtime = (node: ReactNode, devices = DEVICES): ReactNode => (
  <BenchRealtimeContext.Provider value={realtime(devices)}>{node}</BenchRealtimeContext.Provider>
)

function renderWindow(props: Partial<PartWindowProps> = {}): { onPick: ReturnType<typeof vi.fn> } {
  const onPick = vi.fn()
  render(
    withRealtime(
      <ActuatorWindow
        part={part()}
        span={3}
        check={CHECK}
        link={LINK}
        findings={[]}
        pick={undefined}
        onPick={onPick}
        mountedAt={0}
        {...props}
      />
    )
  )
  return { onPick }
}

beforeEach(() => {
  benchSampleRing.reset()
  benchSampleRing.ingest('scope', DEVICES, Date.now())
  act(() => {
    useBenchFindingFocusStore.getState().resetScope()
    useBenchFindingFocusStore.getState().setFindings([{ id: 'fa', at: 1 }])
    useDeviceStore.setState({
      devices: [{ device_ref: 'serial:ttyUSB0', headline: 'USB adapter' } as DetectedDeviceOut]
    })
  })
})

describe('ActuatorWindow', () => {
  it('is one window whose second signal is a dropdown', () => {
    const { onPick } = renderWindow()
    expect(screen.getAllByRole('region')).toHaveLength(1)
    expect(screen.getByRole('region', { name: 'elbow · servo A' })).toHaveAttribute(
      'data-kind',
      'actuator'
    )
    const select = screen.getByRole('combobox', { name: 'Signal for elbow' })
    const labels = screen.getAllByRole('option').map((option) => option.textContent)
    expect(labels).toEqual(['Position', 'Current'])
    expect(select).toHaveValue('elbow.position')
    fireEvent.change(select, { target: { value: 'elbow.current' } })
    expect(onPick).toHaveBeenCalledWith(ELBOW, 'elbow.current')
  })

  it('shows the newest value of the shown signal', () => {
    renderWindow()
    expect(screen.getByText('22°')).toHaveClass('bench-window__value')
  })

  it('draws the commanded position as a second trace with position, never as an option', () => {
    renderWindow()
    expect(screen.queryByRole('option', { name: /commanded/i })).toBeNull()
    expect(document.querySelector('[data-trace="commanded"]')).not.toBeNull()
    expect(document.querySelector('[data-trace="measured"]')).not.toBeNull()
  })

  it('scales both traces to the plot box, whatever its width', () => {
    renderWindow()
    for (const trace of ['commanded', 'measured']) {
      const box = document.querySelector(`[data-trace="${trace}"]`)
      expect(box).toHaveAttribute('viewBox', '0 0 240 64')
      expect(box).toHaveAttribute('preserveAspectRatio', 'none')
    }
  })

  it('draws both traces on one scale when there is no range and no band', () => {
    renderWindow()
    const ys = (trace: string): number[] =>
      (document.querySelector(`[data-trace="${trace}"] polyline`)?.getAttribute('points') ?? '')
        .split(' ')
        .map((point) => Number(point.split(',')[1]))
    const [y10, , y22] = ys('measured')
    const y20 = y10 + ((y22 - y10) * (20 - 10)) / (22 - 10)
    const commanded = ys('commanded')
    expect(commanded).toHaveLength(3)
    commanded.forEach((y) => expect(y).toBeCloseTo(y20))
  })

  it('draws no commanded trace under a signal that has none', () => {
    renderWindow({ pick: 'elbow.current' })
    expect(screen.getByRole('combobox')).toHaveValue('elbow.current')
    expect(document.querySelector('[data-trace="commanded"]')).toBeNull()
  })

  it("draws the band from the part view's bounds with its band line", () => {
    renderWindow({ part: part({ bands: [BAND] }) })
    expect(document.querySelector('.bench-plot__band')).not.toBeNull()
    expect(screen.getByText('expected band from your config')).toBeInTheDocument()
  })

  it('has no band layer and no band line with no band', () => {
    renderWindow()
    expect(document.querySelector('.bench-plot__band')).toBeNull()
    expect(screen.queryByText(/expected band/)).toBeNull()
  })

  it('shows the state line and the limits line', () => {
    renderWindow({ part: part({ limits: [LIMIT] }) })
    expect(screen.getByText('position · in range')).toHaveClass('bench-window__state')
    expect(screen.getByText('Limits -90° to 90°. Source: datasheet.')).toBeInTheDocument()
  })
})

describe('ActuatorWindow: the limits line follows the design sentence (entry 235)', () => {
  it('writes the limits line in the design order with unit symbols', () => {
    const rated = (
      quantity: string,
      lo: number | null,
      hi: number,
      unit: string
    ): PartViewBound => ({
      ...LIMIT,
      quantity,
      lo,
      hi,
      unit,
      source: 'config' as const
    })
    const position = { ...LIMIT, lo: -150, hi: 150, source: 'config' as const }
    const others = [rated('current', null, 2, 'A'), rated('temperature', null, 70, 'degC')]
    const all = [...others, rated('voltage', 6, 8.4, 'V'), position]
    renderWindow({ part: part({ limits: all }) })
    expect(
      screen.getByText(
        'Limits -150° to 150°, rated current 2 A, rated voltage 6 V to 8.4 V, rated temperature 70 °C. Source: your config.'
      )
    ).toHaveClass('bench-window__line')
  })

  it('starts the limits line with Rated when the part has no position limit', () => {
    const current = { ...LIMIT, quantity: 'current', lo: null, hi: 1.2, unit: 'A' }
    renderWindow({ part: part({ limits: [current] }) })
    expect(screen.getByText('Rated current 1.2 A. Source: datasheet.')).toBeInTheDocument()
  })
})

describe('ActuatorWindow: findings, footer and identifying', () => {
  it('tints only while an open finding names the shown channel', () => {
    renderWindow({ part: part({ bands: [BAND] }), findings: [finding('elbow.position')] })
    expect(document.querySelector('.bench-plot')).toHaveAttribute('data-tinted')
    expect(document.querySelector('.bench-plot__band--finding')).not.toBeNull()
    expect(screen.getByText('elbow position drifts from its command')).toHaveAttribute(
      'title',
      'elbow position drifts from its command'
    )
  })

  it('tints for a sensor_out_of_range finding, whose evidence names the position, not a channel', () => {
    const outOfRange: Finding = {
      ...finding('elbow.position'),
      rule_id: 'sensor_out_of_range',
      headline: 'elbow position 97° past its 90° limit',
      evidence: { position: 97, bound: 90, side: 'hi', commanded: 80, unit: 'deg', samples: 6 }
    }
    renderWindow({
      part: part({ bands: [BAND], limits: [LIMIT] }),
      findings: [outOfRange]
    })
    expect(document.querySelector('.bench-plot')).toHaveAttribute('data-tinted')
    expect(document.querySelector('.bench-plot__band--finding')).not.toBeNull()
    expect(screen.getByText('elbow position 97° past its 90° limit')).toHaveClass(
      'bench-window__state'
    )
    expect(screen.queryByText('position · in range')).toBeNull()
  })

  it('does not tint for a finding on another channel, and still shows its tag', () => {
    renderWindow({ part: part({ bands: [BAND] }), findings: [finding('elbow.current')] })
    expect(document.querySelector('.bench-plot')).not.toHaveAttribute('data-tinted')
    expect(document.querySelector('.bench-plot__band--finding')).toBeNull()
    expect(screen.getByRole('button', { name: 'Finding F1' })).toBeInTheDocument()
  })

  it('stops tinting when another signal is shown', () => {
    renderWindow({ findings: [finding('elbow.position')], pick: 'elbow.current' })
    expect(document.querySelector('.bench-plot')).not.toHaveAttribute('data-tinted')
  })
})

describe('ActuatorWindow: the footer and identifying', () => {
  it('reads its rate, drops, device and clock word in the footer', () => {
    renderWindow()
    expect(screen.getByText('50 Hz · 0 dropped · via USB adapter · clock ok')).toHaveClass(
      'bench-window__footer'
    )
  })

  it.each([
    ['aligned', 'clock ok'],
    ['estimating', 'estimating'],
    ['as_sent', 'as sent'],
    [null, 'clock unknown']
  ] as const)("ends the footer with the link's clock word for %s", (state, word) => {
    renderWindow({ link: clocked(state) })
    expect(screen.getByText(`50 Hz · 0 dropped · via USB adapter · ${word}`)).toHaveClass(
      'bench-window__footer'
    )
  })

  it('reads no clock word with no link', () => {
    renderWindow({ link: null })
    const footer = document.querySelector('.bench-window__footer')
    expect(footer).toHaveTextContent('drops not counted')
    expect(footer?.textContent).not.toMatch(/clock|estimating|as sent/)
  })

  it('reads drops not counted when the link has no count, and the ref with no headline', () => {
    act(() => useDeviceStore.setState({ devices: [] }))
    renderWindow({ link: { ...LINK, dropped: null } })
    expect(
      screen.getByText('50 Hz · drops not counted · via serial:ttyUSB0 · clock ok')
    ).toBeInTheDocument()
  })

  it('shows Identifying and only the rate while its board is identified', () => {
    renderWindow({ part: part({ status: { kind: 'identifying', at: null, session_id: null } }) })
    expect(screen.getByText('Identifying')).toBeInTheDocument()
    expect(screen.getByText('50 Hz')).toHaveClass('bench-window__rate')
    expect(screen.queryByRole('combobox')).toBeNull()
  })
})
