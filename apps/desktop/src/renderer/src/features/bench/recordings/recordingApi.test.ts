// SOLUSDEV-330 P6-21: the desktop's recording client (spec 1.5, 1.15, 1.19). The upload goes
// through an injected XHR (progress, abort), the job and topics reads through the typed client;
// both decoders are strict: an unknown key or word refuses the whole answer.
import { describe, expect, it, vi, type Mock } from 'vitest'
import type { ApiClient } from '../../../lib/api/client'
import { ApiError } from '../../../lib/api/envelope.types'
import {
  RECORDING_ACCEPT,
  RECORDING_MAX_BYTES,
  RecordingFileRefused,
  decodeImportJob,
  decodeRecordingTopics,
  getImportJob,
  getRecordingTopics,
  uploadRecording,
  type RecordingUploadTransport
} from './recordingApi'

const IMPORT = '0b8f3c1e-2d4a-4e5f-9a6b-7c8d9e0f1a2b'
const RUN = '1c9e4d2f-3e5b-4f6a-8b7c-9d0e1f2a3b4c'
const PART = '2d0f5e3a-4f6c-4a7b-9c8d-0e1f2a3b4c5d'

const JOB = {
  import_id: IMPORT,
  state: 'queued',
  name: 'arm run #1.mcap',
  format: 'mcap',
  bytes: 2048,
  run_id: null,
  reason: null,
  limit: null,
  created_at: '2026-11-22T10:00:00Z',
  updated_at: '2026-11-22T10:00:01.250000+00:00'
}

const DECODED_JOB = {
  importId: IMPORT,
  state: 'queued',
  name: 'arm run #1.mcap',
  format: 'mcap',
  bytes: 2048,
  runId: null,
  reason: null,
  limit: null,
  createdAt: '2026-11-22T10:00:00Z',
  updatedAt: '2026-11-22T10:00:01.250000+00:00'
}

/** `RecordingTopicsOut` (spec 1.15) as the server answers it. */
const TOPICS = {
  file_name: 'arm.db3',
  format: 'ros2_db3',
  duration_ms: 12_000,
  rebased: false,
  channels: [
    {
      device_id: '/camera/image_raw',
      topic: '/camera/image_raw',
      type: 'sensor_msgs/msg/Image',
      kind: 'camera',
      count: 120,
      rate_hz: 10,
      first_at: '2026-11-22T10:00:00Z',
      last_at: '2026-11-22T10:00:12Z',
      signals: [],
      reason: null,
      part_id: PART
    },
    {
      device_id: '/joint_states/elbow',
      topic: '/joint_states',
      type: 'sensor_msgs/msg/JointState',
      kind: 'scalar',
      count: 600,
      rate_hz: 50.5,
      first_at: '2026-11-22T10:00:00Z',
      last_at: '2026-11-22T10:00:12Z',
      signals: ['position', 'velocity', 'effort'],
      reason: null,
      part_id: null
    },
    {
      device_id: '/rosout',
      topic: '/rosout',
      type: 'rcl_interfaces/msg/Log',
      kind: 'raw',
      count: 1,
      rate_hz: null,
      first_at: '2026-11-22T10:00:03Z',
      last_at: '2026-11-22T10:00:03Z',
      signals: [],
      reason: 'not_numeric',
      part_id: null
    }
  ],
  channels_cut: 0,
  names_refused: 1,
  messages_late: 2,
  stop: null,
  judged: 'done',
  unchecked: 2,
  robot_hint_name: 'Rover',
  robot_hint_overlap: 3,
  candidates: { '/joint_states/elbow': ['Elbow servo', 'Wrist servo'] }
}

const STATES = ['queued', 'converting', 'filing', 'judging', 'done'] as const
const REASONS = [
  'not_a_recording',
  'too_large',
  'short_body',
  'unreadable',
  'unsupported',
  'limit_exceeded',
  'timed_out',
  'converter_failed',
  'project_cap',
  'interrupted',
  'filing_failed'
] as const

type Listener = ((event: ProgressEvent) => void) | null

/** The parts of an XMLHttpRequest the upload uses, recorded. */
class FakeXhr {
  method = ''
  url = ''
  headers: Record<string, string> = {}
  body: unknown = undefined
  sent = false
  aborted = false
  status = 0
  responseText = ''
  upload: { onprogress: Listener } = { onprogress: null }
  onload: (() => void) | null = null
  onerror: (() => void) | null = null
  onabort: (() => void) | null = null
  open(method: string, url: string): void {
    this.method = method
    this.url = url
  }
  setRequestHeader(name: string, value: string): void {
    this.headers = { ...this.headers, [name]: value }
  }
  send(body: unknown): void {
    this.body = body
    this.sent = true
  }
  abort(): void {
    this.aborted = true
    this.onabort?.()
  }
  answer(status: number, body: unknown): void {
    this.status = status
    this.responseText = JSON.stringify(body)
    this.onload?.()
  }
  progress(loaded: number, total: number): void {
    this.upload.onprogress?.({ loaded, total, lengthComputable: true } as ProgressEvent)
  }
}

interface TransportRig {
  createXhr: Mock<() => XMLHttpRequest>
  transport: RecordingUploadTransport
}

function transportWith(xhr: FakeXhr, signal?: AbortSignal): TransportRig {
  const createXhr = vi.fn(() => xhr as unknown as XMLHttpRequest)
  return {
    createXhr,
    transport: {
      createXhr,
      getToken: async () => 'tok',
      baseUrl: 'http://api.test/api/v1/',
      signal
    }
  }
}

const fileOf = (name: string, size: number): File => ({ name, size }) as unknown as File

describe('uploadRecording: the request', () => {
  it('sends the file as the body with octet-stream, the bearer and the name encoded', async () => {
    const xhr = new FakeXhr()
    const { transport } = transportWith(xhr)
    const file = new File([new Uint8Array(2048)], 'arm run #1.mcap')
    const pending = uploadRecording('p 1', file, () => undefined, transport)
    await vi.waitFor(() => expect(xhr.sent).toBe(true))
    expect(xhr.method).toBe('POST')
    expect(xhr.url).toBe(
      'http://api.test/api/v1/projects/p%201/bench/recordings?name=arm%20run%20%231.mcap'
    )
    expect(xhr.headers['Content-Type']).toBe('application/octet-stream')
    expect(xhr.headers.Authorization).toBe('Bearer tok')
    expect(xhr.body).toBe(file)
    xhr.answer(202, { data: JOB })
    await expect(pending).resolves.toEqual(DECODED_JOB)
  })

  it('reports the upload progress to onProgress', async () => {
    const xhr = new FakeXhr()
    const onProgress = vi.fn()
    const pending = uploadRecording(
      'p1',
      fileOf('a.db3', 2048),
      onProgress,
      transportWith(xhr).transport
    )
    await vi.waitFor(() => expect(xhr.sent).toBe(true))
    xhr.progress(512, 2048)
    xhr.progress(2048, 2048)
    expect(onProgress.mock.calls).toEqual([
      [512, 2048],
      [2048, 2048]
    ])
    xhr.answer(202, { data: { ...JOB, format: 'ros2_db3' } })
    await expect(pending).resolves.toMatchObject({ format: 'ros2_db3' })
  })

  it('sends no bearer when there is no token', async () => {
    const xhr = new FakeXhr()
    const transport = { ...transportWith(xhr).transport, getToken: async () => null }
    const pending = uploadRecording('p1', fileOf('a.mcap', 64), () => undefined, transport)
    await vi.waitFor(() => expect(xhr.sent).toBe(true))
    expect(Object.keys(xhr.headers)).not.toContain('Authorization')
    xhr.answer(202, { data: JOB })
    await pending
  })
})

describe('uploadRecording: abort and refusals', () => {
  it('rejects and aborts the XHR when the signal aborts', async () => {
    const xhr = new FakeXhr()
    const controller = new AbortController()
    const pending = uploadRecording(
      'p1',
      fileOf('a.mcap', 4096),
      () => undefined,
      transportWith(xhr, controller.signal).transport
    )
    await vi.waitFor(() => expect(xhr.sent).toBe(true))
    controller.abort()
    await expect(pending).rejects.toMatchObject({ name: 'AbortError' })
    expect(xhr.aborted).toBe(true)
  })

  it('sends nothing when the signal aborted before the request was made', async () => {
    const xhr = new FakeXhr()
    const controller = new AbortController()
    controller.abort()
    const { transport, createXhr } = transportWith(xhr, controller.signal)
    await expect(
      uploadRecording('p1', fileOf('a.mcap', 4096), () => undefined, transport)
    ).rejects.toMatchObject({ name: 'AbortError' })
    expect(createXhr).not.toHaveBeenCalled()
  })

  it("rejects a refusal with the envelope's code and message", async () => {
    const xhr = new FakeXhr()
    const pending = uploadRecording(
      'p1',
      fileOf('a.mcap', 4096),
      () => undefined,
      transportWith(xhr).transport
    )
    await vi.waitFor(() => expect(xhr.sent).toBe(true))
    xhr.answer(409, {
      error: { code: 'import_in_flight', message: 'One recording is already being opened.' }
    })
    const error = await pending.catch((caught: unknown) => caught)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({
      status: 409,
      code: 'import_in_flight',
      message: 'One recording is already being opened.'
    })
  })

  it('rejects a network failure and an accepted answer it cannot decode', async () => {
    const xhr = new FakeXhr()
    const failed = uploadRecording('p1', fileOf('a.mcap', 64), () => undefined, {
      ...transportWith(xhr).transport
    })
    await vi.waitFor(() => expect(xhr.sent).toBe(true))
    xhr.onerror?.()
    await expect(failed).rejects.toMatchObject({ code: 'network_error' })
    const other = new FakeXhr()
    const odd = uploadRecording(
      'p1',
      fileOf('a.mcap', 64),
      () => undefined,
      transportWith(other).transport
    )
    await vi.waitFor(() => expect(other.sent).toBe(true))
    other.answer(202, { data: { ...JOB, state: 'paused' } })
    await expect(odd).rejects.toThrow()
  })
})

describe('uploadRecording: what the client refuses before sending', () => {
  it('refuses an empty file, one past 512 MiB and a .bag before any request', async () => {
    const xhr = new FakeXhr()
    const { transport, createXhr } = transportWith(xhr)
    const cases: Array<[File, string]> = [
      [fileOf('a.mcap', 0), 'empty'],
      [fileOf('a.mcap', RECORDING_MAX_BYTES + 1), 'tooLarge'],
      [fileOf('a.bag', 4096), 'notABag'],
      [fileOf('mcap', 4096), 'notABag']
    ]
    for (const [file, reason] of cases) {
      const error = await uploadRecording('p1', file, () => undefined, transport).catch(
        (caught: unknown) => caught
      )
      expect(error).toBeInstanceOf(RecordingFileRefused)
      expect(error).toMatchObject({ reason })
    }
    expect(createXhr).not.toHaveBeenCalled()
  })

  it('takes the extensions in any case, and a file of exactly 512 MiB', async () => {
    for (const file of [fileOf('A.MCAP', 64), fileOf('b.Db3', RECORDING_MAX_BYTES)]) {
      const xhr = new FakeXhr()
      const pending = uploadRecording('p1', file, () => undefined, transportWith(xhr).transport)
      await vi.waitFor(() => expect(xhr.sent).toBe(true))
      xhr.answer(202, { data: JOB })
      await expect(pending).resolves.toMatchObject({ importId: IMPORT })
    }
  })

  it('states what the picker accepts and the largest file', () => {
    expect(RECORDING_ACCEPT).toBe('.mcap,.db3')
    expect(RECORDING_MAX_BYTES).toBe(512 * 1024 * 1024)
  })
})

describe('decodeImportJob', () => {
  it('takes each state, and failed with each reason', () => {
    for (const state of STATES) expect(decodeImportJob({ ...JOB, state }).state).toBe(state)
    for (const reason of REASONS) {
      const limit = reason === 'limit_exceeded' ? 'chunks' : null
      const job = decodeImportJob({ ...JOB, state: 'failed', reason, limit, run_id: RUN })
      expect(job).toMatchObject({ state: 'failed', reason, limit, runId: RUN })
    }
  })

  it('refuses an unknown key, state, reason or limit', () => {
    expect(() => decodeImportJob({ ...JOB, extra: 1 })).toThrow()
    expect(() => decodeImportJob({ ...JOB, state: 'paused' })).toThrow()
    expect(() => decodeImportJob({ ...JOB, state: 'failed', reason: 'gone' })).toThrow()
    expect(() =>
      decodeImportJob({ ...JOB, state: 'failed', reason: 'limit_exceeded', limit: 'moons' })
    ).toThrow()
    expect(() => decodeImportJob({ ...JOB, format: 'bag' })).toThrow()
    expect(() => decodeImportJob(null)).toThrow()
  })

  it('refuses a reason without failed, failed without a reason, and a stray limit', () => {
    expect(() => decodeImportJob({ ...JOB, reason: 'unreadable' })).toThrow()
    expect(() => decodeImportJob({ ...JOB, state: 'failed' })).toThrow()
    expect(() =>
      decodeImportJob({ ...JOB, state: 'failed', reason: 'unreadable', limit: 'chunks' })
    ).toThrow()
  })
})

describe('decodeRecordingTopics', () => {
  it("takes the server's shape", () => {
    const topics = decodeRecordingTopics(TOPICS)
    expect(topics).toMatchObject({
      fileName: 'arm.db3',
      format: 'ros2_db3',
      durationMs: 12_000,
      rebased: false,
      channelsCut: 0,
      namesRefused: 1,
      messagesLate: 2,
      stop: null,
      judged: 'done',
      unchecked: 2,
      robotHintName: 'Rover',
      robotHintOverlap: 3,
      candidates: { '/joint_states/elbow': ['Elbow servo', 'Wrist servo'] }
    })
    expect(topics.channels.map((c) => c.deviceId)).toEqual([
      '/camera/image_raw',
      '/joint_states/elbow',
      '/rosout'
    ])
    expect(topics.channels[1]).toEqual({
      deviceId: '/joint_states/elbow',
      topic: '/joint_states',
      type: 'sensor_msgs/msg/JointState',
      kind: 'scalar',
      count: 600,
      rateHz: 50.5,
      firstAt: '2026-11-22T10:00:00Z',
      lastAt: '2026-11-22T10:00:12Z',
      signals: ['position', 'velocity', 'effort'],
      reason: null,
      partId: null
    })
    expect(topics.channels[0]?.partId).toBe(PART)
    expect(topics.channels[2]).toMatchObject({ kind: 'raw', reason: 'not_numeric', rateHz: null })
  })

  it('refuses 257 channels, a fourth candidate and a kind outside the four', () => {
    const channel = TOPICS.channels[2]
    const many = Array.from({ length: 257 }, (_, i) => ({ ...channel, device_id: `/c${i}` }))
    expect(() => decodeRecordingTopics({ ...TOPICS, channels: many })).toThrow()
    expect(() => decodeRecordingTopics({ ...TOPICS, channels: many.slice(0, 256) })).not.toThrow()
    expect(() =>
      decodeRecordingTopics({ ...TOPICS, candidates: { '/rosout': ['a', 'b', 'c', 'd'] } })
    ).toThrow()
    const video = { ...TOPICS.channels[0], kind: 'video' }
    expect(() => decodeRecordingTopics({ ...TOPICS, channels: [video] })).toThrow()
  })

  it('refuses an unknown key, a repeated device, a raw channel with no reason and a bad name', () => {
    const [camera, , raw] = TOPICS.channels
    expect(() => decodeRecordingTopics({ ...TOPICS, extra: true })).toThrow()
    expect(() =>
      decodeRecordingTopics({ ...TOPICS, channels: [{ ...camera, extra: 1 }] })
    ).toThrow()
    expect(() => decodeRecordingTopics({ ...TOPICS, channels: [camera, camera] })).toThrow()
    expect(() =>
      decodeRecordingTopics({ ...TOPICS, channels: [{ ...raw, reason: null }] })
    ).toThrow()
    expect(() =>
      decodeRecordingTopics({ ...TOPICS, channels: [{ ...camera, reason: 'empty' }] })
    ).toThrow()
    expect(() =>
      decodeRecordingTopics({ ...TOPICS, channels: [{ ...camera, device_id: '<img src=x>' }] })
    ).toThrow()
    expect(() => decodeRecordingTopics({ ...TOPICS, stop: 'tired' })).toThrow()
    expect(() => decodeRecordingTopics({ ...TOPICS, judged: 'maybe' })).toThrow()
  })
})

describe('the reads', () => {
  const clientAnswering = (
    data: unknown
  ): { request: Mock<() => Promise<unknown>>; client: ApiClient } => {
    const request = vi.fn(async () => data)
    return { request, client: { request, requestPage: vi.fn() } as unknown as ApiClient }
  }

  it('reads a job by its project and id, decoded', async () => {
    const { request, client } = clientAnswering({ ...JOB, state: 'converting' })
    await expect(getImportJob('p 1', IMPORT, client)).resolves.toMatchObject({
      state: 'converting'
    })
    expect(request).toHaveBeenCalledWith(`/projects/p%201/bench/recordings/${IMPORT}`)
  })

  it("reads a run's topics, decoded, and refuses a bad answer", async () => {
    const { request, client } = clientAnswering(TOPICS)
    await expect(getRecordingTopics('p1', RUN, client)).resolves.toMatchObject({
      fileName: 'arm.db3'
    })
    expect(request).toHaveBeenCalledWith(`/projects/p1/bench/runs/${RUN}/topics`)
    const bad = clientAnswering({ ...TOPICS, format: 'zip' })
    await expect(getRecordingTopics('p1', RUN, bad.client)).rejects.toThrow()
  })
})
