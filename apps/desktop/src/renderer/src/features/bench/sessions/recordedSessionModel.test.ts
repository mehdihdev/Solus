// SOLUSDEV-330 P4-10: the session view's model (spec 1.15; live-bench.md §11a). Rows are built on
// the desktop from the run's overview and `sensors`, grouped by the part view's sub-assembly; the
// clock, the ticks and the session line count from `summary.started_at` (V1).
import { describe, expect, it } from 'vitest'
import type {
  RunDetail,
  RunFindingRecord,
  RunOverviewRow,
  RunPacket,
  SensorReference
} from '../runs/runsApi'
import { BENCH_COPY } from '../benchCopy.constants'
import {
  buildRecordedRows,
  formatSessionClock,
  originLeadMs,
  recordedBucketMs,
  rowKindOf,
  sessionLine,
  sessionTicks,
  type RecordedGroup
} from './recordedSessionModel'

const STARTED = '2026-11-19T14:05:00.000Z'
const MINUTE = 60_000
const HOUR = 60 * MINUTE

function overviewRow(deviceId: string, signal: string): RunOverviewRow {
  return {
    device_id: deviceId,
    signal,
    unit: null,
    count: 4,
    first_at: STARTED,
    last_at: STARTED,
    min: 0,
    max: 1,
    lo: [0, null, 0.5],
    hi: [1, null, 0.7]
  }
}

interface PartSeed {
  id: string
  device: string
  signals?: string[]
}

function finding(id: string, subjects: string[]): RunFindingRecord {
  return {
    finding_id: id,
    rule_id: 'stall',
    subjects,
    severity: 'warning',
    count: 1,
    first_seen: STARTED,
    last_seen: STARTED
  }
}

interface DetailSeed {
  parts: PartSeed[]
  raw?: PartSeed[]
  findings?: RunFindingRecord[]
  sensors?: SensorReference[]
  startedAt?: string
  endedAt?: string | null
}

function detailOf(seed: DetailSeed): RunDetail {
  const startedAt = seed.startedAt ?? STARTED
  const seeded = [...seed.parts, ...(seed.raw ?? [])]
  const overview = seeded.flatMap((p) =>
    (p.signals ?? ['position']).map((s) => overviewRow(p.device, s))
  )
  return {
    summary: {
      id: 'run-1',
      robot_id: null,
      session_id: null,
      name: 'Session',
      origin: 'live',
      status: 'completed',
      started_at: startedAt,
      ended_at: seed.endedAt === undefined ? startedAt : seed.endedAt,
      packet_count: 0,
      drop_count: 0,
      artifact_id: null
    },
    manifest: {
      schema_version: 3,
      robot_id: null,
      started_at: startedAt,
      packets: [],
      sensors: seed.sensors ?? [],
      parts: seed.parts.map((p) => ({
        entity_id: p.id,
        name: `${p.id} name`,
        device_id: p.device
      })),
      snapshots: [],
      findings: seed.findings ?? [],
      overview
    }
  }
}

const noGroup = (): string | null => null
const rowNames = (groups: readonly RecordedGroup[]): string[] =>
  groups.flatMap((g) => g.rows.map((r) => r.name))

describe('rowKindOf', () => {
  it('reads an imu from an attitude, acceleration or rotation word in a last segment', () => {
    expect(rowKindOf(['imu.roll'])).toBe('imu')
    expect(rowKindOf(['pitch', 'temperature'])).toBe('imu')
    expect(rowKindOf(['yaw'])).toBe('imu')
    expect(rowKindOf(['quaternion_w'])).toBe('imu')
    expect(rowKindOf(['orientation'])).toBe('imu')
    expect(rowKindOf(['accel_x'])).toBe('imu')
    expect(rowKindOf(['body.gyro_z'])).toBe('imu')
  })

  it('reads an actuator from a position, current, velocity, torque, commanded or load word', () => {
    expect(rowKindOf(['elbow.position'])).toBe('actuator')
    expect(rowKindOf(['current'])).toBe('actuator')
    expect(rowKindOf(['velocity'])).toBe('actuator')
    expect(rowKindOf(['torque'])).toBe('actuator')
    expect(rowKindOf(['commanded_angle'])).toBe('actuator')
    expect(rowKindOf(['LOAD'])).toBe('actuator')
  })

  it('prefers an imu over an actuator and reads anything else as a scalar', () => {
    expect(rowKindOf(['position', 'gyro_x'])).toBe('imu')
    expect(rowKindOf(['temperature', 'voltage'])).toBe('scalar')
    expect(rowKindOf(['roll.temperature'])).toBe('scalar')
    expect(rowKindOf([])).toBe('scalar')
  })

  it('never reads a camera, even from a signal named like one', () => {
    expect(rowKindOf(['cam_temp'])).toBe('scalar')
    expect(rowKindOf(['camera', 'video'])).toBe('scalar')
  })
})

describe('buildRecordedRows', () => {
  it('gives a one-part run one open row in one group, which draws no header', () => {
    const groups = buildRecordedRows(detailOf({ parts: [{ id: 'p1', device: 'd1' }] }), noGroup)

    expect(groups).toHaveLength(1)
    expect(groups[0].open).toBe(true)
    expect(groups[0].rows).toEqual([
      {
        key: 'part:p1',
        partId: 'p1',
        name: 'p1 name',
        kind: 'actuator',
        deviceId: 'd1',
        signals: [overviewRow('d1', 'position')],
        findingIds: []
      }
    ])
  })

  it('groups a 14-part run by sub-assembly, collapsed unless a group holds a finding', () => {
    const parts = Array.from({ length: 14 }, (_, i) => ({ id: `p${i + 1}`, device: `d${i + 1}` }))
    const groupOf = (id: string): string | null => (Number(id.slice(1)) <= 6 ? 'Arm' : 'Base')
    const detail = detailOf({ parts, findings: [finding('f1', ['p9'])] })

    const groups = buildRecordedRows(detail, groupOf)

    expect(groups.map((g) => [g.label, g.open, g.rows.length])).toEqual([
      ['Arm · 6 parts', false, 6],
      ['Base · 8 parts', true, 8]
    ])
    expect(groups[1].rows.find((r) => r.partId === 'p9')?.findingIds).toEqual(['f1'])
    expect(groups[1].rows.find((r) => r.partId === 'p8')?.findingIds).toEqual([])
  })

  it('puts the parts with no sub-assembly in one group after the named ones', () => {
    const parts = [
      { id: 'p1', device: 'd1' },
      { id: 'p2', device: 'd2' },
      { id: 'p3', device: 'd3' }
    ]
    const groupOf = (id: string): string | null => (id === 'p2' ? 'Arm' : null)

    const groups = buildRecordedRows(detailOf({ parts }), groupOf)

    expect(groups.map((g) => g.label)).toEqual(['Arm · 1 part', 'Other · 2 parts'])
    expect(groups.every((g) => !g.open)).toBe(true)
  })

  it('reads a camera or a lidar only from a sensor reference naming the part’s device', () => {
    const sensor: SensorReference = {
      artifact_id: 'a1',
      timestamp: STARTED,
      kind: 'lidar',
      device_id: 'd2'
    }
    const parts = [
      { id: 'p1', device: 'd1', signals: ['cam_temp'] },
      { id: 'p2', device: 'd2', signals: ['range'] }
    ]

    const noSensors = buildRecordedRows(detailOf({ parts }), noGroup)
    const withSensor = buildRecordedRows(detailOf({ parts, sensors: [sensor] }), noGroup)

    expect(noSensors[0].rows.map((r) => r.kind)).toEqual(['scalar', 'scalar'])
    expect(withSensor[0].rows.map((r) => r.kind)).toEqual(['scalar', 'lidar'])
  })
})

// SOLUSDEV-330 P5-16 RV3: a camera part with recorded video gets its row in a run with an overview
// though it has no overview row; with no camera sensor there is no camera row.
describe('buildRecordedRows: a camera with video and no overview row', () => {
  const video = (deviceId: string, artifactId: string): SensorReference => ({
    artifact_id: artifactId,
    timestamp: STARTED,
    kind: 'camera',
    device_id: deviceId,
    segment: {
      from_at: STARTED,
      to_at: STARTED,
      codec: 'avc1.42E01F',
      producer: 'solus-desktop',
      width: 640,
      height: 360,
      frame_count: 15
    }
  })

  it('gives the part one camera row with no signals', () => {
    const parts = [
      { id: 'p1', device: 'd1' },
      { id: 'cam', device: 'd-cam', signals: [] }
    ]
    const sensors = [video('d-cam', 'v1'), video('d-cam', 'v2')]

    const rows = buildRecordedRows(detailOf({ parts, sensors }), noGroup).flatMap((g) => g.rows)

    const cameras = rows.filter((r) => r.kind === 'camera')
    expect(cameras).toHaveLength(1)
    expect(cameras[0]).toMatchObject({ partId: 'cam', deviceId: 'd-cam', signals: [] })
  })

  it('gives no camera row to a run with no camera sensor, even with a channel named cam_temp', () => {
    const parts = [
      { id: 'p1', device: 'd1', signals: ['cam_temp'] },
      { id: 'cam', device: 'd-cam', signals: [] }
    ]

    const rows = buildRecordedRows(detailOf({ parts }), noGroup).flatMap((g) => g.rows)

    expect(rows.map((r) => [r.partId, r.kind])).toEqual([['p1', 'scalar']])
  })
})

describe('buildRecordedRows: raw rows and edges', () => {
  it('gives a device with overview rows and no part a raw row in the unmapped group', () => {
    const detail = detailOf({
      parts: [{ id: 'p1', device: 'd1' }],
      raw: [{ id: 'x', device: 'usb:0001', signals: ['a', 'b'] }]
    })

    const groups = buildRecordedRows(detail, () => 'Arm')

    expect(groups.map((g) => g.label)).toEqual(['Arm · 1 part', BENCH_COPY.session.unmapped])
    expect(groups[1].rows).toHaveLength(1)
    expect(groups[1].rows[0]).toMatchObject({
      key: 'device:usb:0001',
      partId: null,
      name: 'usb:0001',
      kind: 'raw',
      deviceId: 'usb:0001'
    })
    expect(groups[1].rows[0].signals.map((s) => s.signal)).toEqual(['a', 'b'])
  })

  it('leaves out a part with no overview rows when the run has an overview', () => {
    const detail = detailOf({ parts: [{ id: 'p1', device: 'd1' }] })
    const extra = {
      ...detail,
      manifest: {
        ...detail.manifest,
        parts: [...detail.manifest.parts, { entity_id: 'p2', name: 'quiet', device_id: 'd9' }]
      }
    }

    expect(rowNames(buildRecordedRows(extra, noGroup))).toEqual(['p1 name'])
  })

  it('opens the unmapped group when a finding names its device', () => {
    const detail = detailOf({
      parts: [{ id: 'p1', device: 'd1' }],
      raw: [{ id: 'x', device: 'usb:0001' }],
      findings: [finding('f2', ['usb:0001'])]
    })

    const groups = buildRecordedRows(detail, noGroup)

    expect(groups.map((g) => [g.label, g.open])).toEqual([
      ['Other · 1 part', false],
      [BENCH_COPY.session.unmapped, true]
    ])
    expect(groups[1].rows[0].findingIds).toEqual(['f2'])
  })

  it('never builds two rows for one part listed twice', () => {
    const detail = detailOf({ parts: [{ id: 'p1', device: 'd1' }] })
    const twice = {
      ...detail,
      manifest: { ...detail.manifest, parts: [...detail.manifest.parts, ...detail.manifest.parts] }
    }

    expect(rowNames(buildRecordedRows(twice, noGroup))).toEqual(['p1 name'])
  })
})

const msAfter = (ms: number): string => new Date(Date.parse(STARTED) + ms).toISOString()
const packet = (device: string, ms: number, values: Record<string, number>): RunPacket => ({
  device_id: device,
  timestamp: msAfter(ms),
  values,
  units: { position: 'deg' }
})

/** A run with no overview (a sim run, a run from before P4, an import): its sample only. */
function sampleOnly(
  packets: RunPacket[],
  origin: RunDetail['summary']['origin'] = 'sim'
): RunDetail {
  const detail = detailOf({
    parts: [
      { id: 'p1', device: 'd1' },
      { id: 'p2', device: 'd2' }
    ],
    endedAt: msAfter(MINUTE)
  })
  return {
    ...detail,
    summary: { ...detail.summary, origin },
    manifest: {
      ...detail.manifest,
      schema_version: 2 as const,
      packets,
      overview: undefined,
      overview_bucket_ms: 0
    }
  }
}

describe('buildRecordedRows: a run with no overview', () => {
  const packets = [
    packet('d1', 0, { position: 1, current: 0.5 }),
    packet('d1', 30_000, { position: 3 }),
    packet('d1', 59_000, { position: 2 }),
    packet('usb:0001', 10_000, { a: 4 })
  ]

  it('draws one row per part from its parts and its sample, a raw row for a device with none', () => {
    const groups = buildRecordedRows(sampleOnly(packets), noGroup)

    expect(rowNames(groups)).toEqual(['p1 name', 'p2 name', 'usb:0001'])
    const [p1, p2] = groups[0].rows
    expect(p1.signals.map((s) => s.signal)).toEqual(['position', 'current'])
    expect(p1.kind).toBe('actuator')
    expect(p2.signals).toEqual([])
    expect(groups[1].rows[0]).toMatchObject({ partId: null, deviceId: 'usb:0001' })
  })

  it('folds the sample into buckets of the sample’s width, with its count, unit and range', () => {
    const detail = sampleOnly(packets)
    const bucketMs = recordedBucketMs(detail)
    const position = buildRecordedRows(detail, noGroup)[0].rows[0].signals[0]

    expect(bucketMs).toBe(300)
    expect(position).toMatchObject({
      device_id: 'd1',
      unit: 'deg',
      count: 3,
      first_at: msAfter(0),
      last_at: msAfter(59_000),
      min: 1,
      max: 3
    })
    expect(position.lo).toHaveLength(200)
    expect([position.lo[0], position.hi[0]]).toEqual([1, 1])
    expect([position.lo[100], position.hi[100]]).toEqual([3, 3])
    expect([position.lo[196], position.lo[1]]).toEqual([2, null])
  })

  it('keeps the overview’s bucket width for a run that has an overview', () => {
    const detail = detailOf({ parts: [{ id: 'p1', device: 'd1' }] })
    expect(
      recordedBucketMs({ ...detail, manifest: { ...detail.manifest, overview_bucket_ms: 750 } })
    ).toBe(750)
  })

  it('still draws a row per part for a run with no sample at all', () => {
    expect(rowNames(buildRecordedRows(sampleOnly([], 'live'), noGroup))).toEqual([
      'p1 name',
      'p2 name'
    ])
  })
})

describe('buildRecordedRows: a run with no overview folds over its own span', () => {
  // A board with an unset clock: one packet stamped decades past a 5 minute run.
  const far = Date.parse('2099-01-01T00:00:00.000Z') - Date.parse(STARTED)
  const inRun = Array.from({ length: 10 }, (_, i) => packet('d1', i * 30_000, { position: i }))
  const fiveMinutes = (packets: RunPacket[]): RunDetail => {
    const base = sampleOnly(packets)
    return { ...base, summary: { ...base.summary, ended_at: msAfter(5 * MINUTE) } }
  }

  it('leaves one far-future packet out of the buckets and the range, and counts it', () => {
    const detail = fiveMinutes([...inRun, packet('d1', far, { position: 65_535 })])
    const position = buildRecordedRows(detail, noGroup)[0].rows[0].signals[0]

    expect(recordedBucketMs(detail)).toBe(1500)
    expect(position.hi.filter((v) => v !== null)).toHaveLength(10)
    expect(position.hi).not.toContain(65_535)
    // The collapsed trace's vertical range is the drawn values', so the row never flattens.
    expect(position).toMatchObject({
      count: 11,
      min: 0,
      max: 9,
      first_at: msAfter(0),
      last_at: msAfter(270_000)
    })
  })

  it('gives a signal whose packets all lie past the span its count and their values', () => {
    const detail = fiveMinutes([...inRun, packet('d1', far, { temp: 41 })])
    const temp = buildRecordedRows(detail, noGroup)[0].rows[0].signals.find(
      (s) => s.signal === 'temp'
    )
    const farAt = new Date(far + Date.parse(STARTED)).toISOString()

    expect(temp).toMatchObject({ count: 1, min: 41, max: 41, first_at: farAt, last_at: farAt })
    expect(temp?.hi.every((v) => v === null)).toBe(true)
  })

  // D5.1: placed as the server's overview places them (bench-runs.md O1, O5).
  it('keeps a sim run’s packets stamped 3 s before its start in bucket 0, its times and range', () => {
    const early = [packet('d1', -3000, { position: 99 }), packet('d1', -1500, { position: -7 })]
    const detail = fiveMinutes([...early, ...inRun])
    const position = buildRecordedRows(detail, noGroup)[0].rows[0].signals[0]

    expect(position).toMatchObject({
      count: 12,
      min: -7,
      max: 99,
      first_at: msAfter(-3000),
      last_at: msAfter(270_000)
    })
    expect([position.lo[0], position.hi[0]]).toEqual([-7, 99])
  })

  it('draws a packet 30 s past the run’s end in the last bucket', () => {
    const detail = fiveMinutes([...inRun, packet('d1', 5 * MINUTE + 30_000, { position: 42 })])
    const position = buildRecordedRows(detail, noGroup)[0].rows[0].signals[0]

    expect(position).toMatchObject({ count: 11, max: 42, last_at: msAfter(5 * MINUTE + 30_000) })
    expect([position.lo[199], position.hi[199]]).toEqual([42, 42])
  })

  it('counts a packet 2 min past the run’s end only', () => {
    const detail = fiveMinutes([...inRun, packet('d1', 7 * MINUTE, { position: 42 })])
    const position = buildRecordedRows(detail, noGroup)[0].rows[0].signals[0]

    expect(position).toMatchObject({ count: 11, max: 9, last_at: msAfter(270_000) })
    expect(position.hi).not.toContain(42)
  })

  it('folds a run still recording over its latest packet', () => {
    const base = sampleOnly([
      packet('d1', 0, { position: 1 }),
      packet('d1', 20_000, { position: 2 })
    ])
    const detail = { ...base, summary: { ...base.summary, ended_at: null } }
    expect(recordedBucketMs(detail)).toBe(100)
  })
})

describe('originLeadMs', () => {
  const firstAt = (ms: number): RunOverviewRow => ({
    ...overviewRow('d1', 'position'),
    first_at: msAfter(ms)
  })

  it('is 0 when no sample comes before started_at', () => {
    expect(originLeadMs(sampleOnly([packet('d1', 0, { position: 1 })]))).toBe(0)
    expect(originLeadMs(detailOf({ parts: [{ id: 'p1', device: 'd1' }] }))).toBe(0)
  })

  it('is how far the earliest sample packet comes before started_at', () => {
    const detail = sampleOnly([
      packet('d1', -3000, { position: 1 }),
      packet('d1', -1000, { position: 2 })
    ])
    expect(originLeadMs(detail)).toBe(3000)
  })

  it('counts an overview row’s first_at only for a run with full-rate segments', () => {
    const detail = detailOf({ parts: [{ id: 'p1', device: 'd1' }] })
    const early = { ...detail.manifest, overview: [firstAt(-2000)] }
    const segment = {
      artifact_id: 's1',
      index: 0,
      from_at: STARTED,
      to_at: STARTED,
      message_count: 1,
      bytes: 1
    }

    expect(originLeadMs({ ...detail, manifest: early })).toBe(0)
    expect(originLeadMs({ ...detail, manifest: { ...early, segments: [segment] } })).toBe(2000)
  })
})

describe('formatSessionClock', () => {
  it('reads minutes, seconds and tenths, with hours from an hour', () => {
    expect(formatSessionClock(0)).toBe('00:00.0')
    expect(formatSessionClock(134_349)).toBe('02:14.3')
    expect(formatSessionClock(HOUR + 134_300)).toBe('1:02:14.3')
    expect(formatSessionClock(59_999)).toBe('00:59.9')
  })

  it('never writes a minus sign or a bad number', () => {
    expect(formatSessionClock(-5_000)).toBe('00:00.0')
    expect(formatSessionClock(Number.NaN)).toBe('00:00.0')
  })
})

describe('sessionTicks', () => {
  it('ticks every minute while that gives at most 12', () => {
    expect(sessionTicks(42_000)).toEqual([0])
    expect(sessionTicks(3 * MINUTE + 42_000)).toEqual([0, MINUTE, 2 * MINUTE, 3 * MINUTE])
    expect(sessionTicks(11 * MINUTE)).toHaveLength(12)
  })

  it('steps to 2, 5, 10, 15, 30 or 60 minutes so there are never more than 12 ticks', () => {
    expect(sessionTicks(12 * MINUTE)[1]).toBe(2 * MINUTE)
    expect(sessionTicks(30 * MINUTE)[1]).toBe(5 * MINUTE)
    expect(sessionTicks(100 * MINUTE)[1]).toBe(10 * MINUTE)
    expect(sessionTicks(150 * MINUTE)[1]).toBe(15 * MINUTE)
    expect(sessionTicks(5 * HOUR)[1]).toBe(30 * MINUTE)
    expect(sessionTicks(10 * HOUR)[1]).toBe(HOUR)
    for (const span of [1, MINUTE, 59 * MINUTE, 7 * HOUR, 11 * HOUR, 40 * HOUR])
      expect(sessionTicks(span).length).toBeLessThanOrEqual(12)
  })

  it('has no tick for a span that is not a positive number', () => {
    expect(sessionTicks(0)).toEqual([0])
    expect(sessionTicks(-1)).toEqual([])
    expect(sessionTicks(Number.NaN)).toEqual([])
  })
})

describe('sessionLine', () => {
  const at = (iso: string): Date => new Date(iso)
  const local = (y: number, m: number, d: number, h: number, min: number, s = 0): string =>
    new Date(y, m, d, h, min, s).toISOString()

  it('reads today, yesterday or the date, then the duration and the part count', () => {
    const now = new Date(2026, 10, 19, 18, 0)
    const one = { parts: [{ id: 'p1', device: 'd1' }] }
    const today = detailOf({
      ...one,
      startedAt: local(2026, 10, 19, 14, 5),
      endedAt: local(2026, 10, 19, 14, 8, 42)
    })
    const yesterday = detailOf({
      ...one,
      startedAt: local(2026, 10, 18, 14, 5),
      endedAt: local(2026, 10, 18, 14, 5, 42)
    })
    const older = detailOf({
      parts: Array.from({ length: 14 }, (_, i) => ({ id: `p${i}`, device: `d${i}` })),
      startedAt: local(2026, 10, 12, 14, 5),
      endedAt: local(2026, 10, 12, 15, 8, 10)
    })

    expect(sessionLine(today, now)).toBe('Session · today 14:05 · 3 min 42 s · 1 part')
    expect(sessionLine(yesterday, now)).toBe('Session · yesterday 14:05 · 42 s · 1 part')
    expect(sessionLine(older, now)).toBe('Session · 12 Nov 14:05 · 1 h 3 min · 14 parts')
  })

  // P11-A item 9: the same length the sessions bar reads, rounded up to the whole second.
  it('rounds an ended session of under a second up to 1 s', () => {
    const started = new Date(2026, 10, 19, 14, 5).getTime()
    const short = detailOf({
      parts: [{ id: 'p1', device: 'd1' }],
      startedAt: new Date(started).toISOString(),
      endedAt: new Date(started + 940).toISOString()
    })
    expect(sessionLine(short, new Date(2026, 10, 19, 18, 0))).toBe(
      'Session · today 14:05 · 1 s · 1 part'
    )
  })

  it('counts a running session up to now', () => {
    const now = new Date(2026, 10, 19, 14, 5, 30)
    const running = detailOf({
      parts: [{ id: 'p1', device: 'd1' }],
      startedAt: local(2026, 10, 19, 14, 5),
      endedAt: null
    })

    expect(sessionLine(running, now)).toBe('Session · today 14:05 · 30 s · 1 part')
    expect(sessionLine(running, at(local(2026, 10, 19, 14, 4)))).toBe(
      'Session · today 14:05 · 0 s · 1 part'
    )
  })
})
