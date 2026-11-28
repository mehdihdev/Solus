// SOLUSDEV-330 P2-17: an IMU's window (live-bench.md §6, "IMU"): three values and three overlaid
// plots for the picked group, a group select of the groups the part has, the rates line beside the
// orientation group when the part streams rotation rates, and the footer with no device (P3-09:
// ending with the link's clock word).
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchDeviceRecent, BenchSignalSeries } from '../../../lib/api/resources'
import { BenchRealtimeContext, type BenchRealtimeData } from '../BenchRealtime'
import type { BenchPart, PartView, SessionLink } from '../benchScreen.types'
import { benchSampleRing } from '../data/benchSampleRing'
import type { PartWindowProps } from './ActuatorWindow'
import { ImuWindow } from './ImuWindow'

const IMU = '00000000-0000-4000-8000-000000000031'
const DEVICE = 'serial:ttyUSB1/imu'

const series = (signal: string, last: number): BenchSignalSeries => ({
  signal,
  points: [
    { timestamp: '2026-11-18T10:00:00Z', value: last + 1 },
    { timestamp: '2026-11-18T10:00:01Z', value: last }
  ]
})
const ORIENTATION = [series('imu.roll', 1.5), series('imu.pitch', -2), series('imu.yaw', 90)]
const ACCEL = [series('imu.accel_x', 0.1), series('imu.accel_y', 0.2), series('imu.accel_z', 9.8)]
const GYRO = [series('imu.gyro_x', 0.4), series('imu.gyro_y', 0.1), series('imu.gyro_z', 0)]

const view = (signals: BenchSignalSeries[]): PartView => ({
  entity_id: IMU,
  name: 'imu',
  model: 'imu board',
  root_id: IMU,
  robot_id: null,
  robot_name: null,
  robot_in_graph: null,
  in_graph: true,
  plain: false,
  device_keys: [DEVICE],
  channels: signals.map((s) => ({
    name: s.signal,
    unit: s.signal.includes('gyro') ? 'deg/s' : null,
    display: 'plot',
    range: null,
    role: null,
    declared: true,
    live: true
  })),
  limits: [],
  bands: [],
  status: { kind: 'connected', at: null, session_id: null },
  subassembly: null,
  cad_node_id: null,
  truncated: false
})
const devices = (signals: BenchSignalSeries[]): BenchDeviceRecent[] => [
  { device_id: DEVICE, resolved_entity_id: IMU, signals }
]
const LINK: SessionLink = {
  source: 'serial:ttyUSB1',
  device_ref: 'serial:ttyUSB1',
  label: null,
  carrier: 'serial',
  status: 'connected',
  rate_hz: 100,
  packets: 1000,
  dropped: 0,
  lost_pct: 0,
  last_at: null,
  resolved: true,
  brain_id: null,
  delay_ms: 1.5,
  resets: 0,
  wraps: 0,
  clock: {
    state: 'host',
    basis: 'wall',
    stamped_by: 'host',
    offset_ms: 0,
    jitter_ms: 0.5,
    method: null,
    measured_at: null
  }
}
const realtime = (rows: BenchDeviceRecent[]): BenchRealtimeData => ({
  project: 'p1',
  ready: true,
  blocked: false,
  clock: 0,
  devices: rows,
  receivedAt: 0,
  focused: null,
  events: [],
  eventsFailed: false
})

function renderImu(
  signals: BenchSignalSeries[],
  props: Partial<PartWindowProps> = {}
): ReturnType<typeof vi.fn> {
  const rows = devices(signals)
  benchSampleRing.ingest('scope', rows, Date.now())
  const onPick = vi.fn()
  const part: BenchPart = { partId: IMU, itemId: IMU, addedAt: 1, view: view(signals), kind: 'imu' }
  render(
    <BenchRealtimeContext.Provider value={realtime(rows)}>
      <ImuWindow
        part={part}
        span={2}
        check={undefined}
        link={LINK}
        findings={[]}
        pick={undefined}
        onPick={onPick}
        mountedAt={0}
        {...props}
      />
    </BenchRealtimeContext.Provider>
  )
  return onPick
}

const values = (): string[] =>
  [...document.querySelectorAll('.bench-imu__value')].map((node) => node.textContent ?? '')

beforeEach(() => {
  benchSampleRing.reset()
})

describe('ImuWindow', () => {
  it('shows three values and three overlaid plots for the picked group', () => {
    renderImu([...ORIENTATION, ...ACCEL, ...GYRO])
    const region = screen.getByRole('region', { name: 'imu · imu board' })
    expect(region).toHaveAttribute('data-kind', 'imu')
    expect(values()).toEqual(['roll1.5', 'pitch-2', 'yaw90'])
    expect(region.querySelectorAll('.bench-plot [data-trace]')).toHaveLength(3)
    for (const trace of region.querySelectorAll('.bench-plot [data-trace]')) {
      expect(trace).toHaveAttribute('viewBox', '0 0 240 64')
      expect(trace).toHaveAttribute('preserveAspectRatio', 'none')
    }
  })

  it('lists only the groups the part has and reports the pick', () => {
    const onPick = renderImu([...ACCEL, ...GYRO])
    const select = screen.getByRole('combobox', { name: 'Signal for imu' })
    const options = screen.getAllByRole('option').map((option) => option.textContent)
    expect(options).toEqual(['Acceleration', 'Rotation rate'])
    expect(select).toHaveValue('accel')
    expect(values()).toEqual(['accel_x0.1', 'accel_y0.2', 'accel_z9.8'])
    fireEvent.change(select, { target: { value: 'gyro' } })
    expect(onPick).toHaveBeenCalledWith(IMU, 'gyro')
  })

  it('shows the stored group', () => {
    renderImu([...ORIENTATION, ...ACCEL, ...GYRO], { pick: 'gyro' })
    expect(screen.getByRole('combobox')).toHaveValue('gyro')
    expect(values()).toEqual(['gyro_x0.4 °/s', 'gyro_y0.1 °/s', 'gyro_z0 °/s'])
  })

  it('shows the rates line with the orientation group when the part streams rotation rates', () => {
    renderImu([...ORIENTATION, ...ACCEL, ...GYRO])
    expect(screen.getByText('rates 0.4 · 0.1 · 0.0 °/s')).toBeInTheDocument()
  })

  it('has no rates line with another group shown', () => {
    renderImu([...ORIENTATION, ...ACCEL, ...GYRO], { pick: 'accel' })
    expect(screen.queryByText(/^rates /)).toBeNull()
  })

  it('has no rates line when the part streams no rotation rates', () => {
    renderImu([...ORIENTATION, ...ACCEL])
    expect(screen.queryByText(/^rates /)).toBeNull()
  })

  it('reads its rate, drops and clock word in the footer, with no device', () => {
    renderImu([...ORIENTATION, ...ACCEL, ...GYRO])
    expect(screen.getByText('100 Hz · 0 dropped · clock ok')).toHaveClass('bench-window__footer')
  })

  it.each([
    ['estimating', 'estimating'],
    ['as_sent', 'as sent']
  ] as const)("ends the footer with the link's clock word for %s", (state, word) => {
    const clock = LINK.clock === null ? null : { ...LINK.clock, state }
    renderImu([...ORIENTATION], { link: { ...LINK, clock } })
    expect(screen.getByText(`100 Hz · 0 dropped · ${word}`)).toHaveClass('bench-window__footer')
  })

  it('reads clock unknown for a link with no clock, and no word with no link', () => {
    renderImu([...ORIENTATION], { link: { ...LINK, clock: null } })
    expect(screen.getByText('100 Hz · 0 dropped · clock unknown')).toHaveClass(
      'bench-window__footer'
    )
    cleanup()
    renderImu([...ORIENTATION], { link: null })
    const footer = document.querySelector('.bench-window__footer')
    expect(footer).toHaveTextContent('drops not counted')
    expect(footer?.textContent).not.toMatch(/clock|estimating|as sent/)
  })

  it('shows no rate taken from the ring when the link counted none', () => {
    renderImu([...ORIENTATION], { link: { ...LINK, rate_hz: null } })
    expect(screen.getByText('0 dropped · clock ok')).toHaveClass('bench-window__footer')
    expect(document.body.textContent).not.toMatch(/Hz/)
  })
})

const QUAT = [
  series('imu.quat_w', 0.9),
  series('imu.quat_x', 0.1),
  series('imu.quat_y', 0.2),
  series('imu.quat_z', 0.3)
]
const MAG = [series('imu.mag_x', 30), series('imu.mag_y', 31), series('imu.mag_z', 32)]
const TEMPERATURE = series('imu.temperature', 41)
const optionTexts = (): (string | null)[] =>
  screen.getAllByRole('option').map((option) => option.textContent)

describe('ImuWindow: every signal of the part can be shown', () => {
  it('shows all four components of a quaternion in its orientation group', () => {
    renderImu(QUAT)
    expect(optionTexts()).toEqual(['Orientation'])
    expect(values()).toEqual(['quat_w0.9', 'quat_x0.1', 'quat_y0.2', 'quat_z0.3'])
    expect(document.querySelectorAll('.bench-plot [data-trace]')).toHaveLength(4)
  })

  it("lists the part's other signals after its groups, as single choices", () => {
    renderImu([...QUAT, ...MAG, TEMPERATURE])
    const options = screen.getAllByRole('option')
    expect(options[0]).toHaveTextContent('Orientation')
    expect(options.map((option) => option.getAttribute('value'))).toEqual([
      'orientation',
      'imu.mag_x',
      'imu.mag_y',
      'imu.mag_z',
      'imu.temperature'
    ])
    expect(options[options.length - 1]).toHaveTextContent('Temperature')
  })

  it('reports a single signal picked and shows its value and one plot', () => {
    const onPick = renderImu([...QUAT, TEMPERATURE])
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'imu.temperature' } })
    expect(onPick).toHaveBeenCalledWith(IMU, 'imu.temperature')
  })

  it('shows the stored single signal', () => {
    renderImu([...QUAT, TEMPERATURE], { pick: 'imu.temperature' })
    expect(screen.getByRole('combobox')).toHaveValue('imu.temperature')
    expect(values()).toEqual(['temperature41'])
    expect(document.querySelectorAll('.bench-plot [data-trace]')).toHaveLength(1)
  })

  it('keeps an Euler orientation and a quaternion apart, each whole', () => {
    renderImu([...ORIENTATION, ...QUAT])
    expect(optionTexts()).toEqual(['Orientation', 'Quaternion'])
    expect(values()).toEqual(['roll1.5', 'pitch-2', 'yaw90'])
  })

  it('offers only the groups when the part has nothing else', () => {
    renderImu([...ORIENTATION, ...ACCEL, ...GYRO])
    expect(optionTexts()).toEqual(['Orientation', 'Acceleration', 'Rotation rate'])
  })
})
