// SOLUSDEV-330 P4-12: the run view (spec 1.15 "Mount"; live-bench.md §11a, §12 states 7 and 8).
// A recorded session opens the session view in the grid's place; `key={run.id}` gives each run a
// fresh one. It takes no list of runs (P4-19: the server picks the comparison) and, without
// `groupOf`, draws the timeline as one group.
import { render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { BENCH_COPY } from '../benchCopy.constants'
import { getRun, type RunDetail, type RunOverviewRow, type RunSummary } from '../runs/runsApi'
import { sessionLine } from '../sessions/recordedSessionModel'
import { BenchRunView } from './BenchRunView'

vi.mock('../runs/runsApi', () => ({
  getRun: vi.fn(),
  getRunWindow: vi.fn(),
  regenerateWriteUp: vi.fn()
}))

const run: RunSummary = {
  id: 'candidate',
  robot_id: 'r',
  session_id: null,
  name: 'pick and place',
  origin: 'live',
  status: 'completed',
  started_at: '2026-11-18T10:00:00Z',
  ended_at: '2026-11-18T10:03:00Z',
  packet_count: 2,
  drop_count: 0,
  artifact_id: null
}
const other: RunSummary = { ...run, id: 'other', name: 'Baseline' }

const overview = (deviceId: string): RunOverviewRow => ({
  device_id: deviceId,
  signal: 'position',
  unit: 'deg',
  count: 2,
  first_at: run.started_at,
  last_at: run.ended_at as string,
  min: 80,
  max: 90,
  lo: [80],
  hi: [90]
})

function detailOf(summary: RunSummary): RunDetail {
  return {
    summary,
    manifest: {
      schema_version: 3,
      robot_id: 'r',
      started_at: summary.started_at,
      packets: [],
      parts: [
        { entity_id: 'part', name: 'servo A', device_id: 'servo' },
        { entity_id: 'part-b', name: 'servo B', device_id: 'servo-b' }
      ],
      sensors: [],
      snapshots: [],
      overview_bucket_ms: 180_000,
      overview: [overview('servo'), overview('servo-b')]
    }
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(getRun).mockImplementation(async (_project, id) =>
    detailOf(id === other.id ? other : run)
  )
})

describe('BenchRunView', () => {
  it('renders the session view for the run', async () => {
    render(<BenchRunView projectId="p" run={run} />)

    const view = await screen.findByRole('region', { name: 'pick and place' })
    expect(view).toHaveClass('recorded-session')
    expect(await screen.findByText(sessionLine(detailOf(run), new Date()))).toBeInTheDocument()
    expect(screen.getByRole('region', { name: BENCH_COPY.session.whatHappened })).toBeVisible()
    expect(screen.getByRole('region', { name: BENCH_COPY.session.timeline })).toBeVisible()
    expect(vi.mocked(getRun).mock.calls[0].slice(0, 2)).toEqual(['p', 'candidate'])
  })

  it('starts a fresh session view for each run its key names', async () => {
    const { rerender } = render(<BenchRunView key={run.id} projectId="p" run={run} />)
    await screen.findByRole('region', { name: 'pick and place' })

    rerender(<BenchRunView key={other.id} projectId="p" run={other} />)
    expect(await screen.findByRole('region', { name: 'Baseline' })).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'pick and place' })).toBeNull()
    expect(vi.mocked(getRun).mock.calls.map((call) => call[1])).toEqual(['candidate', 'other'])
  })

  it('takes no list of runs, reads only its own, and draws one group without groupOf', async () => {
    const { container } = render(<BenchRunView projectId="p" run={run} />)
    await screen.findByRole('region', { name: BENCH_COPY.session.timeline })

    expect(container.querySelectorAll('[data-group]')).toHaveLength(1)
    expect(screen.queryByLabelText('Baseline run')).toBeNull()
    expect(vi.mocked(getRun)).toHaveBeenCalledTimes(1)
  })

  it('groups the timeline by groupOf when it is given', async () => {
    const groupOf = (id: string): string => (id === 'part' ? 'Arm' : 'Base')
    const { container } = render(<BenchRunView projectId="p" run={run} groupOf={groupOf} />)
    await screen.findByRole('region', { name: BENCH_COPY.session.timeline })

    expect(container.querySelectorAll('[data-group]')).toHaveLength(2)
  })

  it('renders a run name as text', async () => {
    const named = { ...run, name: '<b>bold</b>' }
    vi.mocked(getRun).mockResolvedValue(detailOf(named))
    const { container } = render(<BenchRunView projectId="p" run={named} />)

    expect(await screen.findByRole('region', { name: '<b>bold</b>' })).toBeInTheDocument()
    expect(container.querySelector('b')).toBeNull()
  })
})
