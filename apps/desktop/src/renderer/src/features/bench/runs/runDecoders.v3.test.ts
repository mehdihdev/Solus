import { readFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { expect, it } from 'vitest'
import {
  decodeRunDetail,
  decodeRunList,
  decodeRunSummary,
  decodeRunWindow,
  decodeWriteUpResult
} from './runDecoders'

const id = '11111111-1111-4111-8111-111111111111'
const other = '22222222-2222-4222-8222-222222222222'
const at = '2026-01-01T00:00:00Z'
const later = '2026-01-01T00:00:30.500000Z'
const WIRE_FIXTURES = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '../../../../../../../../packages/api/tests/fixtures/bench_wire'
)
const wire = (name: string): unknown =>
  JSON.parse(readFileSync(path.join(WIRE_FIXTURES, `${name}.json`), 'utf8'))

const summary = {
  id,
  robot_id: id,
  session_id: null,
  name: 'Run',
  origin: 'live',
  status: 'completed',
  started_at: at,
  ended_at: later,
  packet_count: 1,
  drop_count: 0,
  artifact_id: id
}
const packet = {
  device_id: 'servo-a',
  timestamp: at,
  values: { position: 1 },
  units: { position: 'rad' },
  seq: 1,
  schema_version: 1
}
const overviewRow = {
  device_id: 'servo-a',
  signal: 'position',
  unit: 'rad',
  count: 840000,
  first_at: at,
  last_at: later,
  min: -1.5,
  max: 2.25,
  lo: [-1.5, null, 0.5],
  hi: [0.5, null, 2.25]
}
const segment = {
  artifact_id: id,
  index: 0,
  from_at: at,
  to_at: later,
  message_count: 1200,
  bytes: 4096
}
const gap = { from_at: at, to_at: later, count: 12 }
const revisions = [
  {
    what: 'firmware_build',
    subject_id: id,
    subject_name: 'brain A',
    state: 'recorded',
    value: 'ab12cd34',
    label: 'firmware build',
    producer: 'flash',
    as_of: at,
    reason: null
  },
  {
    what: 'code_commit',
    subject_id: null,
    subject_name: null,
    state: 'unknown',
    value: null,
    label: null,
    producer: null,
    as_of: null,
    reason: 'no producer states it'
  },
  {
    what: 'working_copy',
    subject_id: other,
    subject_name: 'code root',
    state: 'not_applicable',
    value: null,
    label: null,
    producer: null,
    as_of: null,
    reason: null
  }
]
const finding = {
  finding_id: id,
  rule_id: 'rate_drift',
  subjects: [other],
  severity: 'warning',
  count: 2,
  first_seen: at,
  last_seen: later,
  headline: 'servo A rate drifted',
  occurrences: [
    { from_at: at, to_at: later, derived: false },
    { from_at: later, to_at: later, derived: true }
  ],
  causes: [{ kind: 'loose_cable', evidence_for: ['current rose'], evidence_against: [] }]
}
const manifestV3 = {
  schema_version: 3,
  robot_id: id,
  started_at: at,
  packets: [packet],
  sensors: [],
  parts: [],
  snapshots: [],
  findings: [finding],
  clocks: [],
  devices: ['servo-a', 'usb:BOARD-0001'],
  overview_bucket_ms: 100,
  overview: [overviewRow, { ...overviewRow, signal: 'current', unit: null }],
  sample_cell_ms: 10,
  segments: [segment, { ...segment, index: 1 }],
  revisions
}
const recording = {
  mode: 'full',
  segments: [segment, { ...segment, index: 1 }],
  gaps: [gap],
  bytes: 8192,
  written: 2400,
  dropped: 12,
  stopped_at: later,
  stop_reason: 'session_cap',
  overview_only_reason: null
}
const line = {
  text: 'servo A stayed between 1 and 2 rad.',
  fact_ids: ['f1'],
  part_ids: [other],
  finding_id: null,
  from_ms: 0,
  to_ms: 30500
}
const writeUp = {
  version: 1,
  state: 'written',
  sol_mode: 'expert',
  generated_at: later,
  model_made: true,
  plan_digest: 'a'.repeat(64),
  compared_with: null,
  trimmed: false,
  blocks: {
    what_happened: [line],
    findings: [{ ...line, finding_id: id }],
    comparison: [line],
    what_changed: null,
    try_next: [line]
  }
}
const writingStamp = {
  ...writeUp,
  state: 'writing',
  model_made: false,
  plan_digest: '0'.repeat(64),
  blocks: { what_happened: [], findings: [], comparison: null, what_changed: null, try_next: null }
}
const detail = (extra: Record<string, unknown> = {}, manifestExtra = {}): unknown => ({
  summary,
  manifest: { ...manifestV3, ...manifestExtra },
  recording,
  write_up: writeUp,
  ...extra
})
const refused = (decoder: (value: unknown) => unknown, value: unknown): void => {
  expect(() => decoder(value)).toThrow(/Invalid run/)
}
const withManifest = (change: Record<string, unknown>): unknown => detail({}, change)

it('decodes a version-3 detail with devices, overview, segments, revisions, causes and a write-up', () => {
  const value = detail()
  expect(decodeRunDetail(value)).toEqual(detail())
})
it('decodes a writing write-up with empty blocks, and a detail with neither recording nor write-up', () => {
  const writing = detail({ write_up: writingStamp })
  expect(decodeRunDetail(writing)).toEqual(detail({ write_up: writingStamp }))
  const bare = { summary, manifest: manifestV3 }
  expect(() => decodeRunDetail(detail({ recording: null, write_up: null }))).not.toThrow()
  expect(decodeRunDetail(bare)).toEqual(bare)
})
it('decodes a recorded overview-only state and a sensor with a reserved segment', () => {
  const only = {
    ...recording,
    mode: 'overview_only',
    segments: [],
    stop_reason: null,
    overview_only_reason: 'project_cap'
  }
  expect(() => decodeRunDetail(detail({ recording: only }))).not.toThrow()
  // A refused spool's overview-only recording states its own reason (bench-runs.md).
  const spool = { ...only, overview_only_reason: 'spool_unavailable' }
  expect(() => decodeRunDetail(detail({ recording: spool }))).not.toThrow()
  const sensors = [
    {
      artifact_id: id,
      timestamp: at,
      kind: 'camera',
      device_id: 'cam',
      segment: { from_at: at, to_at: later, codec: 'h264', producer: 'camera A' }
    },
    { artifact_id: other, timestamp: at, kind: 'lidar', device_id: 'lidar', segment: null }
  ]
  expect(() => decodeRunDetail(withManifest({ sensors }))).not.toThrow()
  refused(decodeRunDetail, withManifest({ sensors: [{ ...sensors[0], segment: { from_at: at } }] }))
  refused(
    decodeRunDetail,
    withManifest({ sensors: [{ ...sensors[0], segment: { ...sensors[0].segment, extra: 1 } }] })
  )
})
it('still decodes versions 1 and 2', () => {
  const base = {
    schema_version: 1,
    robot_id: id,
    started_at: at,
    packets: [packet],
    sensors: [],
    parts: [],
    snapshots: []
  }
  expect(decodeRunDetail({ summary, manifest: base })).toEqual({ summary, manifest: base })
  const two = { ...base, schema_version: 2, clocks: [] }
  expect(decodeRunDetail({ summary, manifest: two })).toEqual({ summary, manifest: two })
})
const manifestSnapshot = {
  entity_id: id,
  kind: 'part',
  name: 'servo A',
  source_id: null,
  revision: 'r1',
  data: '{}'
}
it.each([
  ['a null digest', { ...manifestSnapshot, digest: null }],
  ['a 64-hex digest', { ...manifestSnapshot, digest: 'ab12'.repeat(16) }],
  ['no digest key', manifestSnapshot]
])('decodes a manifest snapshot with %s', (_name, snap) => {
  const value = withManifest({ snapshots: [snap] })
  expect(decodeRunDetail(value)).toEqual(value)
})
it.each([
  ['a non-hex digest', 'z'.repeat(64)],
  ['a short digest', 'ab12'],
  ['an upper-case digest', 'AB12'.repeat(16)],
  ['a numeric digest', 12]
])('refuses a manifest snapshot with %s', (_name, digest) => {
  refused(decodeRunDetail, withManifest({ snapshots: [{ ...manifestSnapshot, digest }] }))
})
it('refuses an unknown key on a manifest snapshot', () => {
  refused(decodeRunDetail, withManifest({ snapshots: [{ ...manifestSnapshot, extra: 1 }] }))
})
it('decodes recorded_count past the packet cap and keeps the packet_count cap', () => {
  const big = { ...summary, recorded_count: 840000 }
  expect(decodeRunSummary(big)).toEqual(big)
  expect(decodeRunList({ runs: [big], next_cursor: null }).runs).toEqual([big])
  refused(decodeRunSummary, { ...summary, packet_count: 10001 })
  refused(decodeRunSummary, { ...summary, recorded_count: -1 })
  refused(decodeRunSummary, { ...summary, recorded_count: 1.5 })
  refused(decodeRunSummary, { ...summary, recorded_count: Number.MAX_SAFE_INTEGER + 1 })
  expect(decodeRunSummary({ ...summary, recorded_count: null }).recorded_count).toBeNull()
})
it.each(['full', 'overview_only', null, undefined])('decodes recording_mode %s', (mode) => {
  const value = mode === undefined ? summary : { ...summary, recording_mode: mode }
  expect(decodeRunSummary(value)).toEqual(value)
})
it('refuses a recording_mode outside the two', () => {
  refused(decodeRunSummary, { ...summary, recording_mode: 'partial' })
})
it.each([
  ['an unknown version', withManifest({ schema_version: 4 })],
  ['an overview row key', withManifest({ overview: [{ ...overviewRow, extra: 1 }] })],
  ['a manifest segment key', withManifest({ segments: [{ ...segment, extra: 1 }] })],
  [
    'a recording segment key',
    detail({ recording: { ...recording, segments: [{ ...segment, extra: 1 }] } })
  ],
  ['a gap key', detail({ recording: { ...recording, gaps: [{ ...gap, extra: 1 }] } })],
  ['a revision key', withManifest({ revisions: [{ ...revisions[0], extra: 1 }] })],
  ['a recording key', detail({ recording: { ...recording, extra: 1 } })],
  [
    'a write-up line key',
    detail({
      write_up: {
        ...writeUp,
        blocks: { ...writeUp.blocks, what_happened: [{ ...line, extra: 1 }] }
      }
    })
  ],
  ['a write-up key', detail({ write_up: { ...writeUp, extra: 1 } })],
  [
    'a write-up block key',
    detail({ write_up: { ...writeUp, blocks: { ...writeUp.blocks, extra: [] } } })
  ],
  [
    'an occurrence key',
    withManifest({
      findings: [{ ...finding, occurrences: [{ ...finding.occurrences[0], extra: 1 }] }]
    })
  ],
  [
    'a cause key',
    withManifest({ findings: [{ ...finding, causes: [{ ...finding.causes[0], extra: 1 }] }] })
  ],
  [
    '4,097 overview rows',
    withManifest({ overview: Array(4097).fill({ ...overviewRow, lo: [], hi: [] }) })
  ],
  [
    '513 buckets',
    withManifest({ overview: [{ ...overviewRow, lo: Array(513).fill(1), hi: Array(513).fill(1) }] })
  ],
  ['lo and hi of different lengths', withManifest({ overview: [{ ...overviewRow, hi: [1] }] })],
  ['1,025 segments', withManifest({ segments: Array(1025).fill(segment) })],
  ['65 gaps', detail({ recording: { ...recording, gaps: Array(65).fill(gap) } })],
  ['513 revisions', withManifest({ revisions: Array(513).fill(revisions[0]) })],
  [
    '17 occurrences',
    withManifest({
      findings: [{ ...finding, occurrences: Array(17).fill(finding.occurrences[0]) }]
    })
  ],
  [
    '9 causes',
    withManifest({ findings: [{ ...finding, causes: Array(9).fill(finding.causes[0]) }] })
  ],
  [
    'a headline of 513 characters',
    withManifest({ findings: [{ ...finding, headline: 'x'.repeat(513) }] })
  ],
  [
    'a cause text of 241 characters',
    withManifest({
      findings: [
        { ...finding, causes: [{ ...finding.causes[0], evidence_for: ['x'.repeat(241)] }] }
      ]
    })
  ],
  ['4,097 devices', withManifest({ devices: Array.from({ length: 4097 }, (_, i) => `d${i}`) })],
  ['an empty device id', withManifest({ devices: [''] })],
  [
    'a recorded revision with no value',
    withManifest({ revisions: [{ ...revisions[0], value: null }] })
  ],
  [
    'an unknown revision with no reason',
    withManifest({ revisions: [{ ...revisions[1], reason: null }] })
  ],
  [
    'a revision kind outside the five',
    withManifest({ revisions: [{ ...revisions[0], what: 'unit_identity' }] })
  ],
  [
    'a stop_reason signal_limit',
    detail({ recording: { ...recording, stop_reason: 'signal_limit' } })
  ],
  ['a recording mode outside the two', detail({ recording: { ...recording, mode: 'partial' } })],
  [
    'an overview_only_reason outside project_cap and spool_unavailable',
    detail({ recording: { ...recording, overview_only_reason: 'disk' } })
  ],
  ['a negative drop count', detail({ recording: { ...recording, dropped: -1 } })],
  ['a segment index of 1,024', withManifest({ segments: [{ ...segment, index: 1024 }] })],
  ['a segment of zero messages', withManifest({ segments: [{ ...segment, message_count: 0 }] })]
])('refuses %s', (_name, value) => {
  refused(decodeRunDetail, value)
})
it.each([
  ['a line of 301 characters', { ...line, text: 'x'.repeat(301) }],
  ['an empty line', { ...line, text: '' }],
  ['a fact id g1', { ...line, fact_ids: ['g1'] }],
  ['9 fact ids', { ...line, fact_ids: Array(9).fill('f1') }],
  ['17 part ids', { ...line, part_ids: Array(17).fill(id) }],
  ['a part id that is not a uuid', { ...line, part_ids: ['servo A'] }],
  ['a time past the safe integer', { ...line, from_ms: 2 ** 53 }],
  ['a missing key', { text: 'x' }]
])('refuses a write-up line with %s', (_name, bad) => {
  const blocks = { ...writeUp.blocks, what_happened: [bad] }
  refused(decodeRunDetail, detail({ write_up: { ...writeUp, blocks } }))
})
it('refuses write-up blocks past their line bounds and a write-up of an unknown state', () => {
  const blocks = (change: Record<string, unknown>): unknown =>
    detail({ write_up: { ...writeUp, blocks: { ...writeUp.blocks, ...change } } })
  refused(decodeRunDetail, blocks({ what_happened: Array(9).fill(line) }))
  refused(decodeRunDetail, blocks({ findings: Array(17).fill(line) }))
  refused(decodeRunDetail, blocks({ comparison: Array(5).fill(line) }))
  refused(decodeRunDetail, blocks({ what_changed: Array(9).fill(line) }))
  refused(decodeRunDetail, blocks({ try_next: Array(7).fill(line) }))
  refused(decodeRunDetail, detail({ write_up: { ...writeUp, state: 'drafting' } }))
  refused(decodeRunDetail, detail({ write_up: { ...writeUp, sol_mode: 'novice' } }))
  refused(decodeRunDetail, detail({ write_up: { ...writeUp, plan_digest: 'xyz' } }))
  refused(decodeRunDetail, detail({ write_up: { ...writeUp, version: 2 } }))
})
it('accepts the largest write-up the server bounds allow', () => {
  const full = {
    ...line,
    text: 'x'.repeat(300),
    fact_ids: Array(8).fill('f123'),
    part_ids: Array(16).fill(id)
  }
  const blocks = {
    what_happened: Array(8).fill(full),
    findings: Array(16).fill(full),
    comparison: Array(4).fill(full),
    what_changed: Array(8).fill(full),
    try_next: Array(6).fill(full)
  }
  expect(() => decodeRunDetail(detail({ write_up: { ...writeUp, blocks } }))).not.toThrow()
})

const series = {
  part_id: id,
  device_id: 'servo-a',
  signal: 'position',
  unit: 'rad',
  t_ms: [0, 100, 200],
  lo: [0, 0.5, 1],
  hi: [0.5, 1, 1.5]
}
const windowOf = (extra: Record<string, unknown> = {}): Record<string, unknown> => ({
  from_ms: 0,
  to_ms: 30500,
  bucket_ms: 100,
  source: 'manifest',
  truncated: false,
  t0: null,
  series: [series],
  ...extra
})
it.each(['manifest', 'recording', 'overview'])('decodes a signal window from the %s', (source) => {
  const value = windowOf({ source })
  expect(decodeRunWindow(value)).toEqual(value)
})
it('decodes a window with a t0, an empty series list and a series with no part or unit', () => {
  const value = windowOf({ t0: at, series: [{ ...series, part_id: null, unit: null }] })
  expect(decodeRunWindow(value)).toEqual(value)
  expect(decodeRunWindow(windowOf({ series: [] }))).toEqual(windowOf({ series: [] }))
})
it.each([
  ['an unknown source', windowOf({ source: 'live' })],
  ['an unknown key', windowOf({ extra: 1 })],
  ['a negative start', windowOf({ from_ms: -1 })],
  ['a zero bucket', windowOf({ bucket_ms: 0 })],
  ['a series key', windowOf({ series: [{ ...series, extra: 1 }] })],
  ['65 series', windowOf({ series: Array(65).fill(series) })],
  [
    '2,001 points',
    windowOf({
      series: [
        { ...series, t_ms: Array(2001).fill(1), lo: Array(2001).fill(1), hi: Array(2001).fill(1) }
      ]
    })
  ],
  ['series lists of different lengths', windowOf({ series: [{ ...series, hi: [1] }] })],
  ['a non-finite value', windowOf({ series: [{ ...series, lo: [0, NaN, 1] }] })],
  ['a missing truncated flag', { ...windowOf(), truncated: undefined }]
])('refuses a signal window with %s', (_name, value) => {
  refused(decodeRunWindow, value)
})
it('decodes the regenerated write-up answer and refuses a malformed one', () => {
  const answer = { write_up: writeUp, stored: false }
  expect(decodeWriteUpResult(answer)).toEqual(answer)
  refused(decodeWriteUpResult, { write_up: writeUp })
  refused(decodeWriteUpResult, { write_up: writeUp, stored: 'yes' })
  refused(decodeWriteUpResult, { write_up: { ...writeUp, extra: 1 }, stored: true })
  refused(decodeWriteUpResult, { write_up: writeUp, stored: true, extra: 1 })
})
it.each(['run_detail_part', 'run_detail_sim', 'run_detail_legacy'])(
  'decodes the server fixture %s whatever version it carries',
  (name) => {
    expect(decodeRunDetail(wire(name))).toEqual(wire(name))
  }
)
it.each(['run_summary_robot', 'run_summary_part'])('decodes the server fixture %s', (name) => {
  expect(decodeRunSummary(wire(name))).toEqual(wire(name))
})
