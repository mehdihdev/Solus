// SOLUSDEV-330 P2-10: a part's signals (live-bench.md Appendix B, "A part's signals").
import { beforeEach, describe, expect, it } from 'vitest'
import type { BenchDeviceRecent, BenchSignalSeries } from '../../../lib/api/resources'
import { useAuthStore } from '../../../store/authStore'
import type { PartView, PartViewChannel } from '../benchScreen.types'
import { resolvePartSignals, type HeldSignals } from './benchPartSignals'
import { benchSampleRing } from './benchSampleRing'

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const ELBOW = uuid(12)
const WRIST = uuid(13)

const channel = (name: string, extra: Partial<PartViewChannel> = {}): PartViewChannel => ({
  name,
  unit: null,
  display: 'plot',
  range: null,
  role: null,
  declared: true,
  live: false,
  ...extra
})
const view = (id: string, channels: PartViewChannel[], deviceKeys = ['bus/elbow']): PartView => ({
  entity_id: id,
  name: 'elbow',
  model: 'servo A',
  root_id: uuid(10),
  robot_id: uuid(10),
  robot_name: 'arm',
  robot_in_graph: true,
  in_graph: true,
  plain: false,
  device_keys: deviceKeys,
  channels,
  limits: [],
  bands: [],
  status: { kind: 'connected', at: null, session_id: uuid(30) },
  subassembly: null,
  cad_node_id: null,
  truncated: false
})
const series = (signal: string, extra: Partial<BenchSignalSeries> = {}): BenchSignalSeries => ({
  signal,
  points: [{ timestamp: '2026-11-18T10:00:00Z', value: 1, unit: 'frame-unit' }],
  ...extra
})
const device = (
  id: string,
  part: string | null,
  signals: BenchSignalSeries[]
): BenchDeviceRecent => ({
  device_id: id,
  resolved_entity_id: part,
  signals
})
const names = (rows: readonly { signal: string }[]): string[] => rows.map((row) => row.signal)

describe('resolvePartSignals', () => {
  it('lists the live signals of the part with display, range and role from the frame', () => {
    const elbow = view(ELBOW, [channel('elbow.position', { unit: 'deg', display: 'plot' })])
    const live = device('bus/elbow', ELBOW, [
      series('elbow.position', {
        display: 'angle',
        range: { min: -90, max: 90 },
        display_role: 'primary'
      })
    ])

    expect(resolvePartSignals(elbow, [live])).toEqual([
      {
        deviceId: 'bus/elbow',
        signal: 'elbow.position',
        label: 'Position',
        unit: 'deg',
        display: 'angle',
        range: { min: -90, max: 90 },
        role: 'primary',
        live: true,
        commanded: null
      }
    ])
  })

  it('takes the unit from the part view only: a live signal the view does not list has none', () => {
    const elbow = view(ELBOW, [channel('elbow.position', { unit: 'deg' })])
    const live = device('bus/elbow', ELBOW, [series('elbow.position'), series('elbow.load_ratio')])

    const signals = resolvePartSignals(elbow, [live])

    expect(signals.map((s) => [s.signal, s.unit, s.display, s.range, s.role])).toEqual([
      ['elbow.position', 'deg', 'plot', null, null],
      ['elbow.load_ratio', null, 'plot', null, null]
    ])
  })

  it('marks a declared channel with no live series, on the first device key', () => {
    const elbow = view(ELBOW, [
      channel('elbow.position', { unit: 'deg', display: 'angle', range: { min: -90, max: 90 } }),
      channel('elbow.temperature', { unit: 'degC', role: 'diagnostic' }),
      channel('elbow.load_ratio', { declared: false, live: true })
    ])
    const live = device('bus/elbow', ELBOW, [series('elbow.position')])

    const signals = resolvePartSignals(elbow, [live])

    expect(names(signals)).toEqual(['elbow.position', 'elbow.temperature'])
    expect(signals[1]).toEqual({
      deviceId: 'bus/elbow',
      signal: 'elbow.temperature',
      label: 'Temperature',
      unit: 'degC',
      display: 'plot',
      range: null,
      role: 'diagnostic',
      live: false,
      commanded: null
    })
  })
})

describe('a silent part and a shared bus', () => {
  it('lists every declared channel of a silent part, with no device when it has no key', () => {
    const silent = view(ELBOW, [channel('a0'), channel('a1')], [])

    const signals = resolvePartSignals(silent, [])

    expect(signals.map((s) => [s.signal, s.label, s.deviceId, s.live])).toEqual([
      ['a0', 'A0', null, false],
      ['a1', 'A1', null, false]
    ])
    expect(resolvePartSignals(view(ELBOW, []), [])).toEqual([])
  })

  it('gives each part of one bus only the device that resolved to it', () => {
    const devices = [
      device('bus/elbow', ELBOW, [series('elbow.position')]),
      device('bus/wrist', WRIST, [series('wrist.position')]),
      device('bus/unknown', null, [series('a0')])
    ]

    const elbow = resolvePartSignals(view(ELBOW, [channel('elbow.position')]), devices)
    const wrist = resolvePartSignals(
      view(WRIST, [channel('wrist.position')], ['bus/wrist']),
      devices
    )

    expect(elbow.map((s) => [s.deviceId, s.signal])).toEqual([['bus/elbow', 'elbow.position']])
    expect(wrist.map((s) => [s.deviceId, s.signal])).toEqual([['bus/wrist', 'wrist.position']])
  })
})

describe('the order and the words of a part signal', () => {
  it('puts the primary role first, then declared order, then the name', () => {
    const elbow = view(ELBOW, [
      channel('elbow.position'),
      channel('elbow.current'),
      channel('elbow.temperature'),
      channel('elbow.voltage')
    ])
    const live = device('bus/elbow', ELBOW, [
      series('elbow.zeta'),
      series('elbow.current', { display_role: 'diagnostic' }),
      series('elbow.alpha'),
      series('elbow.voltage', { display_role: 'primary' }),
      series('elbow.position', { display_role: 'primary' })
    ])

    expect(names(resolvePartSignals(elbow, [live]))).toEqual([
      'elbow.position',
      'elbow.temperature',
      'elbow.voltage',
      'elbow.alpha',
      'elbow.zeta',
      'elbow.current'
    ])
  })

  it('draws commanded_position under position, not as an entry of its own', () => {
    const elbow = view(ELBOW, [
      channel('elbow.position'),
      channel('elbow.commanded_position'),
      channel('elbow.current')
    ])
    const live = device('bus/elbow', ELBOW, [
      series('elbow.position'),
      series('elbow.commanded_position'),
      series('elbow.current')
    ])

    const signals = resolvePartSignals(elbow, [live])

    expect(signals.map((s) => [s.signal, s.label, s.commanded])).toEqual([
      ['elbow.position', 'Position', 'elbow.commanded_position'],
      ['elbow.current', 'Current', null]
    ])
  })

  it('keeps a commanded signal that has no measured twin as an entry', () => {
    const elbow = view(ELBOW, [channel('elbow.commanded_torque')])

    const signals = resolvePartSignals(elbow, [])

    expect(signals.map((s) => [s.signal, s.label, s.commanded])).toEqual([
      ['elbow.commanded_torque', 'Commanded torque', null]
    ])
  })
})

describe('the label of a part signal', () => {
  it('words a label as the sentence-case quantity', () => {
    const part = view(ELBOW, [
      channel('m.position'),
      channel('m.current'),
      channel('m.temperature'),
      channel('m.voltage'),
      channel('m.load'),
      channel('m.load_ratio'),
      channel('IMU.ACCEL_X')
    ])

    expect(resolvePartSignals(part, []).map((s) => s.label)).toEqual([
      'Position',
      'Current',
      'Temperature',
      'Voltage',
      'Load',
      'Load ratio',
      'Accel x'
    ])
  })

  it('keeps the sentence-case labels of a part two devices resolve to', () => {
    const part = view(ELBOW, [channel('position'), channel('load_ratio')], ['brainA/7', 'brainB/7'])
    const both = ['brainA/7', 'brainB/7'].map((id) =>
      device(id, ELBOW, [series('position'), series('load_ratio')])
    )

    expect(resolvePartSignals(part, both).map((s) => s.label)).toEqual(['Position', 'Load ratio'])
  })

  it('keeps the channel names of two signals with the same quantity', () => {
    const part = view(ELBOW, [
      channel('left.position'),
      channel('right.position'),
      channel('m.current')
    ])

    expect(resolvePartSignals(part, []).map((s) => s.label)).toEqual([
      'left.position',
      'right.position',
      'Current'
    ])
  })
})

// ---- SOLUSDEV-330 P2 fixes (DD-data-layer) ----

const at = (timestamp: string): Partial<BenchSignalSeries> => ({
  points: [{ timestamp, value: 1 }]
})
const NONE: HeldSignals = () => []

describe('a part two devices resolve to', () => {
  const arm = (): PartView =>
    view(
      ELBOW,
      [channel('position'), channel('commanded_position'), channel('load_ratio')],
      ['brainA/7', 'brainB/7']
    )
  const brain = (id: string, timestamp = '2026-11-18T10:00:00Z'): BenchDeviceRecent =>
    device(id, ELBOW, [
      series('position', at(timestamp)),
      series('commanded_position', at(timestamp)),
      series('load_ratio', at(timestamp))
    ])

  it('lists a signal once when two devices resolve to the part', () => {
    const result = resolvePartSignals(arm(), [brain('brainA/7'), brain('brainB/7')], NONE)

    expect(names(result)).toEqual(['position', 'load_ratio'])
    expect(result.map((s) => s.label)).toEqual(['Position', 'Load ratio'])
    expect(result[0].commanded).toBe('commanded_position')
    expect(new Set(names(result)).size).toBe(result.length)
  })

  it('takes the device with the newest point, and the first device on a tie', () => {
    const newer = [brain('brainA/7'), brain('brainB/7', '2026-11-18T10:00:05Z')]
    expect(resolvePartSignals(arm(), newer, NONE).map((s) => s.deviceId)).toEqual([
      'brainB/7',
      'brainB/7'
    ])

    const tied = [brain('brainA/7'), brain('brainB/7')]
    expect(resolvePartSignals(arm(), tied, NONE).map((s) => s.deviceId)).toEqual([
      'brainA/7',
      'brainA/7'
    ])
  })
})

describe('a part whose devices left the realtime source', () => {
  beforeEach(() => {
    useAuthStore.setState({ status: 'authenticated', user: { email: 'ana@example.test' } })
    benchSampleRing.reset()
  })

  it('keys a silent declared channel on the device key the ring holds a series for', () => {
    const part = view(ELBOW, [channel('position')], ['ext-ref', 'sim-dev'])
    const held: HeldSignals = (id) => (id === 'sim-dev' ? ['position'] : [])

    expect(resolvePartSignals(part, [], held)).toEqual([
      expect.objectContaining({ deviceId: 'sim-dev', signal: 'position', live: false })
    ])
    expect(resolvePartSignals(part, [], NONE)[0].deviceId).toBe('ext-ref')
  })

  it('keeps listing the last live signals of a part that declares none', () => {
    const part = view(ELBOW, [], ['board-1'])
    const held: HeldSignals = (id) => (id === 'board-1' ? ['a1', 'a0'] : [])

    expect(resolvePartSignals(part, [], held).map((s) => [s.deviceId, s.signal, s.live])).toEqual([
      ['board-1', 'a0', false],
      ['board-1', 'a1', false]
    ])
  })

  it('reads the ring by default, and a live device still wins', () => {
    const part = view(ELBOW, [channel('position')], ['ext-ref', 'sim-dev'])
    benchSampleRing.ingest(
      'scope',
      [
        device('sim-dev', ELBOW, [series('position'), series('current')]),
        device('ext-ref', ELBOW, [series('current')])
      ],
      1
    )

    expect(resolvePartSignals(part, []).map((s) => [s.deviceId, s.signal, s.live])).toEqual([
      ['sim-dev', 'position', false],
      ['ext-ref', 'current', false]
    ])
    const live = [device('sim-dev', ELBOW, [series('current')])]
    expect(resolvePartSignals(part, live).map((s) => [s.deviceId, s.signal, s.live])).toEqual([
      ['sim-dev', 'position', false],
      ['sim-dev', 'current', true]
    ])
  })

  it('lists nothing the ring holds under a key that now resolves to something else', () => {
    const part = view(ELBOW, [], ['bus/elbow'])
    const held: HeldSignals = () => ['elbow.position']

    expect(resolvePartSignals(part, [device('bus/elbow', WRIST, [])], held)).toEqual([])
  })

  it('keeps a key the realtime source lists unresolved, as for a sim alias after its session', () => {
    const part = view(ELBOW, [channel('position')], ['ext-ref', 'sim-dev'])
    const bare = view(ELBOW, [], ['sim-dev'])
    const held: HeldSignals = (id) => (id === 'sim-dev' ? ['position'] : [])
    const unresolved = [device('sim-dev', null, [])]

    expect(resolvePartSignals(part, unresolved, held)).toEqual([
      expect.objectContaining({ deviceId: 'sim-dev', signal: 'position', live: false })
    ])
    expect(resolvePartSignals(bare, unresolved, held).map((s) => [s.deviceId, s.live])).toEqual([
      ['sim-dev', false]
    ])
  })
})
