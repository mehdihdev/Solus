// SOLUSDEV-330 P10-25: the robot's recording line in the session view (spec 1.12, 1.13 R2 R3, 1.19;
// wireflow V17). It reads the run detail's `recording.robot` the view already reads (no poll of its
// own): the progress while the server pulls, Cancel (R3) once, each stopped reason's sentence, an
// interrupted pull offered again (R2, which resumes from the verified bytes), `Filled` only once the
// server said `done`, and the line beside the existing `Write it again` when the pull ended after
// the write-up. Nothing pulls, cancels or retries by itself.
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../../lib/api/envelope.types'
import { BENCH_COPY } from '../benchCopy.constants'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import {
  getRun,
  getRunWindow,
  type RunDetail,
  type RunRecordingState,
  type RunSummary,
  type RunWriteUp
} from '../runs/runsApi'
import { sessionLine } from '../sessions/recordedSessionModel'
import { RecordedSessionView } from '../sessions/RecordedSessionView'
import { cancelRobotPull, pullRobotRecording } from './robotLinkApi'
import { ROBOT_LINK_COPY } from './robotLinkCopy.constants'
import type { RobotPull, RobotPullStopReason } from './robotLinkWire'
import { RobotPullLine } from './RobotPullLine'

vi.mock('./robotLinkApi', () => ({
  cancelRobotPull: vi.fn(),
  pullRobotRecording: vi.fn(),
  listRobotRecordings: vi.fn(),
  deleteRobotRecording: vi.fn()
}))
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

const ORIN = '11111111-1111-4111-8111-111111111111'
const MIB = 1024 * 1024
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

const pullOf = (extra: Partial<RobotPull> = {}): RobotPull => ({
  brain_id: ORIN,
  state: 'pulling',
  bytes_done: 100 * MIB,
  bytes_total: 340 * MIB,
  segments_done: 3,
  segments_total: 12,
  stopped_reason: null,
  filled_ms: 0,
  filled_gaps: 0,
  updated_at: '2026-11-19T14:20:00Z',
  ...extra
})

const gap = { from_at: STARTED, to_at: ENDED, count: 4 }

function writeUpAt(generatedAt: string): RunWriteUp {
  return {
    version: 1,
    state: 'written',
    sol_mode: 'expert',
    generated_at: generatedAt,
    model_made: false,
    plan_digest: 'b'.repeat(64),
    compared_with: null,
    trimmed: false,
    blocks: {
      what_happened: [],
      findings: [],
      comparison: null,
      what_changed: null,
      try_next: null
    }
  }
}

/** A run detail whose recording carries `robot`, as the run decoder hands it over (P10-27). */
function detailOf(
  robot: RobotPull | null | undefined,
  extra: Partial<RunDetail> = {},
  gaps = [gap, gap, gap]
): RunDetail {
  const recording: RunRecordingState = {
    mode: 'full',
    segments: [],
    gaps,
    bytes: 0,
    written: 0,
    dropped: 0,
    stopped_at: null,
    stop_reason: null,
    overview_only_reason: null,
    robot
  }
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
    recording,
    write_up: null,
    ...extra
  }
}

const cancelMock = vi.mocked(cancelRobotPull)
const pullMock = vi.mocked(pullRobotRecording)

function drawLine(
  robot: RobotPull | null | undefined,
  extra: Partial<RunDetail> = {},
  gaps?: (typeof gap)[]
): ReturnType<typeof render> & { onChanged: ReturnType<typeof vi.fn> } {
  const onChanged = vi.fn()
  const view = render(
    <RobotPullLine projectId="p" detail={detailOf(robot, extra, gaps)} onChanged={onChanged} />
  )
  return { ...view, onChanged }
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
afterEach(cleanup)

describe('RobotPullLine: the progress', () => {
  it.each(['waiting', 'pulling', 'converting', 'filing'] as const)(
    'reads the progress from the server while %s, with Cancel',
    (state) => {
      drawLine(pullOf({ state }))
      expect(screen.getByText(ROBOT_LINK_COPY.pull.progress('100', '340'))).toBeInTheDocument()
      expect(screen.getByText("Pulling the robot's recording · 100 of 340 MB")).toBeInTheDocument()
      expect(screen.getByRole('button', { name: ROBOT_LINK_COPY.pull.cancel })).toBeEnabled()
    }
  )

  it('draws the same line when the computer is hidden from this reader, without its buttons', () => {
    drawLine(pullOf({ brain_id: null }))
    expect(screen.getByText(ROBOT_LINK_COPY.pull.progress('100', '340'))).toBeInTheDocument()
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('never says filled while the server is still filing, even with every byte held', () => {
    drawLine(pullOf({ state: 'filing', bytes_done: 340 * MIB, filled_ms: 9000, filled_gaps: 2 }))
    expect(screen.getByText(ROBOT_LINK_COPY.pull.progress('340', '340'))).toBeInTheDocument()
    expect(screen.queryByText(/^Filled/)).toBeNull()
  })

  it.each([ORIN, null])(
    'says once that a copy R4 deleted is gone, offering neither Pull nor Delete (brain %s)',
    (brain) => {
      const robot = pullOf({ state: 'deleted', brain_id: brain, stopped_reason: 'cancelled' })
      const { container } = drawLine(robot, { write_up: writeUpAt('2026-11-19T14:15:00Z') })
      expect(ROBOT_LINK_COPY.pull.deleted).toBe('Deleted from the robot computer.')
      const lines = [...container.querySelectorAll('p')].map((p) => p.textContent)
      expect(lines).toEqual([ROBOT_LINK_COPY.pull.deleted])
      expect(screen.queryByRole('button')).toBeNull()
    }
  )

  // A malformed pull never reaches the line: the run decoder refuses the whole run
  // (runs/runDecoders.robot.test.ts), so the line reads the typed field as handed over.
  it('draws nothing for a run with no robot copy', () => {
    for (const robot of [null, undefined]) {
      const { container, unmount } = drawLine(robot)
      expect(container).toBeEmptyDOMElement()
      unmount()
    }
  })
})

describe('RobotPullLine: Cancel and the pull again', () => {
  it('calls R3 once on Cancel, then reads the detail again', async () => {
    let answer: (state: 'cancelled') => void = () => undefined
    cancelMock.mockReturnValue(new Promise((resolve) => (answer = resolve)))
    const { onChanged } = drawLine(pullOf())
    const cancel = screen.getByRole('button', { name: ROBOT_LINK_COPY.pull.cancel })
    fireEvent.click(cancel)
    fireEvent.click(cancel)
    expect(cancelMock).toHaveBeenCalledTimes(1)
    expect(cancelMock).toHaveBeenCalledWith('p', 'run-1')
    expect(pullMock).not.toHaveBeenCalled()
    answer('cancelled')
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1))
  })

  it.each(['cancelled', 'failed', 'left'] as const)(
    'offers an interrupted (%s) pull again through R2, once, on the person act only',
    async (state) => {
      pullMock.mockResolvedValue('waiting')
      const { onChanged } = drawLine(pullOf({ state, stopped_reason: 'unreachable' }))
      expect(screen.getByText(ROBOT_LINK_COPY.pull.stopped.unreachable)).toBeInTheDocument()
      expect(pullMock).not.toHaveBeenCalled()
      fireEvent.click(screen.getByRole('button', { name: ROBOT_LINK_COPY.leftovers.pull }))
      await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1))
      expect(pullMock).toHaveBeenCalledTimes(1)
      expect(pullMock).toHaveBeenCalledWith('p', 'run-1')
      expect(screen.queryByRole('button', { name: ROBOT_LINK_COPY.pull.cancel })).toBeNull()
    }
  )

  it("shows the server's refusal of an action and reads nothing again", async () => {
    cancelMock.mockRejectedValue(new ApiError(409, 'not_pulling', 'The pull is not running.'))
    const { onChanged } = drawLine(pullOf())
    fireEvent.click(screen.getByRole('button', { name: ROBOT_LINK_COPY.pull.cancel }))
    expect(await screen.findByRole('alert')).toHaveTextContent('The pull is not running.')
    expect(onChanged).not.toHaveBeenCalled()
  })
})

const REASONS: readonly RobotPullStopReason[] = [
  'run_cap',
  'total_cap',
  'disk',
  'session_cap',
  'project_cap',
  'digest',
  'unreachable',
  'converter_failed',
  'cancelled'
]

describe('RobotPullLine: the stopped reasons', () => {
  it.each(REASONS)('says %s in its one sentence', (reason) => {
    drawLine(pullOf({ state: 'failed', stopped_reason: reason }))
    expect(screen.getByText(ROBOT_LINK_COPY.pull.stopped[reason])).toBeInTheDocument()
    expect(screen.queryByText(/^Pulling/)).toBeNull()
  })
})

describe('RobotPullLine: filled, and after the write-up', () => {
  it("says how many gaps the filed copy filled from the server's count, not the gaps list", () => {
    drawLine(pullOf({ state: 'done', bytes_done: 340 * MIB, filled_ms: 12_500, filled_gaps: 2 }))
    expect(screen.getByText(ROBOT_LINK_COPY.pull.filled(2, 12.5))).toBeInTheDocument()
    expect(screen.getByText('Filled 2 gaps (12.5 s)')).toBeInTheDocument()
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('says one gap in the singular', () => {
    drawLine(pullOf({ state: 'done', filled_ms: 400, filled_gaps: 1 }), {}, [])
    expect(screen.getByText('Filled 1 gap (0.4 s)')).toBeInTheDocument()
  })

  it('says nothing of gaps when the copy filled none, whatever the time', () => {
    for (const filled of [
      { filled_ms: 0, filled_gaps: 0 },
      { filled_ms: 9000, filled_gaps: 0 }
    ]) {
      const { container, unmount } = drawLine(pullOf({ state: 'done', ...filled }))
      expect(container).toBeEmptyDOMElement()
      unmount()
    }
  })

  it('says the pull came after the write-up only when it did', () => {
    const done = pullOf({
      state: 'done',
      filled_ms: 1000,
      filled_gaps: 3,
      updated_at: '2026-11-19T14:20:00Z'
    })
    const before = drawLine(done, { write_up: writeUpAt('2026-11-19T14:11:00Z') })
    expect(screen.getByText(ROBOT_LINK_COPY.pull.afterWriteUp)).toBeInTheDocument()
    before.unmount()
    drawLine(done, { write_up: writeUpAt('2026-11-19T14:30:00Z') })
    expect(screen.queryByText(ROBOT_LINK_COPY.pull.afterWriteUp)).toBeNull()
  })

  // P10 review round 2 (K34 c): any end state, as bench-runs.md says; a pull that filed segment 1
  // and then stopped has put robot data in the run the write-up lacks.
  it.each([
    ['cancelled', 'cancelled'],
    ['failed', 'digest'],
    ['left', 'unreachable'],
    ['done', null]
  ] as const)('says it after the write-up for a pull that ended %s', (state, reason) => {
    const ended = pullOf({ state, stopped_reason: reason, segments_done: 1 })
    drawLine(ended, { write_up: writeUpAt('2026-11-19T14:11:00Z') })
    expect(screen.getByText(ROBOT_LINK_COPY.pull.afterWriteUp)).toBeInTheDocument()
  })

  it.each(['waiting', 'pulling', 'converting', 'filing'] as const)(
    'never says it while the pull is %s',
    (state) => {
      drawLine(pullOf({ state }), { write_up: writeUpAt('2026-11-19T14:11:00Z') })
      expect(screen.queryByText(ROBOT_LINK_COPY.pull.afterWriteUp)).toBeNull()
    }
  )

  it('never says it for an ended pull without a written write-up, or one written after it', () => {
    const failed = pullOf({ state: 'failed', stopped_reason: 'digest' })
    const none = drawLine(failed)
    expect(screen.queryByText(ROBOT_LINK_COPY.pull.afterWriteUp)).toBeNull()
    none.unmount()
    drawLine(failed, { write_up: writeUpAt('2026-11-19T14:30:00Z') })
    expect(screen.queryByText(ROBOT_LINK_COPY.pull.afterWriteUp)).toBeNull()
  })
})

describe('RobotPullLine in the session view', () => {
  it('reads the detail the view already reads, under the session line, beside Write it again', async () => {
    const robot = pullOf({
      state: 'done',
      filled_ms: 2000,
      filled_gaps: 3,
      updated_at: '2026-11-19T14:20:00Z'
    })
    const detail = detailOf(robot, { write_up: writeUpAt('2026-11-19T14:11:00Z') })
    vi.mocked(getRun).mockResolvedValue(detail)
    const { container } = render(<RecordedSessionView projectId="p" run={RUN} />)
    await screen.findByText(sessionLine(detail, new Date()))
    const after = screen.getByText(ROBOT_LINK_COPY.pull.afterWriteUp)
    const sessionRow = container.querySelector('.recorded-session__line')
    expect(sessionRow?.compareDocumentPosition(after)).toBe(Node.DOCUMENT_POSITION_FOLLOWING)
    expect(screen.getByText(ROBOT_LINK_COPY.pull.filled(3, 2))).toBeInTheDocument()
    expect(screen.getByRole('button', { name: BENCH_COPY.session.writeAgain })).toBeEnabled()
    expect(vi.mocked(getRun)).toHaveBeenCalledTimes(1)
  })

  it('shows no robot line for a run with no robot copy', async () => {
    const detail = detailOf(null)
    vi.mocked(getRun).mockResolvedValue(detail)
    render(<RecordedSessionView projectId="p" run={RUN} />)
    await screen.findByText(sessionLine(detail, new Date()))
    expect(screen.queryByText(/robot's recording/)).toBeNull()
  })
})
