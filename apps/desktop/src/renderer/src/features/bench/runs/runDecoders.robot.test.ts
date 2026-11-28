// SOLUSDEV-330 P10-27 (spec K14, K15; 1.12): a run's recording may carry the pull of its robot copy
// (`recording.robot`, the server's `RobotPullOut`). The bench's run decoder is strict, so it must
// know the key: without it no run with a robot copy opens. The pull is held as strictly as every
// other key: a malformed one refuses the whole run.
import { readFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'
import { decodeRunDetail } from './runDecoders'

/** The server's wire fixtures (`T/test_bench_wire_fixtures.py` writes them; never edited here). */
const WIRE_FIXTURES = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '../../../../../../../../packages/api/tests/fixtures/bench_wire'
)
type Wire = Record<string, unknown>
const wireRun = (name: string): Wire =>
  JSON.parse(readFileSync(path.join(WIRE_FIXTURES, `${name}.json`), 'utf8')) as Wire

const ORIN = '11111111-1111-4111-8111-111111111111'
const PULL = {
  brain_id: ORIN,
  state: 'pulling',
  bytes_done: 1_000_000,
  bytes_total: 340_000_000,
  segments_done: 1,
  segments_total: 12,
  stopped_reason: null,
  filled_ms: 0,
  filled_gaps: 0,
  updated_at: '2026-11-23T10:00:00Z'
}
const RECORDING: Wire = {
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
const withRecording = (recording: Wire): Wire => ({ ...wireRun('run_detail_part'), recording })
const withRobot = (robot: unknown): Wire => withRecording({ ...RECORDING, robot })
const robotOf = (value: unknown): unknown =>
  (decodeRunDetail(value).recording as unknown as Wire).robot
const without = (record: Wire, key: string): Wire =>
  Object.fromEntries(Object.entries(record).filter(([name]) => name !== key))

describe('decodeRunDetail: recording.robot', () => {
  it('opens a recording with no robot key (a run with no robot copy, or saved before it)', () => {
    expect(() => decodeRunDetail(withRecording(RECORDING))).not.toThrow()
  })

  it('opens a run whose robot copy is null', () => {
    expect(robotOf(withRobot(null))).toBeNull()
  })

  it.each(['waiting', 'pulling', 'converting', 'filing', 'done', 'cancelled', 'failed', 'left'])(
    'opens a pull in the state %s and keeps it as sent',
    (state) => {
      const pull = { ...PULL, state }
      expect(robotOf(withRobot(pull))).toEqual(pull)
    }
  )

  it('opens a stopped pull, a hidden computer and the bounds themselves', () => {
    for (const pull of [
      { ...PULL, state: 'failed', stopped_reason: 'unreachable' },
      { ...PULL, brain_id: null },
      { ...PULL, segments_done: 1024, segments_total: 1024 },
      { ...PULL, state: 'done', filled_ms: 1000, filled_gaps: 10_000 }
    ])
      expect(robotOf(withRobot(pull))).toEqual(pull)
  })

  it.each([
    ['an unknown state', { state: 'paused' }],
    ['an unknown stopped reason', { stopped_reason: 'tired' }],
    ['a negative count', { bytes_done: -1 }],
    ['segments past the bound', { segments_total: 1025 }],
    ['an unknown key', { host: 'pi-4' }],
    ['a brain_id that is not a UUID', { brain_id: 'orin' }],
    ['filled_gaps past its bound', { filled_gaps: 10_001 }],
    ['filled_gaps that is not a whole count', { filled_gaps: 1.5 }],
    ['a time with no zone', { updated_at: '2026-11-23T10:00:00' }]
  ])('refuses the whole run for a pull with %s', (_name, bad) => {
    expect(() => decodeRunDetail(withRobot({ ...PULL, ...bad }))).toThrow(/Invalid run/)
  })

  it('refuses a pull with a required key missing, filled_gaps included', () => {
    for (const key of Object.keys(PULL))
      expect(() => decodeRunDetail(withRobot(without(PULL, key)))).toThrow(/Invalid run/)
  })

  it('refuses a robot copy that is not an object', () => {
    for (const bad of ['done', [], 0])
      expect(() => decodeRunDetail(withRobot(bad))).toThrow(/Invalid run/)
  })

  it('still refuses an unknown key of the recording itself', () => {
    expect(() => decodeRunDetail(withRecording({ ...RECORDING, robots: null }))).toThrow(
      /Invalid run/
    )
  })
})
