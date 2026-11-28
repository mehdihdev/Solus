// SOLUSDEV-330 P5-04: the video fields of a run (1.3): a sensor row's segment gains width, height
// and frame_count, and the recording state gains five `sensor_*` fields. All optional: a P4 run
// decodes unchanged.
import { readFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'
import { decodeRunDetail } from './runDecoders'

const id = '11111111-1111-4111-8111-111111111111'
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
const videoSegment = {
  from_at: at,
  to_at: later,
  codec: 'solus.h264-annexb',
  producer: 'this-computer',
  width: 640,
  height: 360,
  frame_count: 450
}
const cameraRow = {
  artifact_id: id,
  timestamp: at,
  kind: 'camera',
  device_id: 'bench_cam',
  segment: videoSegment
}
const manifest = (sensors: unknown[]): Record<string, unknown> => ({
  schema_version: 3,
  robot_id: id,
  started_at: at,
  packets: [],
  sensors,
  parts: [],
  snapshots: []
})
const p4Recording = {
  mode: 'full',
  segments: [],
  gaps: [],
  bytes: 0,
  written: 0,
  dropped: 0,
  stopped_at: null,
  stop_reason: null,
  overview_only_reason: null
}
const videoRecording = {
  ...p4Recording,
  sensor_bytes: 2_048_000,
  sensor_dropped: 3,
  sensor_gaps: [{ from_at: at, to_at: later, count: 3 }],
  sensor_stopped_at: later,
  sensor_stop_reason: 'interrupted'
}
const detail = (sensors: unknown[], recording: unknown): unknown => ({
  summary,
  manifest: manifest(sensors),
  recording
})

describe('a sensor row of a run', () => {
  it('decodes a segment with width, height and frame_count', () => {
    const value = detail([cameraRow], null)

    expect(decodeRunDetail(value)).toEqual(value)
  })

  it('still decodes a segment without them, and a row with no segment', () => {
    const { width, height, frame_count, ...p4Segment } = videoSegment
    void [width, height, frame_count]
    const value = detail(
      [
        { ...cameraRow, segment: p4Segment },
        { ...cameraRow, segment: null }
      ],
      null
    )

    expect(decodeRunDetail(value)).toEqual(value)
  })

  it('takes null for the three fields', () => {
    const value = detail(
      [
        { ...cameraRow, segment: { ...videoSegment, width: null, height: null, frame_count: null } }
      ],
      null
    )

    expect(() => decodeRunDetail(value)).not.toThrow()
  })

  it('refuses a segment with a key it does not know or a text width', () => {
    expect(() =>
      decodeRunDetail(detail([{ ...cameraRow, segment: { ...videoSegment, fps: 15 } }], null))
    ).toThrow(/Invalid run/)
    expect(() =>
      decodeRunDetail(detail([{ ...cameraRow, segment: { ...videoSegment, width: '640' } }], null))
    ).toThrow(/Invalid run/)
  })
})

describe('the recording state of a run', () => {
  it('decodes the five sensor_* fields, with the stop reason interrupted', () => {
    const value = detail([cameraRow], videoRecording)

    expect(decodeRunDetail(value)).toEqual(value)
  })

  it('decodes a P4 recording without them', () => {
    const value = detail([], p4Recording)

    expect(decodeRunDetail(value)).toEqual(value)
  })

  it('takes each of the four stop reasons and null', () => {
    for (const reason of ['session_cap', 'segment_limit', 'writer_failed', 'interrupted', null])
      expect(() =>
        decodeRunDetail(detail([], { ...videoRecording, sensor_stop_reason: reason }))
      ).not.toThrow()
  })

  it('refuses a stop reason outside the four', () => {
    expect(() =>
      decodeRunDetail(detail([], { ...videoRecording, sensor_stop_reason: 'unplugged' }))
    ).toThrow(/Invalid run/)
  })

  it('refuses a negative count, 65 gaps and a bad stop time', () => {
    const gap = { from_at: at, to_at: later, count: 1 }
    const bad: Record<string, unknown>[] = [
      { sensor_bytes: -1 },
      { sensor_dropped: 1.5 },
      { sensor_gaps: Array.from({ length: 65 }, () => gap) },
      { sensor_stopped_at: 'yesterday' }
    ]
    for (const change of bad)
      expect(() => decodeRunDetail(detail([], { ...videoRecording, ...change }))).toThrow(
        /Invalid run/
      )
  })

  it('takes 64 gaps', () => {
    const gap = { from_at: at, to_at: later, count: 1 }

    expect(() =>
      decodeRunDetail(
        detail([], { ...videoRecording, sensor_gaps: Array.from({ length: 64 }, () => gap) })
      )
    ).not.toThrow()
  })
})

describe("the server's run fixtures", () => {
  it('still decode', () => {
    for (const name of ['run_detail_legacy', 'run_detail_part', 'run_detail_sim'])
      expect(() => decodeRunDetail(wire(name))).not.toThrow()
  })
})
