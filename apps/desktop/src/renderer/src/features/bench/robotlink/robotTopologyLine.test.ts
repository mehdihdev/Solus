// SOLUSDEV-330 P10-23: Topology's line for a robot computer (spec 1.9, 1.10, 1.19; decision 41,
// 10.4 and 10.8). One line per computer from the rows of its brain, the rows relayed through it
// drawn under it, the carrier and why it fell back, the encoders and their CPU, the clocks line.
// The server counts and measures; these tests check the words only.
import { describe, expect, it } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import type {
  SessionLink,
  SessionLinkClock,
  SessionLinkFacts,
  SessionStream
} from '../benchScreen.types'
import { groupClocksLine } from '../data/benchClockWords'
import { linkRows, type BenchLinkRow } from '../data/benchLinkRows'
import { robotComputerLines } from './robotTopologyLine'

const ORIN = '11111111-1111-4111-8111-111111111111'
const PI = '22222222-2222-4222-8222-222222222222'
const ARDUINO = '33333333-3333-4333-8333-333333333333'
const ORIN_REF = 'ssh:SHA256:orin'
const PI_REF = 'ssh:SHA256:pi'

const facts = (extra: Partial<SessionLinkFacts> = {}): SessionLinkFacts => ({
  late: 0,
  rejected: 0,
  fallback_reason: null,
  error: null,
  encoders: [],
  via_brain_id: null,
  ...extra
})
const link = (extra: Partial<SessionLink> = {}): SessionLink => ({
  source: ORIN_REF,
  device_ref: ORIN_REF,
  label: 'Jetson Orin',
  carrier: 'udp',
  status: 'connected',
  rate_hz: 200,
  packets: 999,
  dropped: 1,
  lost_pct: 0.1,
  last_at: '2026-11-23T10:00:00Z',
  resolved: true,
  brain_id: ORIN,
  delay_ms: null,
  resets: 0,
  wraps: 0,
  clock: null,
  facts: facts(),
  ...extra
})
const row = (extra: Partial<SessionLink> = {}, mine = true): BenchLinkRow => ({
  sessionId: 's1',
  mine,
  link: link(extra)
})
const relayed = (extra: Partial<SessionLink> = {}): BenchLinkRow =>
  row({
    source: 'serial:ttyACM0',
    device_ref: 'serial:ttyACM0',
    label: 'arduino (through Jetson Orin)',
    carrier: 'ssh',
    rate_hz: 50,
    packets: 500,
    dropped: 0,
    lost_pct: 0,
    brain_id: ARDUINO,
    facts: facts({ via_brain_id: ORIN }),
    ...extra
  })
const stream = (brainId: string, cpu: number | null): SessionStream => ({
  stream_id: `st-${brainId.slice(0, 2)}-${cpu ?? 'none'}`,
  part_id: 'cam-id',
  device_id: '/image',
  kind: 'video',
  codec: 'avc1.42E01F',
  width: 1280,
  height: 720,
  fps: 30,
  status: 'live',
  started_at: '2026-11-23T10:00:00Z',
  ended_at: null,
  end_reason: null,
  units: 0,
  bytes: 0,
  facts: { stamped_by: 'device', brain_id: brainId, encoder: 'x264', encoder_cpu_pct: cpu }
})
const ALIGNED: SessionLinkClock = {
  state: 'aligned',
  basis: 'since_boot',
  stamped_by: 'device',
  offset_ms: 1_700_000_000_000,
  jitter_ms: 0.4,
  method: 'udp-echo',
  measured_at: '2026-11-23T10:00:00Z'
}

const only = (links: BenchLinkRow[]): ReturnType<typeof robotComputerLines>['computers'][0] => {
  const { computers } = robotComputerLines(links)
  expect(computers).toHaveLength(1)
  return computers[0]
}

describe('a robot computer line', () => {
  it("renders the Design's sample from one fixture row", () => {
    expect(only([row()]).line).toBe('Jetson Orin: UDP 200 Hz · 0.1% lost')
  })

  it('is one line per computer from the rows of its brain, rates summed, lost from the counts', () => {
    const unresolved = row({
      device_ref: null,
      brain_id: null,
      label: null,
      resolved: false,
      rate_hz: 50,
      packets: 1000,
      dropped: 3,
      lost_pct: 0.3
    })
    const pi = row({ source: PI_REF, device_ref: PI_REF, label: 'pi-4', brain_id: PI })
    const { computers, rest } = robotComputerLines([row({ rate_hz: 150 }), unresolved, pi])
    expect(computers.map((computer) => computer.line)).toEqual([
      'Jetson Orin: UDP 200 Hz · 0.2% lost',
      'pi-4: UDP 200 Hz · 0.1% lost'
    ])
    expect(rest).toEqual([])
  })

  it('reads the carrier word of the busiest row', () => {
    expect(only([row({ carrier: 'ssh' })]).line).toBe('Jetson Orin: SSH 200 Hz · 0.1% lost')
  })

  it.each([
    ['udp_silent', 'ssh', 'Jetson Orin: SSH 200 Hz · 0.1% lost · UDP did not arrive'],
    ['udp_stopped', 'ssh', 'Jetson Orin: SSH 200 Hz · 0.1% lost · UDP stopped arriving'],
    ['ssh_only', 'ssh', 'Jetson Orin: SSH 200 Hz · 0.1% lost · SSH only'],
    [
      'no_cipher',
      'ssh',
      'Jetson Orin: SSH 200 Hz · 0.1% lost · SSH only: no cipher on this computer'
    ]
  ] as const)('says why it fell back (%s)', (reason, carrier, line) => {
    expect(only([row({ carrier, facts: facts({ fallback_reason: reason }) })]).line).toBe(line)
  })

  it('adds late and refused only when not 0, summed over the rows', () => {
    const quiet = only([row({ facts: facts({ late: 0, rejected: 0 }) })]).line
    expect(quiet).not.toMatch(/late|refused/)
    const noisy = only([
      row({ facts: facts({ late: 2, rejected: 1 }) }),
      row({ device_ref: null, brain_id: null, resolved: false, facts: facts({ late: 1 }) })
    ]).line
    expect(noisy).toBe('Jetson Orin: UDP 400 Hz · 0.1% lost · 3 late · 1 refused')
  })

  it('adds the delay the server measured', () => {
    expect(only([row({ delay_ms: 4 })]).line).toBe(
      'Jetson Orin: UDP 200 Hz · 0.1% lost · 4 ms delay'
    )
  })

  it('words a row with no rate or no drop count with the bench words', () => {
    expect(only([row({ rate_hz: null, dropped: null, lost_pct: null })]).line).toBe(
      'Jetson Orin: UDP · drops not counted'
    )
  })

  it('shows its fixed error sentence', () => {
    const lost = 'The link to the robot computer was lost.'
    expect(only([row({ status: 'stale', facts: facts({ error: lost }) })])).toMatchObject({
      status: 'stale',
      error: lost
    })
  })
})

// P10 on-screen record, defect 2: a robot link counts no drops itself; the server's `lost_pct`
// is the loss, and an unknown loss keeps the wireflow's form, `{carrier} {rate} Hz · ...`.
describe("a robot computer line's loss", () => {
  it("reads the server's lost_pct when the rows count no drops", () => {
    const line = only([row({ rate_hz: 171, dropped: null, lost_pct: 5.2, delay_ms: 3 })]).line
    expect(line).toBe('Jetson Orin: UDP 171 Hz · 5.2% lost · 3 ms delay')
  })

  it('keeps `{carrier} {rate} Hz` and says drops not counted when the loss is unknown', () => {
    const line = only([row({ rate_hz: 171, dropped: null, lost_pct: null, delay_ms: 3 })]).line
    expect(line).toBe('Jetson Orin: UDP 171 Hz · drops not counted · 3 ms delay')
  })

  it('weighs the rows lost_pct by their packets', () => {
    const line = only([
      row({ rate_hz: 100, packets: 300, dropped: null, lost_pct: 4 }),
      row({
        device_ref: null,
        brain_id: null,
        resolved: false,
        rate_hz: 50,
        packets: 100,
        dropped: null,
        lost_pct: 0
      })
    ]).line
    expect(line).toBe('Jetson Orin: UDP 150 Hz · 3% lost')
  })
})

describe('the video line', () => {
  it('names each encoder word and the CPU the robot reported for its streams', () => {
    const computer = robotComputerLines(
      [row({ facts: facts({ encoders: ['hardware', 'x264', 'vp8'] }) })],
      [stream(ORIN, 12.4), stream(ORIN, 20), stream(PI, 50), stream(ORIN, null)]
    ).computers[0]
    expect(computer.video).toBe(
      'video: hardware H.264, x264 (software), VP8 (software) · 32% CPU on the robot'
    )
  })

  it('leaves the CPU out when no stream reported one, and the line out with no encoder', () => {
    expect(only([row({ facts: facts({ encoders: ['x264'] }) })]).video).toBe(
      'video: x264 (software)'
    )
    expect(only([row()]).video).toBeNull()
  })

  it('reads no CPU from an ended stream', () => {
    const ended = { ...stream(ORIN, 40), status: 'ended' as const }
    const computer = robotComputerLines([row({ facts: facts({ encoders: ['x264'] }) })], [ended])
    expect(computer.computers[0].video).toBe('video: x264 (software)')
  })
})

describe('the rows relayed through a computer', () => {
  it('are drawn under it with their own carrier and label, and taken from the rest', () => {
    const serial = row({
      source: 'serial:ttyUSB0',
      device_ref: 'serial:ttyUSB0',
      label: null,
      brain_id: null,
      carrier: 'serial'
    })
    const { computers, rest } = robotComputerLines([row(), relayed(), serial])
    expect(computers[0].relayed).toEqual([
      {
        key: 's1:serial:ttyACM0',
        status: 'connected',
        line: 'arduino (through Jetson Orin): SSH 50 Hz · 0% lost',
        error: null
      }
    ])
    expect(rest).toEqual([serial])
  })

  it("keep a relayed row's fixed refusal sentence", () => {
    const sentence = 'Solus only listens to this device: its driver tried to send.'
    const via = relayed({
      status: 'unreachable',
      facts: facts({ via_brain_id: ORIN, error: sentence })
    })
    expect(only([row(), via]).relayed[0]).toMatchObject({ status: 'unreachable', error: sentence })
  })

  it('stay with the rest when their computer is not drawn', () => {
    const via = relayed()
    expect(robotComputerLines([via])).toEqual({ computers: [], rest: [via] })
  })
})

describe('who sees what', () => {
  it('draws no computer line for a computer hidden from the viewer (no brain id)', () => {
    const hidden = row({ brain_id: null })
    expect(robotComputerLines([hidden])).toEqual({ computers: [], rest: [hidden] })
  })

  it('a teammate (no unresolved rows) sees the computer line from resolved rows only', () => {
    const resolved = row({ rate_hz: 150, packets: 999, dropped: 1 })
    const unresolved = row({
      device_ref: null,
      brain_id: null,
      resolved: false,
      rate_hz: 50,
      packets: 1000,
      dropped: 3
    })
    expect(only([resolved, unresolved]).line).toBe('Jetson Orin: UDP 200 Hz · 0.2% lost')
    const teammate = only([{ ...resolved, mine: false }])
    expect(teammate.line).toBe('Jetson Orin: UDP 150 Hz · 0.1% lost')
  })

  it('leaves a row that is no robot computer to the rest', () => {
    const board = row({ source: 'udp:esp32', device_ref: 'udp:esp32', label: 'ESP32 (base)' })
    const serial = row({ carrier: 'serial', source: 'serial:x', device_ref: 'serial:x' })
    expect(robotComputerLines([board, serial])).toEqual({ computers: [], rest: [board, serial] })
  })
})

describe('the clocks line and the wire', () => {
  it("ends a computer with its rows' clocks line", () => {
    const rows = [row({ clock: ALIGNED, wraps: 1 }), relayed()]
    expect(only(rows).clocks).toBe(groupClocksLine(rows.map((item) => item.link)))
  })

  it('a malformed key changes nothing else of the line', () => {
    const session = {
      id: 's1',
      status: 'active',
      mine: true,
      links: [
        {
          ...link({ carrier: 'ssh', facts: undefined }),
          late: 'many',
          rejected: 2,
          fallback_reason: 'udp_silent',
          encoders: ['x264', 'h265'],
          via_brain_id: null
        }
      ]
    } as unknown as BenchSession
    const computer = only(linkRows([session]))
    expect(computer.line).toBe(
      'Jetson Orin: SSH 200 Hz · 0.1% lost · UDP did not arrive · 2 refused'
    )
    expect(computer.video).toBeNull()
  })
})
