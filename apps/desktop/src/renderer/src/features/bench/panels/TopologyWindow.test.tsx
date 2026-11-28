// SOLUSDEV-330 P2-20: the Topology window (live-bench.md §6, "Topology"): the session's link rows,
// grouped by whose computer carries them, each with its health, its chain when it carries exactly
// one part, and the stale line. The server counts rates and drops; the window only words them.
// P3-09: a labelled row sits under its host's name, the health adds the delay, and every group
// ends with its clocks line.
import { act, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { DetectedDeviceOut } from '../../../lib/api/hardware'
import { useDeviceStore } from '../../hardware/deviceStore'
import type {
  BenchPart,
  PartView,
  SessionLink,
  SessionLinkClock,
  SessionLinkFacts,
  SessionStream
} from '../benchScreen.types'
import type { BenchLinkRow } from '../data/benchLinkRows'
import { linkCarries } from './benchPanelRows'
import { TopologyWindow } from './TopologyWindow'

const NOW = Date.UTC(2026, 10, 18, 10, 0, 10)

const link = (extra: Partial<SessionLink> = {}): SessionLink => ({
  source: 'serial:ttyUSB0',
  device_ref: 'serial:ttyUSB0',
  label: null,
  carrier: 'serial',
  status: 'connected',
  rate_hz: 50,
  packets: 500,
  dropped: 0,
  lost_pct: 0,
  last_at: new Date(NOW - 500).toISOString(),
  resolved: true,
  brain_id: null,
  delay_ms: null,
  resets: 0,
  wraps: 0,
  clock: null,
  ...extra
})
const HOST_CLOCK: SessionLinkClock = {
  state: 'host',
  basis: 'wall',
  stamped_by: 'host',
  offset_ms: 0,
  jitter_ms: null,
  method: null,
  measured_at: null
}
/** The headings of the groups, in drawing order. */
const headings = (): (string | null)[] =>
  Array.from(document.querySelectorAll('.bench-links__heading')).map((node) => node.textContent)
const row = (extra: Partial<SessionLink> = {}, mine = true, sessionId = 's1'): BenchLinkRow => ({
  sessionId,
  mine,
  link: link(extra)
})
const part = (id: string, name: string, keys: string[]): BenchPart => ({
  partId: id,
  itemId: id,
  addedAt: 1,
  kind: 'actuator',
  view: {
    entity_id: id,
    name,
    model: null,
    root_id: id,
    robot_id: null,
    robot_name: null,
    robot_in_graph: null,
    in_graph: true,
    plain: false,
    device_keys: keys,
    channels: [],
    limits: [],
    bands: [],
    status: { kind: 'connected', at: null, session_id: 's1' },
    subassembly: null,
    cad_node_id: null,
    truncated: false
  } satisfies PartView
})
const ELBOW = part('elbow-id', 'elbow', ['serial:ttyUSB0/elbow'])
const WRIST = part('wrist-id', 'wrist', ['serial:ttyUSB0/wrist'])
const IMU = part('imu-id', 'imu', ['serial:ttyACM0'])

const show = (links: BenchLinkRow[], parts: BenchPart[] = []): void => {
  render(<TopologyWindow links={links} parts={parts} span={2} />)
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] })
  vi.setSystemTime(NOW)
  act(() => {
    useDeviceStore.setState({
      devices: [{ device_ref: 'serial:ttyUSB0', headline: 'USB adapter' } as DetectedDeviceOut]
    })
  })
})
afterEach(() => {
  vi.useRealTimers()
})

describe('TopologyWindow', () => {
  it('is a frame titled Topology with the links kind word', () => {
    show([row()])
    const frame = screen.getByRole('region', { name: 'Topology' })
    expect(frame).toHaveAttribute('data-kind', 'topology')
    expect(frame).toHaveAttribute('data-span', '2')
    expect(within(frame).getByText('links')).toBeInTheDocument()
  })

  it('groups rows by whose computer carries them and draws no empty group', () => {
    show([
      row({}, true, 's1'),
      row({ source: 'serial:ttyACM1', device_ref: 'serial:ttyACM1' }, false, 's2'),
      row({ source: 'sim:arm', device_ref: null, carrier: 'sim' }, true, 's3')
    ])
    expect(screen.getByRole('list', { name: 'This computer' })).toBeInTheDocument()
    expect(screen.getByRole('list', { name: "A teammate's computer" })).toBeInTheDocument()
    expect(screen.getByRole('list', { name: 'Simulator' })).toBeInTheDocument()
    const sim = screen.getByRole('list', { name: 'Simulator' })
    expect(within(sim).getByText('sim:arm')).toBeInTheDocument()
  })

  it('draws only the groups that have rows', () => {
    show([row()])
    expect(screen.getByRole('list', { name: 'This computer' })).toBeInTheDocument()
    expect(screen.queryByRole('list', { name: "A teammate's computer" })).toBeNull()
    expect(screen.queryByRole('list', { name: 'Simulator' })).toBeNull()
  })

  it("names a row by this computer's device headline and words its health", () => {
    show([row()])
    expect(screen.getByText('USB adapter')).toBeInTheDocument()
    expect(screen.getByText('serial · 50 Hz · 0 dropped')).toBeInTheDocument()
  })

  it("names a teammate's row by its device ref, as text", () => {
    show([row({ source: '<b>ref</b>', device_ref: '<b>ref</b>' }, false)])
    expect(screen.getByText('<b>ref</b>')).toBeInTheDocument()
    expect(document.querySelector('b')).toBeNull()
  })

  it("does not lend this computer's headline to a teammate's link", () => {
    show([row({}, false)])
    expect(screen.queryByText('USB adapter')).toBeNull()
    expect(screen.getByText('serial:ttyUSB0')).toBeInTheDocument()
  })
})

describe('TopologyWindow: health, chains and the stale line', () => {
  it('leaves the carrier word out when the link has none', () => {
    show([row({ carrier: null })])
    expect(screen.getByText('50 Hz · 0 dropped')).toBeInTheDocument()
  })

  it('reads the loss share from 0.1% and drops not counted for a null count', () => {
    show([
      row({ dropped: 3, lost_pct: 0.2 }),
      row({ source: 'serial:ttyACM0', device_ref: 'serial:ttyACM0', dropped: null, lost_pct: null })
    ])
    expect(screen.getByText('serial · 50 Hz · 0.2% lost')).toBeInTheDocument()
    expect(screen.getByText('serial · 50 Hz · drops not counted')).toBeInTheDocument()
  })

  it('draws the chain of every link that carries exactly one part', () => {
    show([row(), row({ source: 'serial:ttyACM0', device_ref: 'serial:ttyACM0' })], [ELBOW, IMU])
    expect(screen.getByText('This computer › USB adapter › elbow')).toBeInTheDocument()
    expect(screen.getByText('This computer › serial:ttyACM0 › imu')).toBeInTheDocument()
  })

  it('draws no chain for a link that carries two parts', () => {
    show([row()], [ELBOW, WRIST])
    expect(screen.queryByText(/›/)).toBeNull()
  })

  it('reads last data 4 s ago on a stale link', () => {
    show([row({ status: 'stale', last_at: new Date(NOW - 4000).toISOString() })])
    expect(screen.getByText('last data 4 s ago')).toBeInTheDocument()
  })

  it('draws Clocks: unknown and no delay for rows with no clock', () => {
    show([row({ status: 'stale', last_at: null })], [ELBOW])
    expect(screen.getByText('Clocks: unknown')).toBeInTheDocument()
    expect(screen.queryByText(/\bms\b|delay/i)).toBeNull()
  })
})

describe('TopologyWindow: host names, delay and the clocks line', () => {
  it('puts labelled rows under their label, before the other groups', () => {
    show([
      row({ source: 'serial:ttyACM1', device_ref: 'serial:ttyACM1' }, false, 's2'),
      row({ source: 'sim:arm', device_ref: null, carrier: 'sim' }, true, 's3'),
      row({ label: 'bench computer' }, true, 's1'),
      row({}, true, 's4'),
      row({ source: 'serial:ttyACM2', device_ref: 'serial:ttyACM2', label: 'rig' }, false, 's5')
    ])
    expect(headings()).toEqual([
      'bench computer',
      'rig',
      'This computer',
      "A teammate's computer",
      'Simulator'
    ])
    const bench = screen.getByRole('list', { name: 'bench computer' })
    expect(within(bench).getByText('USB adapter')).toBeInTheDocument()
  })

  it("starts the chain with the group's label", () => {
    show([row({ label: 'bench computer' })], [ELBOW])
    expect(screen.getByText('bench computer › USB adapter › elbow')).toBeInTheDocument()
  })

  it('adds the delay to the health line when the link has one', () => {
    show([
      row({ delay_ms: 2 }),
      row({ source: 'serial:ttyACM0', device_ref: 'serial:ttyACM0', delay_ms: 0.4 }),
      row({ source: 'serial:ttyACM1', device_ref: 'serial:ttyACM1', delay_ms: 3200 }),
      row({ source: 'serial:ttyACM2', device_ref: 'serial:ttyACM2' })
    ])
    expect(screen.getByText('serial · 50 Hz · 0 dropped · 2 ms delay')).toBeInTheDocument()
    expect(screen.getByText('serial · 50 Hz · 0 dropped · <1 ms delay')).toBeInTheDocument()
    expect(screen.getByText('serial · 50 Hz · 0 dropped · 3.2 s delay')).toBeInTheDocument()
    expect(screen.getByText('serial · 50 Hz · 0 dropped')).toBeInTheDocument()
  })

  it('reads a negative delay as the clock ahead, and one under 1 ms as <1 ms delay', () => {
    show([
      row({ delay_ms: -298 }),
      row({ source: 'serial:ttyACM0', device_ref: 'serial:ttyACM0', delay_ms: -0.4 })
    ])
    expect(screen.getByText('serial · 50 Hz · 0 dropped · clock ahead 298 ms')).toBeInTheDocument()
    expect(screen.getByText('serial · 50 Hz · 0 dropped · <1 ms delay')).toBeInTheDocument()
  })

  it('ends each group with its clocks line', () => {
    show([
      row({ label: 'bench computer', clock: HOST_CLOCK }, true, 's1'),
      row({ clock: { ...HOST_CLOCK, state: 'as_sent', stamped_by: 'device' }, wraps: 2 }),
      row({ source: 'sim:arm', device_ref: null, carrier: 'sim' }, true, 's3')
    ])
    const lastLines = Array.from(document.querySelectorAll('.bench-links__group')).map(
      (group) => group.lastElementChild?.textContent
    )
    expect(lastLines).toEqual(['Clocks: aligned', 'Clocks: as sent · 2 wraps', 'Clocks: unknown'])
  })

  it('draws a label as text', () => {
    show([row({ label: '<b>host</b>' })], [ELBOW])
    expect(headings()).toEqual(['<b>host</b>'])
    expect(screen.getByText('<b>host</b> › USB adapter › elbow')).toBeInTheDocument()
    expect(document.querySelector('b')).toBeNull()
  })
})

// P3 review round 2 (entry 10, ruling D2.1): `clock ahead` only on a link the host does not stamp.
describe('TopologyWindow: the delay of a host-stamped link', () => {
  it('reads a negative delay on a host clock as <1 ms delay, and as the clock ahead on as_sent', () => {
    show([
      row({ delay_ms: -300, clock: HOST_CLOCK }),
      row({
        source: 'serial:ttyACM0',
        device_ref: 'serial:ttyACM0',
        delay_ms: -298,
        clock: { ...HOST_CLOCK, state: 'as_sent', basis: 'since_boot', stamped_by: 'device' }
      })
    ])
    expect(screen.getByText('serial · 50 Hz · 0 dropped · <1 ms delay')).toBeInTheDocument()
    expect(screen.getByText('serial · 50 Hz · 0 dropped · clock ahead 298 ms')).toBeInTheDocument()
    expect(screen.getAllByText(/clock ahead/)).toHaveLength(1)
  })
})

// P10-23: a robot computer draws one line from its brain's rows, its video line, the rows relayed
// through it under it, and its clocks line; every other group stays as it was.
const ORIN = '11111111-1111-4111-8111-111111111111'
const ARDUINO = '33333333-3333-4333-8333-333333333333'
const robotFacts = (extra: Partial<SessionLinkFacts> = {}): SessionLinkFacts => ({
  late: 0,
  rejected: 0,
  fallback_reason: null,
  error: null,
  encoders: [],
  via_brain_id: null,
  ...extra
})
const orin = (extra: Partial<SessionLink> = {}, mine = true): BenchLinkRow =>
  row(
    {
      source: 'ssh:SHA256:orin',
      device_ref: 'ssh:SHA256:orin',
      label: 'Jetson Orin',
      carrier: 'udp',
      rate_hz: 200,
      packets: 999,
      dropped: 1,
      lost_pct: 0.1,
      brain_id: ORIN,
      facts: robotFacts({ encoders: ['x264'] }),
      ...extra
    },
    mine
  )
const orinStream: SessionStream = {
  stream_id: 'st-orin',
  part_id: 'cam-id',
  device_id: '/image',
  kind: 'video',
  codec: 'avc1.42E01F',
  width: 1280,
  height: 720,
  fps: 30,
  status: 'live',
  started_at: '2026-11-18T10:00:00Z',
  ended_at: null,
  end_reason: null,
  units: 0,
  bytes: 0,
  facts: { stamped_by: 'device', brain_id: ORIN, encoder: 'x264', encoder_cpu_pct: 35 }
}

describe('TopologyWindow: a robot computer', () => {
  it('draws its line, its video line with the CPU and its clocks line, as text', () => {
    render(
      <TopologyWindow
        links={[orin({ clock: HOST_CLOCK }), row()]}
        parts={[]}
        span={2}
        streams={[orinStream]}
      />
    )
    const computer = screen.getByRole('list', { name: 'Jetson Orin' })
    expect(within(computer).getByText('Jetson Orin: UDP 200 Hz · 0.1% lost')).toBeInTheDocument()
    expect(
      within(computer).getByText('video: x264 (software) · 35% CPU on the robot')
    ).toBeInTheDocument()
    expect(
      within(computer.parentElement as HTMLElement).getByText('Clocks: aligned')
    ).toBeInTheDocument()
    expect(headings()).toEqual(['This computer'])
    expect(screen.getByText('serial · 50 Hz · 0 dropped')).toBeInTheDocument()
  })

  it('says why its link left UDP, and draws a relayed row under it', () => {
    const relay = row({
      source: 'serial:ttyACM0',
      device_ref: 'serial:ttyACM0',
      label: 'arduino (through Jetson Orin)',
      carrier: 'ssh',
      brain_id: ARDUINO,
      status: 'unreachable',
      facts: robotFacts({
        via_brain_id: ORIN,
        error: 'Solus only listens to this device: its driver tried to send.'
      })
    })
    show([orin({ carrier: 'ssh', facts: robotFacts({ fallback_reason: 'udp_silent' }) }), relay])
    const computer = screen.getByRole('list', { name: 'Jetson Orin' })
    expect(
      within(computer).getByText('Jetson Orin: SSH 200 Hz · 0.1% lost · UDP did not arrive')
    ).toBeInTheDocument()
    expect(
      within(computer).getByText('arduino (through Jetson Orin): SSH 50 Hz · 0% lost')
    ).toBeInTheDocument()
    expect(
      within(computer).getByText('Solus only listens to this device: its driver tried to send.')
    ).toBeInTheDocument()
    expect(computer.querySelector('[data-status="unreachable"]')).not.toBeNull()
    expect(headings()).toEqual([])
  })

  it("renders a robot computer's name as text", () => {
    show([orin({ label: '<img src=x>' }, false)])
    expect(screen.getByText('<img src=x>: UDP 200 Hz · 0.1% lost')).toBeInTheDocument()
    expect(document.querySelector('img')).toBeNull()
  })

  it('draws no computer line for a computer hidden from the viewer', () => {
    show([orin({ brain_id: null, label: null }, false)])
    expect(screen.queryByText(/: UDP 200 Hz/)).toBeNull()
    expect(headings()).toEqual(["A teammate's computer"])
  })
})

describe('linkCarries', () => {
  it("matches a part whose device key is the link's source or under it", () => {
    expect(linkCarries(link(), ELBOW.view)).toBe(true)
    expect(linkCarries(link({ source: 'serial:ttyACM0' }), IMU.view)).toBe(true)
    expect(linkCarries(link(), IMU.view)).toBe(false)
    expect(linkCarries(link({ source: 'serial:ttyUSB' }), ELBOW.view)).toBe(false)
  })
})
