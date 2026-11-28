// SOLUSDEV-330 (merge of SOLUSDEV-326 P8): a run's manifest may carry the hardware routine it was
// filed under (docs/api/bench-runs.md, "manifest.routine"). The server writes the key on every
// manifest, null for a run no routine filed, so the bench's strict decoder must know it: without
// it no run opens. Its shape is held as strictly as every other key; nothing of it is drawn yet.
import { readFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'
import { decodeRunDetail } from './runDecoders'

/** The server's wire fixtures (`T/test_bench_wire_fixtures.py` writes them; never edited here). */
const ROUTINE_WIRE_FIXTURES = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '../../../../../../../../packages/api/tests/fixtures/bench_wire'
)
interface WireRun {
  summary: Record<string, unknown>
  manifest: Record<string, unknown>
}
const wireRun = (name: string): WireRun =>
  JSON.parse(readFileSync(path.join(ROUTINE_WIRE_FIXTURES, `${name}.json`), 'utf8')) as WireRun

const PERSON = '11111111-1111-4111-8111-111111111111'
const SIM_RUN = '22222222-2222-4222-8222-222222222222'
/** A routine record as the server dumps it (every key present; the two optional ones null). */
const sweep = {
  kind: 'sweep',
  args: { routine: 'sweep', joint: PERSON, sweep: { lower: -10, upper: 10 }, speed: 20 },
  bounds: { duration_s: 4, joints: [{ part_id: PERSON, lower: -10, upper: 10, unit: 'deg' }] },
  torque_limit_fraction: 0.5,
  approver_id: PERSON,
  confirmation_id: 'c-1',
  from_sim_run: null,
  end_reason: null
}
const withRoutine = (routine: unknown): unknown => {
  const run = wireRun('run_detail_part')
  return { ...run, manifest: { ...run.manifest, routine } }
}
const refused = (value: unknown): void => {
  expect(() => decodeRunDetail(value)).toThrow(/Invalid run/)
}
const without = (record: Record<string, unknown>, key: string): Record<string, unknown> =>
  Object.fromEntries(Object.entries(record).filter(([name]) => name !== key))

describe('decodeRunDetail: manifest.routine', () => {
  it('opens every server fixture, each of which now writes `routine: null`', () => {
    for (const name of ['run_detail_part', 'run_detail_sim', 'run_detail_legacy']) {
      const run = wireRun(name)
      expect(run.manifest).toHaveProperty('routine', null)
      expect(() => decodeRunDetail(run)).not.toThrow()
    }
  })

  it('opens a manifest with no routine key at all (a run saved before the key existed)', () => {
    const run = wireRun('run_detail_part')
    const manifest = without(run.manifest, 'routine')
    expect(manifest).not.toHaveProperty('routine')
    expect(() => decodeRunDetail({ ...run, manifest })).not.toThrow()
  })

  it('opens a run a routine filed, and keeps the record as sent', () => {
    for (const routine of [
      sweep,
      { ...sweep, end_reason: 'completed' },
      { ...sweep, kind: 'jog', from_sim_run: SIM_RUN, end_reason: 'not_started' },
      { ...sweep, kind: 'joint_trajectory', torque_limit_fraction: 1 }
    ]) {
      const detail = decodeRunDetail(withRoutine(routine)) as unknown as WireRun
      expect(detail.manifest.routine).toEqual(routine)
    }
  })

  it('refuses a routine that is not the record the server writes', () => {
    for (const bad of [
      { ...sweep, unexpected: true },
      { ...sweep, kind: 'dance' },
      { ...sweep, torque_limit_fraction: 0 },
      { ...sweep, torque_limit_fraction: 1.5 },
      { ...sweep, torque_limit_fraction: Number.NaN },
      { ...sweep, torque_limit_fraction: '0.5' },
      { ...sweep, approver_id: 'not-an-id' },
      { ...sweep, confirmation_id: '' },
      { ...sweep, confirmation_id: 'c'.repeat(129) },
      { ...sweep, from_sim_run: 'not-an-id' },
      { ...sweep, end_reason: '' },
      { ...sweep, end_reason: 'r'.repeat(65) },
      { ...sweep, args: [] },
      { ...sweep, args: Object.fromEntries(Array.from({ length: 65 }, (_, i) => [`k${i}`, i])) },
      { ...sweep, bounds: null },
      { ...sweep, bounds: Object.fromEntries(Array.from({ length: 9 }, (_, i) => [`k${i}`, i])) },
      'sweep',
      []
    ])
      refused(withRoutine(bad))
  })

  it('refuses a record with a required key missing', () => {
    for (const key of [
      'kind',
      'args',
      'bounds',
      'torque_limit_fraction',
      'approver_id',
      'confirmation_id'
    ])
      refused(withRoutine(without(sweep, key)))
  })
})
