// SOLUSDEV-330 P7-19: the stopped line sits under the session line of the session view, from the
// run detail's `modelCalls`; a run with no counts shows none. (A file of its own: the session view's
// main test file is at the project's line cap.)
import { render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { BENCH_COPY } from '../benchCopy.constants'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import { getRun, getRunWindow, type RunDetail, type RunSummary } from '../runs/runsApi'
import { sessionLine } from './recordedSessionModel'
import { RecordedSessionView } from './RecordedSessionView'

vi.mock('../runs/runsApi', () => ({
  getRun: vi.fn(),
  getRunWindow: vi.fn(),
  regenerateWriteUp: vi.fn()
}))
vi.mock('../media/recordedFrames', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../media/recordedFrames')>()),
  fetchRecordedFrames: vi.fn(() => Promise.reject(new Error('no route in tests')))
}))
vi.mock('../recordings/recordingApi', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../recordings/recordingApi')>()),
  getRecordingTopics: vi.fn()
}))

const STARTED = '2026-11-19T14:05:00.000Z'
const ENDED = '2026-11-19T14:10:00.000Z'
const RUN: RunSummary = {
  id: 'run-1',
  robot_id: null,
  session_id: null,
  name: 'pick and place',
  origin: 'live',
  status: 'completed',
  started_at: STARTED,
  ended_at: ENDED,
  packet_count: 4,
  drop_count: 0,
  artifact_id: null
}

function detailOf(modelCalls?: Record<string, number> | null): RunDetail {
  return {
    summary: RUN,
    manifest: {
      schema_version: 3,
      robot_id: null,
      started_at: STARTED,
      packets: [],
      sensors: [],
      parts: [],
      snapshots: [],
      findings: [],
      overview_bucket_ms: 150_000,
      overview: [],
      segments: []
    },
    recording: null,
    write_up: null,
    ...(modelCalls === undefined ? {} : { modelCalls })
  }
}

async function openView(detail: RunDetail): Promise<HTMLElement> {
  vi.mocked(getRun).mockResolvedValue(detail)
  const { container } = render(<RecordedSessionView projectId="p" run={RUN} />)
  await screen.findByText(sessionLine(detail, new Date()))
  return container
}

beforeEach(() => {
  vi.clearAllMocks()
  useBenchFindingFocusStore.getState().resetScope()
  vi.mocked(getRunWindow).mockResolvedValue({
    from_ms: 0,
    to_ms: 300_000,
    bucket_ms: 500,
    source: 'recording',
    truncated: false,
    t0: null,
    series: []
  })
})

describe('RecordedSessionView: the stopped line', () => {
  it('shows the stopped line under the session line', async () => {
    const container = await openView(detailOf({ look: 3, watch: 6, narrator: 1 }))
    const words = BENCH_COPY.look.stopped(9, 10)
    const sessionRow = container.querySelector('.recorded-session__line')
    const stopped = screen.getByText(words)

    expect(words).toBe('SOL looked 9 times · 10 model calls')
    expect(sessionRow).not.toBeNull()
    expect(sessionRow?.compareDocumentPosition(stopped)).toBe(Node.DOCUMENT_POSITION_FOLLOWING)
  })

  it('shows no stopped line for a run with no counts, a null or an older answer', async () => {
    for (const calls of [{}, null, undefined]) {
      const container = await openView(detailOf(calls))
      expect(container.querySelector('.bench-look-count')).toBeNull()
      expect(screen.queryByText(/model call/)).toBeNull()
      container.remove()
    }
  })
})
