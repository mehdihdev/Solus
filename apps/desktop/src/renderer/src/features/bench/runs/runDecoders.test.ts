import { readFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it, vi } from 'vitest'
import { api } from '../../../lib/api/client'
import { decodeRunDetail, decodeRunList, decodeRunSummary } from './runDecoders'
import { compareRuns, getRun, importRun, listRuns, runFindings, startRun, stopRun } from './runsApi'
vi.mock('../../../lib/api/client', () => ({ api: { request: vi.fn() } }))
const id = '11111111-1111-4111-8111-111111111111'
const timestamp = '2026-01-01T00:00:00Z'
export const summary = {
  id,
  robot_id: id,
  session_id: null,
  name: 'Run',
  origin: 'synthetic',
  status: 'completed',
  started_at: timestamp,
  ended_at: timestamp,
  packet_count: 1,
  drop_count: 0,
  artifact_id: id
}
export const manifest = {
  schema_version: 1,
  robot_id: id,
  started_at: timestamp,
  packets: [
    {
      device_id: 'servo',
      timestamp,
      values: { position: 1 },
      units: { position: 'rad' },
      seq: 1,
      schema_version: 1
    }
  ],
  sensors: [],
  parts: [],
  snapshots: []
}
it.each([
  ['list rows', () => listRuns('p'), { runs: [{ ...summary, name: {} }], next_cursor: null }],
  [
    'baseline flag',
    () => listRuns('p'),
    { runs: [{ ...summary, baseline: 'yes' }], next_cursor: null }
  ],
  [
    'start',
    () => startRun('p', { robot_id: id, session_id: id, name: 'Run' }),
    { ...summary, packet_count: Infinity }
  ],
  ['stop', () => stopRun('p', id), { ...summary, drop_count: -1 }],
  [
    'import',
    () => importRun('p', { robot_id: id, artifact_id: id, name: 'Run', origin: 'synthetic' }),
    { ...summary, id: 'not-a-uuid' }
  ],
  ['detail', () => getRun('p', id), { summary, manifest: { ...manifest, packets: {} } }],
  [
    'findings',
    () => runFindings('p', id),
    {
      findings: [
        {
          entity_id: id,
          headline: {},
          explanation: 'x',
          detail: 'x',
          code_site: null,
          cad_revision: null,
          evidence: {}
        }
      ],
      insufficient: []
    }
  ],
  [
    'comparison',
    () => compareRuns('p', id, id),
    {
      config_changes: [],
      source_snapshots_changed: true,
      divergences: [
        {
          device_id: 'servo',
          signal: 'p',
          aligned_samples: 1,
          max_difference: Infinity,
          unit: 'rad'
        }
      ],
      clamp_attributions: [],
      insufficient: []
    }
  ]
] as const)('rejects malformed %s at the API boundary', async (_name, call, response) => {
  vi.mocked(api.request).mockResolvedValue(response)
  await expect(call()).rejects.toThrow(/Invalid run/)
})
it.each([
  { ...manifest, packets: [{ ...manifest.packets[0], values: { position: {} } }] },
  { ...manifest, packets: [{ ...manifest.packets[0], values: { position: NaN } }] },
  { ...manifest, packets: [{ ...manifest.packets[0], timestamp: '2026-02-31T00:00:00Z' }] },
  { ...manifest, packets: [{ ...manifest.packets[0], seq: Number.MAX_SAFE_INTEGER + 1 }] },
  { ...manifest, sensors: [{ artifact_id: id, timestamp, device_id: 'cam', kind: {} }] },
  { ...manifest, snapshots: [{ entity_id: id, kind: 'config', name: 'Config', data: {} }] },
  {
    ...manifest,
    parts: [{ entity_id: id, name: 'Servo', device_id: 'servo', stall_current_a: Infinity }]
  },
  { ...manifest, packets: Array(10001).fill(manifest.packets[0]) },
  { ...manifest, unexpected: true }
])('rejects malformed nested manifest %#', async (bad) => {
  vi.mocked(api.request).mockResolvedValue({ summary, manifest: bad })
  await expect(getRun('p', id)).rejects.toThrow(/Invalid run/)
})
it('accepts a bounded complete manifest and preserves original values', async () => {
  vi.mocked(api.request).mockResolvedValue({ summary, manifest })
  expect(await getRun('p', id)).toEqual({ summary, manifest })
})
it('keeps the baseline flag a list row and a detail summary carry', async () => {
  const marked = { ...summary, baseline: true }
  vi.mocked(api.request).mockResolvedValue({
    runs: [marked, { ...summary, baseline: false }],
    next_cursor: null
  })
  expect((await listRuns('p')).runs.map((run) => run.baseline)).toEqual([true, false])
  vi.mocked(api.request).mockResolvedValue({ summary: marked, manifest })
  expect((await getRun('p', id)).summary).toEqual(marked)
})
it('reads a simulated run (origin sim) and its pinned flag', async () => {
  const sim = { ...summary, origin: 'sim', pinned: true }
  vi.mocked(api.request).mockResolvedValue({ runs: [sim], next_cursor: null })
  expect((await listRuns('p')).runs[0]).toEqual(sim)
  vi.mocked(api.request).mockResolvedValue({ summary: sim, manifest })
  expect((await getRun('p', id)).summary).toEqual(sim)
  vi.mocked(api.request).mockResolvedValue({
    runs: [{ ...summary, origin: 'dream' }],
    next_cursor: null
  })
  await expect(listRuns('p')).rejects.toThrow()
})
it('reads a summary without a baseline key, as start, import and a live stop send it', async () => {
  vi.mocked(api.request).mockResolvedValue(summary)
  const started = await startRun('p', { robot_id: id, session_id: id, name: 'Run' })
  expect(started).toEqual(summary)
  expect(started.baseline).toBeUndefined()
  vi.mocked(api.request).mockResolvedValue({ runs: [summary], next_cursor: null })
  expect((await listRuns('p')).runs[0].baseline).toBeUndefined()
})

it('rejects oversized lists, text and aggregate manifest data before rendering', async () => {
  for (const payload of [
    { runs: Array(51).fill(summary), next_cursor: null },
    { runs: [summary], next_cursor: 'x'.repeat(2049) },
    { runs: [{ ...summary, name: 'x'.repeat(121) }], next_cursor: null }
  ]) {
    vi.mocked(api.request).mockResolvedValue(payload)
    await expect(listRuns('p')).rejects.toThrow(/Invalid run/)
  }
  vi.mocked(api.request).mockResolvedValue({
    summary,
    manifest: {
      ...manifest,
      snapshots: Array.from({ length: 130 }, () => ({
        entity_id: id,
        kind: 'config',
        name: 'Snapshot',
        data: 'x'.repeat(65536)
      }))
    }
  })
  await expect(getRun('p', id)).rejects.toThrow(/Invalid run/)
})
it('rejects duplicate accepted parts and units naming absent signals', async () => {
  const part = { entity_id: id, name: 'Servo', device_id: 'servo' }
  for (const bad of [
    { ...manifest, parts: [part, part] },
    { ...manifest, packets: [{ ...manifest.packets[0], units: { absent: 'rad' } }] }
  ]) {
    vi.mocked(api.request).mockResolvedValue({ summary, manifest: bad })
    await expect(getRun('p', id)).rejects.toThrow(/Invalid run/)
  }
})

it('accepts actual deterministic findings and comparison evidence shapes', async () => {
  const evidence = {
    stall_current_a: 1.5,
    measured_current_min_a: 1.6,
    commanded_min: 2,
    commanded_max: 2,
    configured_min: null,
    configured_max: 1,
    position_unit: 'rad',
    samples: 3,
    window_start: timestamp,
    window_end: timestamp
  }
  const findings = {
    findings: [
      {
        entity_id: id,
        headline: 'Possible stall',
        explanation: 'Evidence',
        detail: 'Cause unknown',
        code_site: null,
        cad_revision: null,
        evidence
      }
    ],
    insufficient: []
  }
  vi.mocked(api.request).mockResolvedValue(findings)
  expect(await runFindings('p', id)).toEqual(findings)
  vi.mocked(api.request).mockResolvedValue({
    findings: [{ ...findings.findings[0], evidence: { ...evidence, samples: {} } }],
    insufficient: []
  })
  await expect(runFindings('p', id)).rejects.toThrow(/Invalid run/)
  const comparison = {
    config_changes: [{ entity_id: id, field: 'position_max', before: 2, after: 1 }],
    source_snapshots_changed: false,
    divergences: [
      { device_id: 'servo', signal: 'position', aligned_samples: 3, max_difference: 1, unit: 'rad' }
    ],
    clamp_attributions: [
      { entity_id: id, explanation: 'Changed bound', before_limit: 2, after_limit: 1 }
    ],
    insufficient: []
  }
  vi.mocked(api.request).mockResolvedValue(comparison)
  expect(await compareRuns('p', id, id)).toEqual(comparison)
})

it('reads the findings a run recorded and the finding deltas compare reports', async () => {
  const other = '22222222-2222-4222-8222-222222222222'
  const recorded = {
    finding_id: id,
    rule_id: 'tracking_error_stall',
    subjects: [id, other],
    severity: 'critical',
    count: 2,
    first_seen: timestamp,
    last_seen: '2026-01-01T00:00:09.250000Z'
  }
  vi.mocked(api.request).mockResolvedValue({
    summary,
    manifest: { ...manifest, findings: [recorded] }
  })
  expect((await getRun('p', id)).manifest.findings).toEqual([recorded])
  for (const bad of [
    { ...recorded, severity: 'fatal' },
    { ...recorded, count: 0 },
    { ...recorded, subjects: ['not-an-id'] },
    { ...recorded, unexpected: 'not recorded' }
  ]) {
    vi.mocked(api.request).mockResolvedValue({
      summary,
      manifest: { ...manifest, findings: [bad] }
    })
    await expect(getRun('p', id)).rejects.toThrow(/Invalid run/)
  }
  const comparison = {
    config_changes: [],
    source_snapshots_changed: false,
    divergences: [],
    clamp_attributions: [],
    insufficient: [],
    finding_deltas: [
      {
        rule_id: 'rail_sag_correlated',
        subjects: [id],
        change: 'new',
        severity: 'warning',
        baseline: null,
        candidate: { finding_id: other, count: 1 }
      },
      {
        rule_id: 'tracking_error_stall',
        subjects: [id, other],
        change: 'persisting',
        severity: 'critical',
        baseline: { finding_id: id, count: 3 },
        candidate: { finding_id: other, count: 5 }
      }
    ],
    expected_source: 'baseline_run'
  }
  vi.mocked(api.request).mockResolvedValue(comparison)
  expect(await compareRuns('p', id, id)).toEqual(comparison)
  for (const bad of [
    { ...comparison, expected_source: 'guess' },
    { ...comparison, finding_deltas: [{ ...comparison.finding_deltas[0], change: 'moved' }] },
    { ...comparison, finding_deltas: [{ ...comparison.finding_deltas[0], candidate: {} }] }
  ]) {
    vi.mocked(api.request).mockResolvedValue(bad)
    await expect(compareRuns('p', id, id)).rejects.toThrow(/Invalid run/)
  }
})
it('reads the evidence compare adds against a routine twin, and a comparison without it', async () => {
  const other = '22222222-2222-4222-8222-222222222222'
  const plain = {
    config_changes: [],
    source_snapshots_changed: false,
    divergences: [],
    clamp_attributions: [],
    insufficient: [],
    finding_deltas: [],
    expected_source: 'sim'
  }
  const evidence = {
    sim_result_id: id,
    real_passed: false,
    sim_passed: true,
    task_passed: false,
    sim_control: 'electrical_or_mechanical',
    reason: null,
    simulation_gap: true,
    residuals: {
      [id]: {
        status: 'attributed',
        parameter: 'mass',
        explained: { mass: 0.93, limit: 0.1, sensor_offset: 0.2, contact: 0.05 },
        estimate: {
          mass: { tau_s: 0.1 },
          limit: { side: 'upper', at: 45 },
          sensor_offset: { offset: 1.5 },
          contact: { at_s: 2 }
        },
        residual_rms: 0.3,
        samples: 256
      },
      [other]: { status: 'consistent', parameter: null, residual_rms: 0, samples: 256 }
    }
  }
  const unsaid = {
    ...evidence,
    real_passed: null,
    sim_control: null,
    reason: 'the real run states nothing that says whether it passed',
    simulation_gap: false,
    residuals: { [id]: { status: 'insufficient', parameter: null, reason: 'the run needs 8' } }
  }
  for (const comparison of [plain, { ...plain, evidence }, { ...plain, evidence: unsaid }]) {
    vi.mocked(api.request).mockResolvedValue(comparison)
    expect(await compareRuns('p', id, id)).toEqual(comparison)
  }
  for (const bad of [
    { ...evidence, sim_control: 'hardware' },
    { ...evidence, real_passed: 'no' },
    { ...evidence, unexpected: true },
    { ...evidence, residuals: { [id]: { status: 'guessed', parameter: null } } },
    { ...evidence, residuals: { 'not-an-id': evidence.residuals[id] } },
    { ...evidence, residuals: { [id]: { ...evidence.residuals[id], parameter: 'friction' } } }
  ]) {
    vi.mocked(api.request).mockResolvedValue({ ...plain, evidence: bad })
    await expect(compareRuns('p', id, id)).rejects.toThrow(/Invalid run/)
  }
})

/** The server's wire fixtures (`T/test_bench_wire_fixtures.py` writes them; never edited here). */
const WIRE_FIXTURES = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '../../../../../../../../packages/api/tests/fixtures/bench_wire'
)
const wire = (name: string): Record<string, unknown> =>
  JSON.parse(readFileSync(path.join(WIRE_FIXTURES, `${name}.json`), 'utf8'))
const other = '22222222-2222-4222-8222-222222222222'
const robotSubject = { kind: 'robot', root_id: id, part_ids: [id], source: 'live' }
const sim = {
  provider: 'a simulator',
  family: 'rigid-body',
  version: '3.2.1',
  model_sha256: 'ab'.repeat(32),
  scene_ref: 'scenes/bench.xml',
  routine: { kind: 'sweep' }
}
const reject = (decoder: (value: unknown) => unknown, value: unknown): void => {
  expect(() => decoder(value)).toThrow(/Invalid run/)
}
it.each(['run_summary_robot', 'run_summary_part'])('decodes the server fixture %s', (name) => {
  const value = wire(name)
  expect(decodeRunSummary(value)).toEqual(value)
})
it('decodes the server run list fixture', () => {
  const value = wire('run_list')
  expect(decodeRunList(value)).toEqual(value)
})
it.each(['run_detail_part', 'run_detail_sim', 'run_detail_legacy'])(
  'decodes the server fixture %s',
  (name) => {
    const value = wire(name)
    expect(decodeRunDetail(value)).toEqual(value)
  }
)
it('decodes a pre-P1 response with no subject, no session_ids and no sim', () => {
  expect(decodeRunSummary(summary)).toEqual(summary)
  expect(decodeRunList({ runs: [summary], next_cursor: null }).runs).toEqual([summary])
  expect(decodeRunDetail({ summary, manifest })).toEqual({ summary, manifest })
})
it('decodes a stated subject, session ids, a sim of null and a sim with its fields', () => {
  const stated = { ...summary, subject: robotSubject, session_ids: [id, other], session_id: id }
  expect(decodeRunSummary(stated)).toEqual(stated)
  for (const value of [null, sim, { provider: 'a simulator' }]) {
    const detail = { summary, manifest: { ...manifest, subject: robotSubject, sim: value } }
    expect(decodeRunDetail(detail)).toEqual(detail)
  }
  expect(decodeRunSummary({ ...summary, subject: null })).toEqual({ ...summary, subject: null })
})
it('rejects a bad sim, a bad subject, too many sessions or parts and an unknown key', () => {
  const detail = (extra: Record<string, unknown>): unknown => ({
    summary,
    manifest: { ...manifest, ...extra }
  })
  for (const bad of [
    { ...sim, unexpected: true },
    { ...sim, model_sha256: 'AB'.repeat(32) },
    { ...sim, provider: '' },
    { ...sim, routine: Object.fromEntries(Array.from({ length: 65 }, (_, i) => [`k${i}`, i])) },
    { ...sim, routine: [] }
  ])
    reject(decodeRunDetail, detail({ sim: bad }))
  for (const bad of [
    { ...robotSubject, kind: 'fleet' },
    { ...robotSubject, source: 'dream' },
    { ...robotSubject, root_id: 'not-an-id' },
    { ...robotSubject, part_ids: Array(257).fill(id) },
    { ...robotSubject, unexpected: true }
  ]) {
    reject(decodeRunSummary, { ...summary, subject: bad })
    reject(decodeRunDetail, detail({ subject: bad }))
  }
  reject(decodeRunSummary, { ...summary, session_ids: Array(5).fill(id) })
  reject(decodeRunSummary, { ...summary, session_ids: ['not-an-id'] })
  reject(decodeRunSummary, { ...summary, unexpected: true })
  reject(decodeRunDetail, detail({ unexpected: true }))
  reject(decodeRunDetail, { summary, manifest, unexpected: true })
})
it('rejects a detail whose halves disagree on the robot and accepts both null', () => {
  reject(decodeRunDetail, { summary: { ...summary, robot_id: other }, manifest })
  reject(decodeRunDetail, { summary: { ...summary, robot_id: null }, manifest })
  const partSubject = { kind: 'part', root_id: id, part_ids: [id], source: 'live' }
  const rootless = {
    summary: { ...summary, robot_id: null, subject: partSubject },
    manifest: { ...manifest, robot_id: null, subject: partSubject }
  }
  expect(decodeRunDetail(rootless)).toEqual(rootless)
})

/** Version 2 (SOLUSDEV-330 P3): a run's clock table and the producer's own time on a packet. */
const clockRow = {
  source: 'serial:desk-adapter',
  device_id: 'usb:BOARD-0001',
  basis: 'since_boot',
  stamped_by: 'device',
  method: 'lower_envelope',
  offset_us: 1_767_225_600_000_000,
  jitter_us: 400,
  modulus_us: 2 ** 32,
  wraps: 1,
  resets: 1,
  segments: [
    { from_seq: null, offset_us: 1_767_225_600_000_000 },
    { from_seq: 0, offset_us: 1_767_225_660_000_000 }
  ]
}
const movedPacket = {
  ...manifest.packets[0],
  device_id: 'usb:BOARD-0001',
  timestamp: '2026-01-01T00:00:03.250000Z',
  producer_at: '1970-01-01T00:00:03.250000Z'
}
const versionTwo = (extra: Record<string, unknown> = {}): unknown => ({
  summary,
  manifest: { ...manifest, schema_version: 2, packets: [movedPacket], clocks: [clockRow], ...extra }
})
const withClock = (change: Record<string, unknown>): unknown =>
  versionTwo({ clocks: [{ ...clockRow, ...change }] })
const withPacket = (change: Record<string, unknown>): unknown =>
  versionTwo({ packets: [{ ...movedPacket, ...change }] })
it('decodes a version-2 detail with a clock table and packets with producer_at', () => {
  const value = versionTwo()
  expect(decodeRunDetail(value)).toEqual(value)
  const hostRow = { ...clockRow, basis: 'wall', stamped_by: 'host', modulus_us: null, segments: [] }
  const bare = { ...hostRow, method: null, offset_us: null, jitter_us: null }
  for (const clocks of [[], [hostRow], [bare, clockRow]]) {
    const detail = versionTwo({ clocks })
    expect(decodeRunDetail(detail)).toEqual(detail)
  }
  const nulled = versionTwo({ packets: [{ ...movedPacket, producer_at: null }] })
  expect(decodeRunDetail(nulled)).toEqual(nulled)
})
it('still decodes a version-1 detail with neither clocks nor producer_at', () => {
  expect(decodeRunDetail({ summary, manifest })).toEqual({ summary, manifest })
})
interface WireDetail {
  summary: unknown
  manifest: Record<string, unknown>
}
const omit = (record: Record<string, unknown>, key: string): Record<string, unknown> =>
  Object.fromEntries(Object.entries(record).filter(([name]) => name !== key))
/** A detail's manifest as version 1: `schema_version` 1, no `clocks`, no packet `producer_at`. */
const asVersionOne = (detail: WireDetail): WireDetail => ({
  ...detail,
  manifest: {
    ...omit(detail.manifest, 'clocks'),
    schema_version: 1,
    packets: (detail.manifest.packets as Record<string, unknown>[]).map((packet) =>
      omit(packet, 'producer_at')
    )
  }
})
/** A detail's manifest as version 2: `schema_version` 2 and its clock table (empty if none). */
const asVersionTwo = (detail: WireDetail): WireDetail => ({
  ...detail,
  manifest: { ...detail.manifest, schema_version: 2, clocks: detail.manifest.clocks ?? [] }
})
/** The fixture's JSON parsed afresh: an expected value shares no object with the decoder's input. */
const fixture = (name: string): WireDetail => wire(name) as unknown as WireDetail
/** Every manifest field but the three a version changes, as the fixture's JSON has them. */
const versionFree = (manifest: Record<string, unknown>): Record<string, unknown> =>
  omit(omit(omit(manifest, 'schema_version'), 'clocks'), 'packets')
const packetsOf = (detail: WireDetail): Record<string, unknown>[] =>
  detail.manifest.packets as Record<string, unknown>[]
// P3 review round 2 (entry 12, ruling D2.2): each decoded field against the fixture's JSON, so a
// decoder that drops or alters a field (or edits its input in place) fails here.
it.each(['run_detail_part', 'run_detail_sim', 'run_detail_legacy'])(
  'decodes the server fixture %s as written, as version 1 and as version 2, field by field',
  (name) => {
    const raw = fixture(name)
    const asWritten = decodeRunDetail(fixture(name)) as unknown as WireDetail
    const one = decodeRunDetail(asVersionOne(fixture(name))) as unknown as WireDetail
    const two = decodeRunDetail(asVersionTwo(fixture(name))) as unknown as WireDetail
    expect(asWritten).toEqual(raw)
    for (const decoded of [one, two]) {
      expect(decoded.summary).toEqual(raw.summary)
      expect(versionFree(decoded.manifest)).toEqual(versionFree(raw.manifest))
      expect(packetsOf(decoded)).toHaveLength(packetsOf(raw).length)
    }
    expect(one.manifest.schema_version).toBe(1)
    expect(one.manifest).not.toHaveProperty('clocks')
    expect(packetsOf(one)).toEqual(packetsOf(raw).map((packet) => omit(packet, 'producer_at')))
    expect(two.manifest.schema_version).toBe(2)
    expect(two.manifest.clocks).toEqual(raw.manifest.clocks ?? [])
    expect(packetsOf(two)).toEqual(packetsOf(raw))
  }
)
it.each([2 ** 20, 2 ** 30, 2 ** 32, 2 ** 40])('takes a modulus of %d microseconds', (modulus) => {
  const detail = withClock({ modulus_us: modulus })
  expect(decodeRunDetail(detail)).toEqual(detail)
})
it('refuses what a version-2 recording must not carry', () => {
  reject(decodeRunDetail, versionTwo({ schema_version: 4 }))
  reject(decodeRunDetail, { summary, manifest: { ...manifest, schema_version: 4 } })
  reject(decodeRunDetail, versionTwo({ clocks: Array(65).fill(clockRow) }))
  reject(decodeRunDetail, versionTwo({ clocks: {} }))
  reject(decodeRunDetail, withClock({ unexpected: true }))
  reject(decodeRunDetail, withClock({ segments: Array(9).fill(clockRow.segments[0]) }))
  reject(decodeRunDetail, withClock({ segments: [{ from_seq: 0 }] }))
  reject(decodeRunDetail, withClock({ segments: [{ ...clockRow.segments[0], extra: 1 }] }))
  reject(decodeRunDetail, withClock({ segments: [{ from_seq: -1, offset_us: 0 }] }))
  // P3 W1 review (entry 2, ruling D3.1): "exactly the keys" also means none missing.
  expect(Object.keys(clockRow)).toHaveLength(11)
  for (const key of Object.keys(clockRow))
    reject(decodeRunDetail, versionTwo({ clocks: [omit(clockRow, key)] }))
  const [segment] = clockRow.segments
  expect(Object.keys(segment)).toEqual(['from_seq', 'offset_us'])
  for (const key of Object.keys(segment))
    reject(decodeRunDetail, withClock({ segments: [omit(segment, key)] }))
  for (const modulus of [3_000_000, 2 ** 41, 2 ** 19, 0, -(2 ** 32), '4294967296'])
    reject(decodeRunDetail, withClock({ modulus_us: modulus }))
  for (const offset of [2 ** 53, -(2 ** 53), 1.5, '1', Infinity])
    reject(decodeRunDetail, withClock({ offset_us: offset }))
  reject(decodeRunDetail, withClock({ segments: [{ from_seq: 0, offset_us: 2 ** 53 }] }))
  reject(decodeRunDetail, withClock({ jitter_us: -1 }))
  reject(decodeRunDetail, withClock({ wraps: -1 }))
  reject(decodeRunDetail, withClock({ resets: 1.5 }))
  reject(decodeRunDetail, withClock({ basis: 'epoch' }))
  reject(decodeRunDetail, withClock({ stamped_by: 'brain' }))
  reject(decodeRunDetail, withClock({ source: 'x'.repeat(257) }))
  reject(decodeRunDetail, withClock({ source: '' }))
  reject(decodeRunDetail, withClock({ device_id: 'x'.repeat(513) }))
  reject(decodeRunDetail, withClock({ method: 'x'.repeat(33) }))
})
it('refuses a producer_at that is not an instant, and a packet with an unknown key', () => {
  for (const bad of ['yesterday', '2026-02-31T00:00:00Z', '1970-01-01T00:00:03', 5, {}])
    reject(decodeRunDetail, withPacket({ producer_at: bad }))
  reject(decodeRunDetail, withPacket({ unexpected: true }))
  reject(decodeRunDetail, withPacket({ arrival_at: '2026-01-01T00:00:03Z' }))
})
// SOLUSDEV-330 P7-19: the run detail's `model_calls` (a reader from whom nothing is withheld).
describe('the run detail model_calls', () => {
  const withCalls = (calls: unknown): unknown => ({ summary, manifest, model_calls: calls })
  it('decodes the counts of a detail that carries them', () => {
    const detail = decodeRunDetail(withCalls({ look: 3, watch: 6, narrator: 1 }))
    expect(detail.modelCalls).toEqual({ look: 3, watch: 6, narrator: 1 })
    expect(detail.summary).toEqual(summary)
    expect('model_calls' in detail).toBe(false)
  })
  it('reads null for a detail without the key, as an older server answered it', () => {
    const detail = decodeRunDetail({ summary, manifest })
    expect(detail).toEqual({ summary, manifest })
    expect(detail.modelCalls ?? null).toBeNull()
  })
  it('reads null for a null value and none for an empty one', () => {
    expect(decodeRunDetail(withCalls(null)).modelCalls).toBeNull()
    expect(decodeRunDetail(withCalls({})).modelCalls).toEqual({})
  })
  it('drops an unknown kind and keeps the known ones', () => {
    const detail = decodeRunDetail(withCalls({ look: 2, telepathy: 9 }))
    expect(detail.modelCalls).toEqual({ look: 2 })
  })
  it('refuses a negative, fractional or non-numeric count and a value that is no object', () => {
    for (const bad of [{ look: -1 }, { look: 1.5 }, { look: '2' }, { telepathy: -1 }, [], 4, 'x'])
      reject(decodeRunDetail, withCalls(bad))
  })
})
