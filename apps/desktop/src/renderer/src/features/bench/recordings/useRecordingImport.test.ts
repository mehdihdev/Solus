// SOLUSDEV-330 P6-22: a recording opened from a file (live-bench.md §7, §11; spec 1.5, 1.6,
// 1.19). The upload goes through a fake XHR, the job and the run through an injected client, the
// clock is faked: the chip follows the job once a second while it runs, a done job opens its run.
import { act, renderHook, type RenderHookResult } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from 'vitest'
import type { ApiClient } from '../../../lib/api/client'
import { ApiError } from '../../../lib/api/envelope.types'
import { useWorkspaceStore } from '../../../store/workspaceStore'
import { BENCH_COPY } from '../benchCopy.constants'
import { SESSION_LIST_STALE_AFTER_MS } from '../useActiveBenchSessions'
import {
  useRecordingImport,
  type RecordingImport,
  type RecordingImportOptions
} from './useRecordingImport'

const PROJECT = 'p1'
const IMPORT = '0b8f3c1e-2d4a-4e5f-9a6b-7c8d9e0f1a2b'
const RUN_ID = '1c9e4d2f-3e5b-4f6a-8b7c-9d0e1f2a3b4c'
const JOB_PATH = `/projects/${PROJECT}/bench/recordings/${IMPORT}`
const RUN_PATH = `/projects/${PROJECT}/bench/runs/${RUN_ID}`

const job = (state: string, over: Record<string, unknown> = {}): Record<string, unknown> => ({
  import_id: IMPORT,
  state,
  name: 'arm.db3',
  format: 'ros2_db3',
  bytes: 2048,
  run_id: state === 'queued' || state === 'converting' ? null : RUN_ID,
  reason: null,
  limit: null,
  created_at: '2026-11-22T10:00:00Z',
  updated_at: '2026-11-22T10:00:01Z',
  ...over
})

const SUMMARY = {
  id: RUN_ID,
  robot_id: null,
  session_id: null,
  name: 'arm.db3',
  origin: 'recorded',
  status: 'completed',
  started_at: '2026-11-22T09:00:00Z',
  ended_at: '2026-11-22T09:00:12Z',
  packet_count: 0,
  drop_count: 0,
  artifact_id: null
}
const DETAIL = {
  summary: SUMMARY,
  manifest: {
    schema_version: 1,
    robot_id: null,
    started_at: '2026-11-22T09:00:00Z',
    packets: [],
    sensors: [],
    parts: [],
    snapshots: [],
    findings: []
  }
}

type Listener = ((event: ProgressEvent) => void) | null

/** The parts of an XMLHttpRequest the upload uses, recorded. */
class ImportXhrStub {
  url = ''
  body: unknown = undefined
  sent = false
  aborted = false
  status = 0
  responseText = ''
  upload: { onprogress: Listener } = { onprogress: null }
  onload: (() => void) | null = null
  onerror: (() => void) | null = null
  onabort: (() => void) | null = null
  open(_method: string, url: string): void {
    this.url = url
  }
  readonly setRequestHeader = (): void => undefined
  send(body: unknown): void {
    this.body = body
    this.sent = true
  }
  abort(): void {
    this.aborted = true
    this.onabort?.()
  }
  answer(status: number, body: unknown): void {
    this.answerText(status, JSON.stringify(body))
  }
  /** An answer that is not an envelope (a proxy's HTML page). */
  answerText(status: number, text: string): void {
    this.status = status
    this.responseText = text
    this.onload?.()
  }
  progress(loaded: number, total: number): void {
    this.upload.onprogress?.({ loaded, total, lengthComputable: true } as ProgressEvent)
  }
}

let xhrs: ImportXhrStub[]
let jobAnswers: Array<unknown>
const request = vi.fn()
const client: ApiClient = { request, requestPage: vi.fn() }
const createXhr = vi.fn(() => {
  const xhr = new ImportXhrStub()
  xhrs = [...xhrs, xhr]
  return xhr as unknown as XMLHttpRequest
})
const transport = { createXhr, getToken: async () => 'tok', baseUrl: 'http://api.test/api/v1/' }

/** Each job read takes the next answer (an Error rejects); the last one repeats. */
function answerJobs(...answers: unknown[]): void {
  jobAnswers = answers
}

async function answerOf(path: string): Promise<unknown> {
  if (path === RUN_PATH) return DETAIL
  if (path !== JOB_PATH) throw new Error(`unexpected read ${path}`)
  const next = jobAnswers.length > 1 ? jobAnswers.shift() : jobAnswers[0]
  if (next instanceof Error) throw next
  return next
}

const jobReads = (): number => request.mock.calls.filter(([path]) => path === JOB_PATH).length

interface ImportRig {
  view: RenderHookResult<RecordingImport, unknown>
  onDone: Mock
  onImported: Mock
}

function mount(over: Partial<RecordingImportOptions> = {}): ImportRig {
  const onDone = vi.fn()
  const onImported = vi.fn()
  const view = renderHook(() =>
    useRecordingImport({
      projectId: PROJECT,
      onDone,
      onImported,
      deps: { transport, client },
      ...over
    })
  )
  return { view, onDone, onImported }
}

const flush = async (): Promise<void> => {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })
}
const tick = async (ms = 1000): Promise<void> => {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
}

const bag = (name = 'arm.db3', size = 2048): File => new File([new Uint8Array(size)], name)

/** Picks a file and lets the server accept it as `queued`. */
async function accepted(
  view: ReturnType<typeof mount>['view'],
  file = bag()
): Promise<ImportXhrStub> {
  act(() => view.result.current.pick(file))
  await flush()
  const xhr = xhrs[xhrs.length - 1]
  act(() => xhr.answer(202, { data: job('queued') }))
  await flush()
  return xhr
}

beforeEach(() => {
  vi.useFakeTimers()
  xhrs = []
  jobAnswers = []
  request.mockReset()
  request.mockImplementation(answerOf)
  createXhr.mockClear()
  localStorage.clear()
  sessionStorage.clear()
  useWorkspaceStore.setState({ linked: true, project: { id: PROJECT, name: 'Rover' } })
})
afterEach(() => {
  vi.useRealTimers()
})

describe('useRecordingImport: the upload', () => {
  it('uploads a picked file and shows its progress on the chip', async () => {
    const { view } = mount()
    const file = bag()
    act(() => view.result.current.pick(file))
    await flush()
    expect(xhrs).toHaveLength(1)
    expect(xhrs[0].body).toBe(file)
    expect(xhrs[0].url).toBe('http://api.test/api/v1/projects/p1/bench/recordings?name=arm.db3')
    expect(view.result.current.chip).toEqual({ phase: 'uploading', name: 'arm.db3', pct: 0 })
    act(() => xhrs[0].progress(860, 2048))
    expect(view.result.current.chip).toEqual({ phase: 'uploading', name: 'arm.db3', pct: 41 })
    act(() => xhrs[0].progress(2048, 2048))
    expect(view.result.current.chip).toMatchObject({ pct: 100 })
    expect(view.result.current.error).toBeNull()
  })

  it('refuses an empty file, one over 512 MiB and another kind before any request', async () => {
    const { view } = mount()
    act(() => view.result.current.pick(bag('arm.db3', 0)))
    await flush()
    expect(view.result.current.error).toBe(BENCH_COPY.recording.refused.empty)
    const big = { name: 'arm.mcap', size: 512 * 1024 * 1024 + 1 } as unknown as File
    act(() => view.result.current.pick(big))
    await flush()
    expect(view.result.current.error).toBe(BENCH_COPY.recording.refused.tooLarge)
    act(() => view.result.current.pick(bag('arm.bag')))
    await flush()
    expect(view.result.current.error).toBe(BENCH_COPY.recording.refused.notABag)
    expect(createXhr).not.toHaveBeenCalled()
    expect(view.result.current.chip).toBeNull()
    act(() => view.result.current.dismissError())
    expect(view.result.current.error).toBeNull()
  })

  it('shows a refusal of the upload by its reason, and the server line of any other', async () => {
    const { view } = mount()
    act(() => view.result.current.pick(bag('x.mcap')))
    await flush()
    const refusal = { code: 'not_a_recording', message: 'Solus opens an MCAP file.' }
    act(() => xhrs[0].answer(415, { error: refusal }))
    await flush()
    expect(view.result.current.chip).toEqual({
      phase: 'failed',
      name: 'x.mcap',
      reason: 'not_a_recording'
    })
    act(() => view.result.current.pick(bag('y.mcap')))
    await flush()
    const limited = { code: 'rate_limited', message: 'Too many uploads. Try again later.' }
    act(() => xhrs[1].answer(429, { error: limited }))
    await flush()
    expect(view.result.current.chip).toBeNull()
    expect(view.result.current.error).toBe('Too many uploads. Try again later.')
  })
})

// Finding 25 (P6 review): a failure the client authors (a dropped connection, an answer its
// strict reader refused) says fixed words; a drop keeps the file for Retry.
describe('useRecordingImport: an upload that fails before the server says why', () => {
  it('a network drop during the upload keeps the failed chip with Retry, in fixed words', async () => {
    const { view } = mount()
    const file = bag('x.mcap')
    act(() => view.result.current.pick(file))
    await flush()
    act(() => xhrs[0].onerror?.())
    await flush()
    expect(view.result.current.chip).toEqual({
      phase: 'failed',
      name: 'x.mcap',
      reason: 'short_body'
    })
    expect(view.result.current.error).toBeNull()
    act(() => view.result.current.retry())
    await flush()
    expect(xhrs).toHaveLength(2)
    expect(xhrs[1].body).toBe(file)
  })

  it('an accepted upload whose answer cannot be read shows the fixed line, not the decoder’s', async () => {
    const { view } = mount()
    act(() => view.result.current.pick(bag('x.mcap')))
    await flush()
    act(() => xhrs[0].answer(202, { data: { import_id: 'not-a-job' } }))
    await flush()
    expect(view.result.current.error).toBe(BENCH_COPY.recording.unreadableAnswer)
    expect(view.result.current.chip).toBeNull()
    expect(jobReads()).toBe(0)
  })
})

// Finding 8 (P6 review, round 2): an answer with no server code (a proxy's HTML page) says the
// fixed line, never the client's own words; a 5xx keeps the file for Retry, a 4xx drops it.
const PROXY_PAGE = '<html><body><h1>502 Bad Gateway</h1></body></html>'

describe('useRecordingImport: an upload answered without a server code', () => {
  it('a 502 with an HTML body keeps the failed chip and the file for Retry, in the fixed line', async () => {
    const { view } = mount()
    const file = bag('x.mcap')
    act(() => view.result.current.pick(file))
    await flush()
    act(() => xhrs[0].answerText(502, PROXY_PAGE))
    await flush()
    expect(view.result.current.chip).toEqual({
      phase: 'failed',
      name: 'x.mcap',
      reason: 'short_body'
    })
    expect(view.result.current.error).toBe(BENCH_COPY.recording.unreadableAnswer)
    expect(view.result.current.error).not.toContain('Request failed with status')
    act(() => view.result.current.retry())
    await flush()
    expect(xhrs).toHaveLength(2)
    expect(xhrs[1].body).toBe(file)
  })

  it('a 413 with an HTML body drops the file and shows the fixed line', async () => {
    const { view } = mount()
    act(() => view.result.current.pick(bag('x.mcap')))
    await flush()
    act(() => xhrs[0].answerText(413, '<html>413 Request Entity Too Large</html>'))
    await flush()
    expect(view.result.current.chip).toBeNull()
    expect(view.result.current.error).toBe(BENCH_COPY.recording.unreadableAnswer)
    act(() => view.result.current.retry())
    await flush()
    expect(xhrs).toHaveLength(1)
  })

  it('a coded 5xx refusal still shows the server line and drops the file', async () => {
    const { view } = mount()
    act(() => view.result.current.pick(bag('x.mcap')))
    await flush()
    const down = { code: 'unavailable', message: 'Solus is busy. Try again in a minute.' }
    act(() => xhrs[0].answer(503, { error: down }))
    await flush()
    expect(view.result.current.chip).toBeNull()
    expect(view.result.current.error).toBe('Solus is busy. Try again in a minute.')
  })
})

describe('useRecordingImport: the job', () => {
  it('reads the job once a second while it runs, then opens the run it made', async () => {
    const { view, onDone, onImported } = mount()
    await accepted(view)
    const reading = { phase: 'reading', name: 'arm.db3', staleMs: null }
    expect(view.result.current.chip).toEqual(reading)
    expect(jobReads()).toBe(0)
    answerJobs(job('converting'), job('filing'), job('judging'), job('done'))
    await tick()
    expect(jobReads()).toBe(1)
    expect(view.result.current.chip).toEqual(reading)
    await tick()
    expect(view.result.current.chip).toEqual({ ...reading, phase: 'checking' })
    await tick()
    expect(view.result.current.chip).toEqual({ ...reading, phase: 'checking' })
    expect(onDone).not.toHaveBeenCalled()
    await tick()
    expect(jobReads()).toBe(4)
    expect(request).toHaveBeenCalledWith(RUN_PATH)
    expect(onDone).toHaveBeenCalledTimes(1)
    expect(onDone.mock.calls[0][0]).toMatchObject({ id: RUN_ID, name: 'arm.db3' })
    expect(onImported).toHaveBeenCalledTimes(1)
    expect(view.result.current.chip).toBeNull()
    await tick(5000)
    expect(jobReads()).toBe(4)
  })

  it("shows a failed job's reason with Retry, which sends the same file again", async () => {
    const { view } = mount()
    const file = bag()
    await accepted(view, file)
    answerJobs(job('failed', { reason: 'unreadable' }))
    await tick()
    expect(view.result.current.chip).toEqual({
      phase: 'failed',
      name: 'arm.db3',
      reason: 'unreadable'
    })
    await tick(3000)
    expect(jobReads()).toBe(1)
    act(() => view.result.current.retry())
    await flush()
    expect(xhrs).toHaveLength(2)
    expect(xhrs[1].body).toBe(file)
    expect(view.result.current.chip).toMatchObject({ phase: 'uploading' })
    // The file lives in memory only: no storage holds its name.
    const stored = [localStorage, sessionStorage].flatMap((store) =>
      Array.from(
        { length: store.length },
        (_, i) => `${store.key(i)}=${store.getItem(store.key(i) ?? '')}`
      )
    )
    expect(stored.join('\n')).not.toContain('arm.db3')
    expect(sessionStorage.length).toBe(0)
  })
})

describe('useRecordingImport: failed reads and a second pick', () => {
  it('reads a job the API forgot (404) as interrupted', async () => {
    const { view } = mount()
    await accepted(view)
    answerJobs(new ApiError(404, 'not_found', 'Not found'))
    await tick()
    expect(view.result.current.chip).toEqual({
      phase: 'failed',
      name: 'arm.db3',
      reason: 'interrupted'
    })
    await tick(3000)
    expect(jobReads()).toBe(1)
  })

  it('keeps the chip through failed reads, marked stale after the stale time', async () => {
    const { view } = mount()
    await accepted(view)
    answerJobs(job('filing'), new ApiError(0, 'network_error', 'offline'))
    await tick()
    const checking = { phase: 'checking', name: 'arm.db3', staleMs: null }
    expect(view.result.current.chip).toEqual(checking)
    await tick(SESSION_LIST_STALE_AFTER_MS - 1000)
    expect(view.result.current.chip).toEqual(checking)
    await tick()
    expect(view.result.current.chip).toEqual({ ...checking, staleMs: SESSION_LIST_STALE_AFTER_MS })
    answerJobs(job('judging'))
    await tick()
    expect(view.result.current.chip).toEqual(checking)
  })

  it('a second pick while one runs shows the refusal of the server and keeps the first', async () => {
    const { view } = mount()
    await accepted(view)
    act(() => view.result.current.pick(bag('other.mcap')))
    await flush()
    const busy = { code: 'import_in_flight', message: 'One recording is already being opened.' }
    act(() => xhrs[1].answer(409, { error: busy }))
    await flush()
    expect(view.result.current.error).toBe('One recording is already being opened.')
    expect(view.result.current.chip).toEqual({ phase: 'reading', name: 'arm.db3', staleMs: null })
    answerJobs(job('converting'))
    await tick()
    expect(jobReads()).toBe(1)
  })
})

describe('useRecordingImport: Cancel and the workspace', () => {
  it('Cancel aborts the upload and leaves nothing', async () => {
    const { view } = mount()
    act(() => view.result.current.pick(bag()))
    await flush()
    act(() => view.result.current.cancel())
    await flush()
    expect(xhrs[0].aborted).toBe(true)
    expect(view.result.current.chip).toBeNull()
    expect(view.result.current.error).toBeNull()
  })

  it('Cancel after the job was accepted forgets it: no more reads, nothing cancelled', async () => {
    const { view, onDone } = mount()
    await accepted(view)
    answerJobs(job('converting'))
    act(() => view.result.current.cancel())
    expect(view.result.current.chip).toBeNull()
    await tick(5000)
    expect(request).not.toHaveBeenCalled()
    expect(onDone).not.toHaveBeenCalled()
  })

  it('a workspace change drops everything with no request', async () => {
    const { view, onDone } = mount()
    act(() => view.result.current.pick(bag()))
    await flush()
    act(() => useWorkspaceStore.setState({ project: { id: 'p2', name: 'Other' } }))
    await flush()
    expect(xhrs[0].aborted).toBe(true)
    expect(view.result.current.chip).toBeNull()
    act(() => xhrs[0].answer(202, { data: job('queued') }))
    await tick(5000)
    expect(request).not.toHaveBeenCalled()
    expect(onDone).not.toHaveBeenCalled()
    expect(view.result.current.chip).toBeNull()
  })

  it('a workspace change forgets the refusal shown', async () => {
    const { view } = mount()
    act(() => view.result.current.pick(bag('arm.db3', 0)))
    await flush()
    expect(view.result.current.error).toBe(BENCH_COPY.recording.refused.empty)
    act(() => useWorkspaceStore.setState({ project: { id: 'p2', name: 'Other' } }))
    await flush()
    expect(view.result.current.error).toBeNull()
  })
})
