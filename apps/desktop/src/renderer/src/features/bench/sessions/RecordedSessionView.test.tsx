// SOLUSDEV-330 P4-12: the session view (spec 1.15 except V7 and V9; live-bench.md §11a). The
// session line and its recording lines, What happened, Findings with the view's own tags, the
// write-up's further blocks, the downloads and the timeline; a finding click moves the playhead to
// its first occurrence and opens its first subject's row.
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
  type RenderResult
} from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../../lib/api/envelope.types'
import { BENCH_COPY } from '../benchCopy.constants'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import {
  getRun,
  getRunWindow,
  regenerateWriteUp,
  type RunDetail,
  type RunFindingRecord,
  type RunOverviewRow,
  type RunRecordingState,
  type RunSummary,
  type SensorReference,
  type RunWriteUp,
  type WriteUpLine
} from '../runs/runsApi'
import { getRecordingTopics, type RecordingTopics } from '../recordings/recordingApi'
import { sessionLine } from './recordedSessionModel'
import { RecordedSessionView } from './RecordedSessionView'
import { fetchRunFile, saveRunFile } from './runFiles'

vi.mock('../runs/runsApi', () => ({
  getRun: vi.fn(),
  getRunWindow: vi.fn(),
  regenerateWriteUp: vi.fn()
}))
vi.mock('../media/recordedFrames', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../media/recordedFrames')>()),
  fetchRecordedFrames: vi.fn(() => Promise.reject(new Error('no route in tests')))
}))
vi.mock('./runFiles', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./runFiles')>()),
  fetchRunFile: vi.fn(),
  saveRunFile: vi.fn()
}))
vi.mock('../recordings/recordingApi', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../recordings/recordingApi')>()),
  getRecordingTopics: vi.fn()
}))

const STARTED = '2026-11-19T14:05:00.000Z'
const ENDED = '2026-11-19T14:10:00.000Z'
const at = (ms: number): string => new Date(Date.parse(STARTED) + ms).toISOString()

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

function line(text: string, extra: Partial<WriteUpLine> = {}): WriteUpLine {
  return {
    text,
    fact_ids: ['f1'],
    part_ids: [],
    finding_id: null,
    from_ms: null,
    to_ms: null,
    ...extra
  }
}

function writeUp(
  extra: Partial<RunWriteUp> = {},
  blocks: Partial<RunWriteUp['blocks']> = {}
): RunWriteUp {
  const base: RunWriteUp = {
    version: 1,
    state: 'written',
    sol_mode: 'expert',
    generated_at: ENDED,
    model_made: false,
    plan_digest: 'b'.repeat(64),
    compared_with: null,
    trimmed: false,
    blocks: {
      what_happened: [line('servo A: 2 signals recorded.')],
      findings: [],
      comparison: null,
      what_changed: null,
      try_next: null
    }
  }
  return { ...base, ...extra, blocks: { ...base.blocks, ...blocks } }
}

function finding(id: string, subject: string, from: number, to: number): RunFindingRecord {
  return {
    finding_id: id,
    rule_id: 'over_current',
    subjects: [subject],
    severity: 'warning',
    count: 1,
    first_seen: at(from),
    last_seen: at(to),
    headline: `${id} headline`,
    occurrences: [{ from_at: at(from), to_at: at(to), derived: false }]
  }
}

const overview = (deviceId: string, signal: string): RunOverviewRow => ({
  device_id: deviceId,
  signal,
  unit: null,
  count: 4,
  first_at: STARTED,
  last_at: ENDED,
  min: 0,
  max: 1,
  lo: [0, 0.5],
  hi: [1, 0.7]
})

function recording(extra: Partial<RunRecordingState> = {}): RunRecordingState {
  return {
    mode: 'full',
    segments: [],
    gaps: [],
    bytes: 0,
    written: 0,
    dropped: 0,
    stopped_at: null,
    stop_reason: null,
    overview_only_reason: null,
    ...extra
  }
}

const SEGMENT = {
  artifact_id: 'seg-1',
  index: 0,
  from_at: STARTED,
  to_at: ENDED,
  message_count: 10,
  bytes: 100
}

interface Seed {
  write_up?: RunWriteUp | null
  findings?: RunFindingRecord[]
  recording?: RunRecordingState | null
  segments?: Array<typeof SEGMENT>
  sensors?: SensorReference[]
}

function detailOf(seed: Seed = {}): RunDetail {
  return {
    summary: RUN,
    manifest: {
      schema_version: 3,
      robot_id: null,
      started_at: STARTED,
      packets: [],
      sensors: seed.sensors ?? [],
      parts: [
        { entity_id: 'part-a', name: 'servo A', device_id: 'dev-a' },
        { entity_id: 'part-b', name: 'servo B', device_id: 'dev-b' }
      ],
      snapshots: [],
      findings: seed.findings ?? [],
      overview_bucket_ms: 150_000,
      overview: [overview('dev-a', 'position'), overview('dev-b', 'current')],
      segments: seed.segments ?? []
    },
    recording: seed.recording ?? null,
    write_up: seed.write_up === undefined ? writeUp() : seed.write_up
  }
}

const getRunMock = vi.mocked(getRun)
const windowMock = vi.mocked(getRunWindow)
const scrollIntoView = vi.fn()
const jsdomScroll = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollIntoView')

beforeEach(() => {
  vi.clearAllMocks()
  useBenchFindingFocusStore.getState().resetScope()
  Element.prototype.scrollIntoView = scrollIntoView
  windowMock.mockResolvedValue({
    from_ms: 0,
    to_ms: 300_000,
    bucket_ms: 500,
    source: 'recording',
    truncated: false,
    t0: null,
    series: []
  })
})
afterEach(() => {
  if (jsdomScroll) Object.defineProperty(Element.prototype, 'scrollIntoView', jsdomScroll)
  else delete (Element.prototype as Partial<Element>).scrollIntoView
})

/** The view as rendered, with the detail its read answered. */
interface RsvView extends RenderResult {
  detail: RunDetail
}

async function openView(
  seed: Seed = {},
  groupOf?: (partId: string) => string | null
): Promise<RsvView> {
  const detail = detailOf(seed)
  getRunMock.mockResolvedValue(detail)
  const view = render(<RecordedSessionView projectId="p" run={RUN} groupOf={groupOf} />)
  await screen.findByRole('region', { name: BENCH_COPY.session.whatHappened })
  return { ...view, detail }
}

const playheadTime = (container: HTMLElement): string | null =>
  container.querySelector('.recorded-timeline__playhead-time')?.textContent ?? null

describe('RecordedSessionView: the session line and the recording lines', () => {
  it('shows the session line and reads the run once', async () => {
    const { detail } = await openView()

    expect(screen.getByText(sessionLine(detail, new Date()))).toBeInTheDocument()
    expect(getRunMock).toHaveBeenCalledTimes(1)
    expect(getRunMock.mock.calls[0].slice(0, 2)).toEqual(['p', 'run-1'])
  })

  it('says where full-rate recording stopped at the session cap', async () => {
    await openView({
      recording: recording({ stop_reason: 'session_cap', stopped_at: at(134_300) })
    })
    expect(screen.getByText(BENCH_COPY.session.capStopped('02:14.3'))).toBeInTheDocument()
    expect(screen.queryByText(BENCH_COPY.session.overviewOnly)).toBeNull()
  })

  it('says where full-rate recording stopped when its API stopped (a lost run)', async () => {
    await openView({
      recording: recording({ stop_reason: 'interrupted', stopped_at: at(60_000) })
    })
    expect(screen.getByText(BENCH_COPY.session.interruptedStopped('01:00.0'))).toBeInTheDocument()
    expect(screen.queryByText(/512 MiB/)).toBeNull()
  })

  it('says nothing of a stop it has no time for', async () => {
    await openView({ recording: recording({ stop_reason: 'interrupted', stopped_at: null }) })
    expect(screen.queryByText(/saved at full rate/)).toBeNull()
  })

  it('says the session was recorded as an overview only at the project cap', async () => {
    await openView({
      recording: recording({ mode: 'overview_only', overview_only_reason: 'project_cap' })
    })
    expect(screen.getByText(BENCH_COPY.session.overviewOnly)).toBeInTheDocument()
  })

  it('says a refused spool’s overview-only session was not the project cap', async () => {
    // The server's reason for a refused spool (bench-runs.md); the type names it in runsApi.ts.
    const spool = 'spool_unavailable' as unknown as RunRecordingState['overview_only_reason']
    await openView({ recording: recording({ mode: 'overview_only', overview_only_reason: spool }) })
    expect(screen.getByText(BENCH_COPY.session.spoolUnavailable)).toBeInTheDocument()
    expect(screen.queryByText(/20 GiB/)).toBeNull()
  })

  it('says neither for a whole recording', async () => {
    await openView({ recording: recording() })
    expect(screen.queryByText(/512 MiB|20 GiB/)).toBeNull()
  })

  it('draws each gap as a hatched range titled with its count', async () => {
    const { container } = await openView({
      recording: recording({ gaps: [{ from_at: at(10_000), to_at: at(20_000), count: 37 }] })
    })
    const gap = container.querySelector('[data-gap]')
    expect(gap).toHaveAttribute('title', BENCH_COPY.session.gap(37))
  })

  it('says the session could not be read when its first read fails', async () => {
    getRunMock.mockRejectedValue(new Error('gone'))
    render(<RecordedSessionView projectId="p" run={RUN} />)
    expect(await screen.findByRole('alert')).toHaveTextContent(BENCH_COPY.sessions.loadFailed)
  })
})

// SOLUSDEV-330 P5-16 RV4: the video's own stop and gaps, only while the visible manifest lists a
// camera row. P4's stop line is shown once, from `stop_reason`, else from `sensor_stop_reason`.
const CAMERA_ROW: SensorReference = {
  artifact_id: 'v1',
  timestamp: STARTED,
  kind: 'camera',
  device_id: 'dev-a',
  segment: { from_at: STARTED, to_at: ENDED, codec: 'avc1.42E01F', producer: 'solus-desktop' }
}
const videoView = (extra: Partial<RunRecordingState>, sensors = [CAMERA_ROW]): Promise<RsvView> =>
  openView({ sensors, recording: recording(extra) })

describe('RecordedSessionView: the video stop lines', () => {
  it('says where the video stopped at the segment limit and when its writer failed', async () => {
    const first = await videoView({
      sensor_stop_reason: 'segment_limit',
      sensor_stopped_at: at(90_000)
    })
    expect(screen.getByText(BENCH_COPY.session.videoStopped('01:30.0'))).toBeInTheDocument()
    first.unmount()
    await videoView({ sensor_stop_reason: 'writer_failed', sensor_stopped_at: at(30_000) })
    expect(screen.getByText(BENCH_COPY.session.videoStopped('00:30.0'))).toBeInTheDocument()
  })

  it("shows P4's cap line from the video, at its time, when the telemetry says nothing", async () => {
    await videoView({ sensor_stop_reason: 'session_cap', sensor_stopped_at: at(134_300) })
    expect(screen.getByText(BENCH_COPY.session.capStopped('02:14.3'))).toBeInTheDocument()
    expect(screen.queryByText(/^Video stopped/)).toBeNull()
  })

  it('shows the cap line once when both say it', async () => {
    await videoView({
      stop_reason: 'session_cap',
      stopped_at: at(60_000),
      sensor_stop_reason: 'session_cap',
      sensor_stopped_at: at(61_000)
    })
    expect(screen.getAllByText(/the session reached 512 MiB/)).toHaveLength(1)
    expect(screen.getByText(BENCH_COPY.session.capStopped('01:00.0'))).toBeInTheDocument()
  })

  it('shows the interrupted line once when both say it', async () => {
    await videoView({
      stop_reason: 'interrupted',
      stopped_at: at(60_000),
      sensor_stop_reason: 'interrupted',
      sensor_stopped_at: at(60_000)
    })
    expect(screen.getAllByText(/the API recording it stopped/)).toHaveLength(1)
  })
})

describe('RecordedSessionView: the video stop lines beside the telemetry', () => {
  it("shows the video's interrupted line beside a telemetry segment limit", async () => {
    await videoView({
      stop_reason: 'segment_limit',
      stopped_at: at(30_000),
      sensor_stop_reason: 'interrupted',
      sensor_stopped_at: at(60_000)
    })
    expect(screen.getByText(BENCH_COPY.session.interruptedStopped('01:00.0'))).toBeInTheDocument()
  })

  it('shows both lines for an interrupted telemetry and a video at its segment limit', async () => {
    await videoView({
      stop_reason: 'interrupted',
      stopped_at: at(60_000),
      sensor_stop_reason: 'segment_limit',
      sensor_stopped_at: at(30_000)
    })
    expect(screen.getByText(BENCH_COPY.session.interruptedStopped('01:00.0'))).toBeInTheDocument()
    expect(screen.getByText(BENCH_COPY.session.videoStopped('00:30.0'))).toBeInTheDocument()
  })

  it('draws each video gap on the camera row', async () => {
    const { container } = await videoView({
      sensor_gaps: [{ from_at: at(10_000), to_at: at(20_000), count: 12 }]
    })
    fireEvent.click(screen.getByRole('button', { name: 'Other · 2 parts' }))
    const gap = container.querySelector('[data-row="part:part-a"] [data-video-gap]')
    expect(gap).toHaveAttribute('title', BENCH_COPY.session.videoGap(12))
  })

  it('shows neither line nor range when the visible manifest lists no camera row', async () => {
    const lidar = { ...CAMERA_ROW, kind: 'lidar' as const }
    const { container } = await videoView(
      {
        sensor_stop_reason: 'segment_limit',
        sensor_stopped_at: at(30_000),
        sensor_gaps: [{ from_at: at(10_000), to_at: at(20_000), count: 12 }]
      },
      [lidar]
    )
    fireEvent.click(screen.getByRole('button', { name: 'Other · 2 parts' }))
    expect(container.querySelector('[data-row="part:part-a"]')).not.toBeNull()
    expect(screen.queryByText(/^Video stopped/)).toBeNull()
    expect(container.querySelector('[data-video-gap]')).toBeNull()
    cleanup()
    const cap = await videoView({ sensor_stop_reason: 'session_cap', sensor_stopped_at: at(1) }, [])
    expect(cap.container.textContent).not.toMatch(/512 MiB/)
  })
})

describe('RecordedSessionView: What happened', () => {
  it('says written by SOL only for a model-made write-up', async () => {
    const fixed = await openView()
    expect(screen.getByText('servo A: 2 signals recorded.')).toBeInTheDocument()
    expect(screen.queryByText(BENCH_COPY.session.writtenBySol)).toBeNull()
    fixed.unmount()

    await openView({ write_up: writeUp({ model_made: true }) })
    expect(screen.getByText(BENCH_COPY.session.writtenBySol)).toBeInTheDocument()
  })

  it('says SOL is writing it while the write-up is being written', async () => {
    await openView({ write_up: writeUp({ state: 'writing' }, { what_happened: [] }) })
    expect(screen.getByText(BENCH_COPY.session.writing)).toBeInTheDocument()
  })

  it('shows the trimmed line', async () => {
    await openView({ write_up: writeUp({ trimmed: true }) })
    expect(screen.getByText(BENCH_COPY.session.trimmed)).toBeInTheDocument()
  })

  it('writes it again through regenerateWriteUp and shows its answer', async () => {
    vi.mocked(regenerateWriteUp).mockResolvedValue({
      write_up: writeUp({ model_made: true }, { what_happened: [line('servo A moved twice.')] }),
      stored: false
    })
    await openView({ write_up: null })

    fireEvent.click(screen.getByRole('button', { name: BENCH_COPY.session.writeAgain }))
    expect(await screen.findByText('servo A moved twice.')).toBeInTheDocument()
    expect(vi.mocked(regenerateWriteUp).mock.calls[0].slice(0, 2)).toEqual(['p', 'run-1'])
    expect(screen.getByText(BENCH_COPY.session.writtenBySol)).toBeInTheDocument()
  })
})

describe('RecordedSessionView: Findings and the playhead', () => {
  const FINDINGS = [
    finding('late', 'part-b', 134_300, 140_000),
    finding('early', 'part-a', 5_000, 6_000)
  ]

  it('tags the findings F1.. in time order and shows their exact times', async () => {
    await openView({ findings: FINDINGS })
    const block = screen.getByRole('region', { name: BENCH_COPY.session.findings(2) })
    const items = within(block).getAllByRole('listitem')

    expect(items.map((item) => item.textContent)).toEqual([
      'F100:05.0early headline',
      'F202:14.3late headline'
    ])
  })

  it('moves the playhead to a finding’s time and opens its row on a click', async () => {
    const { container } = await openView({ findings: FINDINGS })
    expect(playheadTime(container)).toBe('00:00.0')

    fireEvent.click(screen.getByRole('button', { name: /late headline/ }))
    expect(playheadTime(container)).toBe('02:14.3')
    const label = screen.getByRole('button', { name: 'servo B' })
    expect(label).toHaveAttribute('aria-expanded', 'true')
    expect(windowMock).toHaveBeenCalledTimes(1)
    expect(windowMock.mock.calls[0][2]).toMatchObject({ partIds: ['part-b'], signals: ['current'] })
    await waitFor(() => expect(scrollIntoView).toHaveBeenCalled())
    expect(scrollIntoView.mock.contexts.at(-1)).toBe(label.closest('[data-row]'))
  })

  it('jumps the same way from a tag on the axis', async () => {
    const { container } = await openView({ findings: FINDINGS })
    const axis = container.querySelector('.recorded-timeline__axis') as HTMLElement

    fireEvent.click(within(axis).getByRole('button', { name: BENCH_COPY.findings.tag('F1') }))
    expect(playheadTime(container)).toBe('00:05.0')
    expect(screen.getByRole('button', { name: 'servo A' })).toHaveAttribute('aria-expanded', 'true')
    await act(async () => {})
  })

  it('opens a row from its label with one window read over the whole span', async () => {
    await openView()
    // Two rows and no finding: one collapsed group, opened first.
    fireEvent.click(
      screen.getByRole('button', { name: BENCH_COPY.session.group('Other', 2, 'parts') })
    )
    fireEvent.click(screen.getByRole('button', { name: 'servo A' }))

    expect(windowMock).toHaveBeenCalledTimes(1)
    expect(windowMock.mock.calls[0][2]).toMatchObject({
      partIds: ['part-a'],
      signals: ['position'],
      fromMs: 0
    })
    // The whole run: no `to_ms`, so the server ends where the run ends.
    expect(windowMock.mock.calls[0][2]).not.toHaveProperty('toMs')
    await act(async () => {})
  })

  it('numbers its tags in a scope of its own, leaving the live bench’s tags unchanged', async () => {
    useBenchFindingFocusStore.getState().setFindings([{ id: 'live-finding', at: 1 }])
    const live = useBenchFindingFocusStore.getState().tags
    await openView({ findings: FINDINGS })

    expect(useBenchFindingFocusStore.getState().tags).toBe(live)
    expect(useBenchFindingFocusStore.getState().tags.has('early')).toBe(false)
    const tag = screen.getAllByRole('button', { name: BENCH_COPY.findings.tag('F1') })[0]
    fireEvent.mouseEnter(tag)
    expect(useBenchFindingFocusStore.getState().hovered).toBeNull()
    expect(tag).toHaveAttribute('data-hot')
  })
})

describe('RecordedSessionView: the comparison and the further blocks', () => {
  it('shows no comparison block on a first session', async () => {
    await openView()
    expect(screen.queryByText(BENCH_COPY.session.onlyBecause)).toBeNull()
    expect(screen.queryByRole('button', { name: BENCH_COPY.session.showWhatChanged })).toBeNull()
  })

  it('shows the comparison with its label, and What changed with Show what changed', async () => {
    await openView({
      write_up: writeUp(
        { compared_with: 'run-0' },
        {
          comparison: [line('Compared with pick: 1 new, 0 cleared, 0 persisting findings.')],
          what_changed: [line('config_version of servo A changed.')],
          try_next: [line('over current: a possible cause is load: 1.6 A.')]
        }
      )
    })

    expect(screen.getByText(BENCH_COPY.session.onlyBecause)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: BENCH_COPY.session.showWhatChanged }))
    expect(screen.getByText('config_version of servo A changed.')).toBeInTheDocument()
    expect(screen.getByText(BENCH_COPY.session.tryNext)).toBeInTheDocument()
  })
})

describe('RecordedSessionView: the downloads', () => {
  it('offers only the session file when nothing was recorded at full rate', async () => {
    await openView()
    expect(screen.getByRole('button', { name: BENCH_COPY.session.downloadManifest })).toBeVisible()
    expect(screen.queryByRole('button', { name: BENCH_COPY.session.downloadRecording })).toBeNull()
  })

  it('downloads the recording and the session file through fetchRunFile', async () => {
    const blob = new Blob(['x'])
    vi.mocked(fetchRunFile).mockResolvedValue(blob)
    await openView({ segments: [SEGMENT] })

    fireEvent.click(screen.getByRole('button', { name: BENCH_COPY.session.downloadRecording }))
    await waitFor(() => expect(saveRunFile).toHaveBeenCalledTimes(1))
    fireEvent.click(screen.getByRole('button', { name: BENCH_COPY.session.downloadManifest }))
    await waitFor(() => expect(saveRunFile).toHaveBeenCalledTimes(2))

    expect(vi.mocked(fetchRunFile).mock.calls.map((call) => call.slice(0, 3))).toEqual([
      ['p', 'run-1', 'recording'],
      ['p', 'run-1', 'manifest']
    ])
    expect(vi.mocked(saveRunFile).mock.calls).toEqual([
      [blob, 'pick and place.mcap'],
      [blob, 'pick and place.bench-run.json']
    ])
  })

  it('says a download failed', async () => {
    vi.mocked(fetchRunFile).mockRejectedValue(new Error('404'))
    await openView()

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: BENCH_COPY.session.downloadManifest }))
    })
    expect(await screen.findByText(BENCH_COPY.session.downloadFailed)).toBeInTheDocument()
    expect(saveRunFile).not.toHaveBeenCalled()
  })
})

describe('RecordedSessionView: rows', () => {
  it('draws one group without groupOf, and groups by groupOf when given', async () => {
    const plain = await openView()
    expect(plain.container.querySelectorAll('[data-group]')).toHaveLength(1)
    plain.unmount()

    const grouped = await openView({}, (id) => (id === 'part-a' ? 'Arm' : 'Base'))
    expect(grouped.container.querySelectorAll('[data-group]')).toHaveLength(2)
  })

  it('renders part names and the run name as text', async () => {
    const base = detailOf()
    const named: RunDetail = {
      ...base,
      summary: { ...RUN, name: '<b>run</b>' },
      manifest: {
        ...base.manifest,
        parts: [{ entity_id: 'part-a', name: '<i>servo</i>', device_id: 'dev-a' }],
        overview: [overview('dev-a', 'position')]
      }
    }
    getRunMock.mockResolvedValue(named)
    const { container } = render(
      <RecordedSessionView projectId="p" run={{ ...RUN, name: '<b>run</b>' }} />
    )

    expect(await screen.findByText('<i>servo</i>')).toBeInTheDocument()
    expect(container.querySelector('b, i')).toBeNull()
  })

  it('draws a row per part of a run with no overview, from its sample, and opens one', async () => {
    const base = detailOf()
    const sim: RunDetail = {
      ...base,
      summary: { ...RUN, origin: 'sim' },
      manifest: {
        ...base.manifest,
        schema_version: 2,
        packets: [
          { device_id: 'dev-a', timestamp: at(0), values: { position: 1 }, units: {} },
          { device_id: 'dev-a', timestamp: at(60_000), values: { position: 2 }, units: {} }
        ],
        overview: undefined,
        overview_bucket_ms: 0
      }
    }
    getRunMock.mockResolvedValue(sim)
    const { container } = render(<RecordedSessionView projectId="p" run={sim.summary} />)
    await screen.findByRole('region', { name: BENCH_COPY.session.whatHappened })
    fireEvent.click(
      screen.getByRole('button', { name: BENCH_COPY.session.group('Other', 2, 'parts') })
    )

    const rows = [...container.querySelectorAll('[data-row]')]
    expect(rows.map((r) => r.getAttribute('data-row'))).toEqual(['part:part-a', 'part:part-b'])
    const trace = container.querySelector('[data-row="part:part-a"] [data-trace] path')
    expect(trace?.getAttribute('d')).toMatch(/^M\d/)
    fireEvent.click(screen.getByRole('button', { name: 'servo A' }))
    expect(windowMock.mock.calls[0][2]).toMatchObject({
      partIds: ['part-a'],
      signals: ['position']
    })
    await act(async () => {})
  })
})

describe('RecordedSessionView: writing a written write-up again', () => {
  it('offers Write it again under a written write-up and shows the reader’s copy', async () => {
    vi.mocked(regenerateWriteUp).mockResolvedValue({
      write_up: writeUp(
        { sol_mode: 'guide' },
        { what_happened: [line('Servo A moved twice; a servo turns to the angle it is told.')] }
      ),
      stored: false
    })
    await openView()
    expect(screen.getByText('servo A: 2 signals recorded.')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: BENCH_COPY.session.writeAgain }))
    expect(
      await screen.findByText('Servo A moved twice; a servo turns to the angle it is told.')
    ).toBeInTheDocument()
    expect(screen.queryByText('servo A: 2 signals recorded.')).toBeNull()
    expect(regenerateWriteUp).toHaveBeenCalledTimes(1)
  })

  it('keeps the written lines and says SOL could not write it when the rewrite fails', async () => {
    vi.mocked(regenerateWriteUp).mockRejectedValue(new Error('busy'))
    await openView()

    fireEvent.click(screen.getByRole('button', { name: BENCH_COPY.session.writeAgain }))
    expect(await screen.findByText(BENCH_COPY.session.writeFailed)).toBeInTheDocument()
    expect(screen.getByText('servo A: 2 signals recorded.')).toBeInTheDocument()
  })

  it('offers no Write it again for a run that is not a recorded session', async () => {
    for (const origin of ['sim', 'recorded', 'synthetic'] as const) {
      const run = { ...RUN, origin }
      getRunMock.mockResolvedValue({ ...detailOf(), summary: run })
      const { unmount } = render(<RecordedSessionView projectId="p" run={run} />)
      await screen.findByText('servo A: 2 signals recorded.')
      expect(screen.queryByRole('button', { name: BENCH_COPY.session.writeAgain })).toBeNull()
      unmount()
    }
  })
})

const CONVERTED: RunSummary = {
  ...RUN,
  origin: 'recorded',
  subject: { kind: 'recording', root_id: null, part_ids: [], source: 'recording' }
}
const topicsMock = vi.mocked(getRecordingTopics)

const TOPICS: RecordingTopics = {
  fileName: 'run_0412.mcap',
  format: 'mcap',
  durationMs: 300_000,
  rebased: false,
  channels: [
    {
      deviceId: 'dev-a',
      topic: 'dev-a',
      type: 'sensor_msgs/msg/JointState',
      kind: 'scalar',
      count: 10,
      rateHz: 10,
      firstAt: STARTED,
      lastAt: ENDED,
      signals: ['position'],
      reason: null,
      partId: 'part-a'
    },
    {
      deviceId: '/imu/data',
      topic: '/imu/data',
      type: 'sensor_msgs/msg/Imu',
      kind: 'scalar',
      count: 10,
      rateHz: 10,
      firstAt: STARTED,
      lastAt: ENDED,
      signals: ['accel_x'],
      reason: null,
      partId: null
    }
  ],
  channelsCut: 0,
  namesRefused: 0,
  messagesLate: 0,
  stop: null,
  judged: 'done',
  unchecked: 0,
  robotHintName: null,
  robotHintOverlap: 0,
  candidates: {}
}

describe('RecordedSessionView: a converted recording (P6-23)', () => {
  it('shows This recording and Raw channels above the session line, before Replay', async () => {
    topicsMock.mockResolvedValue(TOPICS)
    getRunMock.mockResolvedValue({ ...detailOf(), summary: CONVERTED })
    render(<RecordedSessionView projectId="p" run={CONVERTED} />)
    const recording = await screen.findByRole('heading', {
      name: BENCH_COPY.recording.window.title
    })
    const raw = screen.getByRole('heading', { name: BENCH_COPY.recording.raw.title(1) })
    const replay = screen.getByRole('button', { name: BENCH_COPY.session.replay })
    const before = Node.DOCUMENT_POSITION_FOLLOWING
    expect(recording.compareDocumentPosition(replay) & before).toBe(before)
    expect(raw.compareDocumentPosition(replay) & before).toBe(before)
    expect(recording.closest('.bench-grid')).toBe(raw.closest('.bench-grid'))
    expect(topicsMock).toHaveBeenCalledTimes(1)
    expect(topicsMock.mock.calls[0]).toEqual(['p', 'run-1'])
  })

  it('a converted run whose topics answer 404 shows neither window', async () => {
    topicsMock.mockRejectedValue(new ApiError(404, 'not_found', 'not a converted recording'))
    getRunMock.mockResolvedValue({ ...detailOf(), summary: CONVERTED })
    render(<RecordedSessionView projectId="p" run={CONVERTED} />)
    await screen.findByRole('region', { name: BENCH_COPY.session.whatHappened })
    await waitFor(() => expect(topicsMock).toHaveBeenCalledTimes(1))
    expect(screen.queryByRole('heading', { name: BENCH_COPY.recording.window.title })).toBeNull()
  })

  it('a recorded session keeps its old rule: no topics read, neither window', async () => {
    await openView()
    expect(topicsMock).not.toHaveBeenCalled()
    expect(screen.queryByRole('heading', { name: BENCH_COPY.recording.window.title })).toBeNull()
    expect(screen.queryByText(/^Raw channels/)).toBeNull()
  })
})

// SOLUSDEV-330 P6-25 (V14): a converted run's scrubber, above the session line, moves the one
// playhead with the finding tags; a recorded session has none (windows on open: in its own test).
const scrubber = (): HTMLElement =>
  screen.getByRole('slider', { name: BENCH_COPY.recording.scrubber.label })

describe('RecordedSessionView: the scrubber of a converted recording (P6-25)', () => {
  const FINDINGS = [finding('early', 'part-a', 5_000, 6_000)]

  async function openConverted(): Promise<RenderResult> {
    topicsMock.mockResolvedValue(TOPICS)
    getRunMock.mockResolvedValue({ ...detailOf({ findings: FINDINGS }), summary: CONVERTED })
    const view = render(<RecordedSessionView projectId="p" run={CONVERTED} />)
    await screen.findByRole('slider', { name: BENCH_COPY.recording.scrubber.label })
    return view
  }

  it('draws the scrubber above the session line, with its F mark and its times', async () => {
    const { container } = await openConverted()
    const following = Node.DOCUMENT_POSITION_FOLLOWING
    const bar = container.querySelector('.run-scrubber') as HTMLElement
    const line = container.querySelector('.recorded-session__line') as HTMLElement
    expect(bar.compareDocumentPosition(line) & following).toBe(following)
    expect(within(bar).getByRole('button', { name: BENCH_COPY.findings.tag('F1') })).toBeVisible()
    expect(scrubber()).toHaveAttribute('aria-valuemax', String(300_000))
    expect(within(bar).getByText(BENCH_COPY.recording.scrubber.at('00:00', '05:00'))).toBeVisible()
  })

  it("moves one playhead from a finding's tag, the scrubber and its play button", async () => {
    const { container } = await openConverted()
    const axis = container.querySelector('.recorded-timeline__axis') as HTMLElement
    fireEvent.click(within(axis).getByRole('button', { name: BENCH_COPY.findings.tag('F1') }))
    expect(scrubber()).toHaveAttribute('aria-valuenow', '5000')
    fireEvent.keyDown(scrubber(), { key: 'PageUp' })
    expect(playheadTime(container)).toBe('00:15.0')
    const bar = container.querySelector('.run-scrubber') as HTMLElement
    fireEvent.click(within(bar).getByRole('button', { name: BENCH_COPY.findings.tag('F1') }))
    expect(playheadTime(container)).toBe('00:05.0')

    const play = within(bar).getByRole('button', { name: BENCH_COPY.recording.scrubber.label })
    fireEvent.click(play)
    expect(play).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: BENCH_COPY.session.pause })).toBeInTheDocument()
    fireEvent.click(play)
    expect(play).toHaveAttribute('aria-pressed', 'false')
  })

  it('a recorded session has no scrubber', async () => {
    const { container } = await openView({ findings: FINDINGS })
    expect(screen.queryByRole('slider') ?? container.querySelector('.run-scrubber')).toBeNull()
  })
})

describe('RecordedSessionView: the findings and their tags show together', () => {
  it('numbers a finding tag in the same step in which the finding first shows', async () => {
    // A MutationObserver's callback runs once the task that changed the page is over: none may
    // see the session's blocks without the findings' tags (they were numbered one render late,
    // so a reader of the page, and now and then a test, saw the findings untagged).
    const untagged: boolean[] = []
    const observer = new MutationObserver(() => {
      if (!screen.queryByRole('region', { name: BENCH_COPY.session.whatHappened })) return
      const tags = screen.queryAllByRole('button', { name: BENCH_COPY.findings.tag('F1') })
      untagged.push(tags.length === 0)
    })
    observer.observe(document.body, { childList: true, subtree: true })
    try {
      await openView({ findings: [finding('early', 'part-a', 1000, 2000)] })
      await screen.findAllByRole('button', { name: BENCH_COPY.findings.tag('F1') })
    } finally {
      observer.disconnect()
    }
    expect(untagged.length).toBeGreaterThan(0)
    expect(untagged).not.toContain(true)
  })
})
