import { beforeEach, expect, it, vi } from 'vitest'
import { api } from '../../../lib/api/client'
import {
  comparableRuns,
  compareRuns,
  getRun,
  getRunWindow,
  importRun,
  listRuns,
  regenerateWriteUp,
  runFindings,
  runSubjectRoot,
  startRun,
  stopRun,
  type RunSubject,
  type RunSummary
} from './runsApi'
vi.mock('../../../lib/api/client', () => ({ api: { request: vi.fn().mockResolvedValue({}) } }))
beforeEach(() => vi.clearAllMocks())
const summary = {
  id: '11111111-1111-4111-8111-111111111111',
  robot_id: '11111111-1111-4111-8111-111111111111',
  session_id: null,
  artifact_id: null,
  name: 'Run',
  origin: 'synthetic',
  status: 'completed',
  started_at: '2026-01-01T00:00:00Z',
  ended_at: null,
  packet_count: 0,
  drop_count: 0
}
it('uses only project-scoped recording/read routes with explicit identifiers', async () => {
  vi.mocked(api.request).mockResolvedValue({ runs: [], next_cursor: null })
  await listRuns('p', 'next cursor')
  expect(api.request).toHaveBeenLastCalledWith(
    '/projects/p/bench/runs?limit=50&cursor=next+cursor',
    { signal: undefined }
  )
  vi.mocked(api.request).mockResolvedValue(summary)
  await startRun('p', { robot_id: 'r', session_id: 's', name: 'Capture' })
  expect(api.request).toHaveBeenLastCalledWith('/projects/p/bench/runs', {
    method: 'POST',
    body: { robot_id: 'r', session_id: 's', name: 'Capture' }
  })
  await stopRun('p', 'run')
  expect(api.request).toHaveBeenLastCalledWith('/projects/p/bench/runs/run/stop', {
    method: 'POST'
  })
  await importRun('p', { robot_id: 'r', artifact_id: 'a', name: 'Fixture', origin: 'synthetic' })
  expect(api.request).toHaveBeenLastCalledWith('/projects/p/bench/runs/import', {
    method: 'POST',
    body: { robot_id: 'r', artifact_id: 'a', name: 'Fixture', origin: 'synthetic' }
  })
  vi.mocked(api.request).mockResolvedValue({
    config_changes: [],
    source_snapshots_changed: false,
    divergences: [],
    clamp_attributions: [],
    insufficient: []
  })
  await compareRuns('p', 'before', 'after')
  expect(api.request).toHaveBeenLastCalledWith('/projects/p/bench/runs/compare', {
    method: 'POST',
    body: { baseline_id: 'before', candidate_id: 'after' }
  })
  // against the routine's twin: the simulation's result stands in for the baseline (R117)
  await compareRuns('p', 'before', 'after', 'twin')
  expect(api.request).toHaveBeenLastCalledWith('/projects/p/bench/runs/compare', {
    method: 'POST',
    body: { baseline_id: 'before', candidate_id: 'after', sim_result_id: 'twin' }
  })
  const signal = new AbortController().signal
  vi.mocked(api.request).mockResolvedValue({
    summary,
    manifest: {
      schema_version: 1,
      robot_id: summary.robot_id,
      started_at: summary.started_at,
      packets: [],
      sensors: [],
      parts: [],
      snapshots: []
    }
  })
  await getRun('p', 'a/b', signal)
  expect(api.request).toHaveBeenLastCalledWith('/projects/p/bench/runs/a%2Fb', { signal })
  vi.mocked(api.request).mockResolvedValue({ findings: [], insufficient: [] })
  await runFindings('p', 'a/b', signal)
  expect(api.request).toHaveBeenLastCalledWith('/projects/p/bench/runs/a%2Fb/findings', { signal })
})
it('filters the run list by subject and starts a run of several sessions', async () => {
  vi.mocked(api.request).mockResolvedValue({ runs: [], next_cursor: null })
  await listRuns('p', undefined, undefined, 'part one')
  expect(api.request).toHaveBeenLastCalledWith('/projects/p/bench/runs?limit=50&subject=part+one', {
    signal: undefined
  })
  await listRuns('p', 'c', undefined, 'x')
  expect(api.request).toHaveBeenLastCalledWith(
    '/projects/p/bench/runs?limit=50&cursor=c&subject=x',
    {
      signal: undefined
    }
  )
  vi.mocked(api.request).mockResolvedValue(summary)
  await startRun('p', { session_ids: ['a', 'b'], name: 'Capture' })
  expect(api.request).toHaveBeenLastCalledWith('/projects/p/bench/runs', {
    method: 'POST',
    body: { session_ids: ['a', 'b'], name: 'Capture' }
  })
})
const emptyWindow = {
  from_ms: 0,
  to_ms: 1000,
  bucket_ms: 2,
  source: 'overview',
  truncated: false,
  t0: null,
  series: []
}
it('reads a window of a run with repeated part and signal parameters', async () => {
  vi.mocked(api.request).mockResolvedValue(emptyWindow)
  const signal = new AbortController().signal
  const read = await getRunWindow(
    'p',
    'a/b',
    { partIds: ['a', 'b'], signals: ['x'], fromMs: 0, toMs: 1000, points: 600 },
    signal
  )
  expect(api.request).toHaveBeenLastCalledWith(
    '/projects/p/bench/runs/a%2Fb/window?part_ids=a&part_ids=b&signals=x&from_ms=0&to_ms=1000&points=600',
    { signal }
  )
  expect(read.source).toBe('overview')
  await getRunWindow('p', 'run', { partIds: ['a'] })
  expect(api.request).toHaveBeenLastCalledWith('/projects/p/bench/runs/run/window?part_ids=a', {
    signal: undefined
  })
})
it('refuses a window answer it cannot read', async () => {
  vi.mocked(api.request).mockResolvedValue({ ...emptyWindow, source: 'live' })
  await expect(getRunWindow('p', 'run', { partIds: ['a'] })).rejects.toThrow(/Invalid run/)
})
it('asks for the write-up again with a post to /narrate and decodes the answer', async () => {
  const writeUp = {
    version: 1,
    state: 'written',
    sol_mode: 'guide',
    generated_at: '2026-01-01T00:00:00Z',
    model_made: false,
    plan_digest: 'b'.repeat(64),
    compared_with: null,
    trimmed: true,
    blocks: {
      what_happened: [],
      findings: [],
      comparison: null,
      what_changed: null,
      try_next: null
    }
  }
  vi.mocked(api.request).mockResolvedValue({ write_up: writeUp, stored: false })
  const signal = new AbortController().signal
  const answer = await regenerateWriteUp('p', 'a/b', signal)
  expect(api.request).toHaveBeenLastCalledWith('/projects/p/bench/runs/a%2Fb/narrate', {
    method: 'POST',
    signal
  })
  expect(answer).toEqual({ write_up: writeUp, stored: false })
  vi.mocked(api.request).mockResolvedValue({ write_up: writeUp })
  await expect(regenerateWriteUp('p', 'run')).rejects.toThrow(/Invalid run/)
})
it('reads a run root from its subject, else its robot', () => {
  const run = summary as RunSummary
  const part = '22222222-2222-4222-8222-222222222222'
  expect(runSubjectRoot(run)).toBe(summary.robot_id)
  expect(runSubjectRoot({ ...run, subject: null })).toBe(summary.robot_id)
  const subject: RunSubject = { kind: 'part', root_id: part, part_ids: [part], source: 'live' }
  expect(runSubjectRoot({ ...run, robot_id: null, subject })).toBe(part)
  const rootless: RunSubject = { kind: 'parts', root_id: null, part_ids: [part], source: 'live' }
  expect(runSubjectRoot({ ...run, robot_id: null, subject: rootless })).toBeNull()
})
it('compares runs the way the server does: one non-null root, or a shared part', () => {
  const run = summary as RunSummary
  const [x, y, z] = ['part-x', 'part-y', 'part-z']
  const of = (root_id: string | null, part_ids: string[]): RunSummary => ({
    ...run,
    robot_id: null,
    subject: { kind: root_id ? 'robot' : 'parts', root_id, part_ids, source: 'live' }
  })
  expect(comparableRuns(of('r1', []), of('r1', []))).toBe(true)
  expect(comparableRuns(of(null, [x, y]), of(null, [z]))).toBe(false)
  expect(comparableRuns(of(null, [x, y]), of(null, [y, z]))).toBe(true)
  expect(comparableRuns(of(null, [x]), of('r1', [z, x]))).toBe(true)
  expect(comparableRuns(of(x, [x]), of('r1', [x]))).toBe(true)
  expect(comparableRuns(of(null, []), of(null, []))).toBe(false)
  expect(comparableRuns(run, { ...run, id: 'other' })).toBe(true)
  expect(comparableRuns(run, { ...run, robot_id: x })).toBe(false)
})
