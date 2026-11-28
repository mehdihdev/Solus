// SOLUSDEV-330 P6-23 (spec 1.15 "The topics read", decision 35): a converted run's topics are read
// once per run; a 404 means the run is not a converted recording and nothing is drawn; a failed
// read keeps the last good topics, marked stale; a refetch reads again. The header reads the file
// name the view's read answered, forgotten when the view goes.
import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../../lib/api/envelope.types'
import type { PendingConfirmation } from '../../../lib/api/solStream'
import { EMPTY_SESSION, useSolChatStore } from '../../sol/solChatStore'
import type { RunSummary } from '../runs/runsApi'
import { getRecordingTopics, type RecordingChannel, type RecordingTopics } from './recordingApi'
import {
  isConvertedRun,
  MAPPING_MAX_REREADS,
  MAPPING_REREAD_MS,
  useRecordingFileName,
  useRecordingTopics
} from './useRecordingTopics'

vi.mock('./recordingApi', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./recordingApi')>()),
  getRecordingTopics: vi.fn()
}))

const read = vi.mocked(getRecordingTopics)

function topics(extra: Partial<RecordingTopics> = {}): RecordingTopics {
  return {
    fileName: 'run_0412.db3',
    format: 'ros2_db3',
    durationMs: 372_000,
    rebased: false,
    channels: [],
    channelsCut: 0,
    namesRefused: 0,
    messagesLate: 0,
    stop: null,
    judged: 'done',
    unchecked: 0,
    robotHintName: null,
    robotHintOverlap: 0,
    candidates: {},
    ...extra
  }
}

const notConverted = (): ApiError => new ApiError(404, 'not_found', 'not a converted recording')

beforeEach(() => {
  read.mockReset()
})

describe('useRecordingTopics', () => {
  it('reads once per run and answers the topics', async () => {
    read.mockResolvedValue(topics())
    const { result, rerender } = renderHook(() => useRecordingTopics('p1', 'run-1'))
    await waitFor(() => expect(result.current.topics?.fileName).toBe('run_0412.db3'))
    rerender()
    rerender()
    expect(read).toHaveBeenCalledTimes(1)
    expect(read).toHaveBeenCalledWith('p1', 'run-1')
    expect(result.current.stale).toBe(false)
    expect(result.current.missing).toBe(false)
  })

  it('reads nothing without a run', () => {
    const { result } = renderHook(() => useRecordingTopics('p1', null))
    expect(read).not.toHaveBeenCalled()
    expect(result.current.topics).toBeNull()
  })

  it('a 404 means not a converted recording: no topics, nothing stale', async () => {
    read.mockRejectedValue(notConverted())
    const { result } = renderHook(() => useRecordingTopics('p1', 'run-1'))
    await waitFor(() => expect(result.current.missing).toBe(true))
    expect(result.current.topics).toBeNull()
    expect(result.current.stale).toBe(false)
  })

  it('a failed read keeps the last good topics, marked stale; a good one clears it', async () => {
    read.mockResolvedValueOnce(topics())
    const { result } = renderHook(() => useRecordingTopics('p1', 'run-1'))
    await waitFor(() => expect(result.current.topics).not.toBeNull())
    read.mockRejectedValueOnce(new ApiError(503, 'unavailable', 'down'))
    act(() => result.current.refetch())
    await waitFor(() => expect(result.current.stale).toBe(true))
    expect(result.current.topics?.fileName).toBe('run_0412.db3')
    read.mockResolvedValueOnce(topics({ fileName: 'again.db3' }))
    act(() => result.current.refetch())
    await waitFor(() => expect(result.current.topics?.fileName).toBe('again.db3'))
    expect(result.current.stale).toBe(false)
    expect(read).toHaveBeenCalledTimes(3)
  })

  it('a first read that fails draws nothing and is not stale', async () => {
    read.mockRejectedValue(new Error('offline'))
    const { result } = renderHook(() => useRecordingTopics('p1', 'run-1'))
    await waitFor(() => expect(read).toHaveBeenCalledTimes(1))
    await act(async () => {})
    expect(result.current.topics).toBeNull()
    expect(result.current.stale).toBe(false)
    expect(result.current.missing).toBe(false)
  })

  it('reads again for another run and drops the first run topics', async () => {
    read.mockResolvedValueOnce(topics())
    const { result, rerender } = renderHook(({ run }) => useRecordingTopics('p1', run), {
      initialProps: { run: 'run-1' }
    })
    await waitFor(() => expect(result.current.topics).not.toBeNull())
    read.mockReturnValueOnce(new Promise(() => {}))
    rerender({ run: 'run-2' })
    expect(result.current.topics).toBeNull()
    expect(read).toHaveBeenLastCalledWith('p1', 'run-2')
  })

  it('tells the header the file name while the view is mounted', async () => {
    read.mockResolvedValue(topics())
    const header = renderHook(() => useRecordingFileName('run-1'))
    expect(header.result.current).toBeNull()
    const view = renderHook(() => useRecordingTopics('p1', 'run-1'))
    await waitFor(() => expect(header.result.current).toBe('run_0412.db3'))
    view.unmount()
    expect(header.result.current).toBeNull()
  })
})

// Finding 9 (P6 review): approving SOL's [Map] card re-files the mapping as a background job, so
// the open recording reads its topics again when the card leaves the chat store: at once, then
// every 2 s, a bounded number of times, until the card's device reads mapped.
const DEVICE = '/joint_states/elbow'
const mapCard = (id: string, deviceId: string): PendingConfirmation => ({
  confirmationId: id,
  tool: 'bench.map_channel',
  summary: 'Add one name the part answers to',
  preview: [{ label: 'elbow', before: 'no part', after: `ros2 · ${deviceId}` }]
})
const seedCards = (confirmations: PendingConfirmation[]): void =>
  useSolChatStore.setState({
    sessions: {
      p1: {
        ...EMPTY_SESSION,
        conversationId: 'conv-1',
        items: [
          {
            id: 'm1',
            role: 'assistant',
            content: '',
            citations: [],
            trace: [],
            pending: false,
            error: null,
            confirmations
          }
        ]
      }
    }
  })
const joint = (partId: string | null): RecordingChannel => ({
  deviceId: DEVICE,
  topic: '/joint_states',
  type: 'sensor_msgs/msg/JointState',
  kind: 'scalar',
  count: 10,
  rateHz: 50,
  firstAt: null,
  lastAt: null,
  signals: ['position'],
  reason: null,
  partId
})
const unmapped = (): RecordingTopics => topics({ channels: [joint(null)] })
const mapped = (): RecordingTopics => topics({ channels: [joint('part-elbow')] })
const advance = (ms: number): Promise<void> =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
const withParkedCard = (): void => {
  beforeEach(() => {
    vi.useFakeTimers()
    seedCards([mapCard('c1', DEVICE)])
  })
  afterEach(() => {
    vi.useRealTimers()
    useSolChatStore.setState({ sessions: {} })
  })
}

describe('useRecordingTopics: a decided map card', () => {
  withParkedCard()

  it('reads again once the card is decided, until the device reads mapped, then stops', async () => {
    read.mockResolvedValueOnce(unmapped()).mockResolvedValueOnce(unmapped())
    read.mockResolvedValue(mapped())
    const { result } = renderHook(() => useRecordingTopics('p1', 'run-1'))
    await advance(0)
    await advance(10_000)
    expect(read).toHaveBeenCalledTimes(1)

    act(() => seedCards([]))
    await advance(0)
    expect(read).toHaveBeenCalledTimes(2)
    expect(result.current.topics?.channels[0].partId).toBeNull()
    await advance(MAPPING_REREAD_MS)
    expect(read).toHaveBeenCalledTimes(3)
    expect(result.current.topics?.channels[0].partId).toBe('part-elbow')
    await advance(60_000)
    expect(read).toHaveBeenCalledTimes(3)
  })

  it('reads again at most a bounded number of times, never faster than once a second', async () => {
    read.mockResolvedValue(unmapped())
    renderHook(() => useRecordingTopics('p1', 'run-1'))
    await advance(0)
    act(() => seedCards([]))
    await advance(0)
    expect(read).toHaveBeenCalledTimes(2)
    await advance(999)
    expect(read).toHaveBeenCalledTimes(2)
    for (let step = 0; step < MAPPING_MAX_REREADS * 3; step += 1) await advance(MAPPING_REREAD_MS)
    expect(read).toHaveBeenCalledTimes(1 + MAPPING_MAX_REREADS)
  })
})

describe('useRecordingTopics: a decided map card, failures and limits', () => {
  withParkedCard()

  it('a failed read again keeps the last topics, marked stale; the next one clears it', async () => {
    read.mockResolvedValueOnce(unmapped())
    read.mockRejectedValueOnce(new ApiError(503, 'unavailable', 'down'))
    read.mockResolvedValue(mapped())
    const { result } = renderHook(() => useRecordingTopics('p1', 'run-1'))
    await advance(0)
    act(() => seedCards([]))
    await advance(0)
    expect(result.current.stale).toBe(true)
    expect(result.current.topics?.channels[0].partId).toBeNull()
    await advance(MAPPING_REREAD_MS)
    expect(result.current.stale).toBe(false)
    expect(result.current.topics?.channels[0].partId).toBe('part-elbow')
  })

  it('reads nothing again for a card of a device this recording does not hold, nor after unmount', async () => {
    seedCards([mapCard('c1', DEVICE), mapCard('c2', '/other')])
    read.mockResolvedValue(unmapped())
    const { unmount } = renderHook(() => useRecordingTopics('p1', 'run-1'))
    await advance(0)
    act(() => seedCards([mapCard('c1', DEVICE)]))
    await advance(10_000)
    expect(read).toHaveBeenCalledTimes(1)

    act(() => seedCards([]))
    await advance(0)
    expect(read).toHaveBeenCalledTimes(2)
    unmount()
    await advance(60_000)
    expect(read).toHaveBeenCalledTimes(2)
  })
})

// Findings 1 and 9 of the P6 review, round 2: the trigger is a CARD leaving the store, and every
// such decision starts a fresh, bounded budget of re-reads for its device.
describe('useRecordingTopics: each decided card reads again', () => {
  withParkedCard()

  it('a card decided after an earlier decision spent its re-reads reads again until mapped', async () => {
    read.mockResolvedValue(unmapped())
    const { result } = renderHook(() => useRecordingTopics('p1', 'run-1'))
    await advance(0)
    act(() => seedCards([]))
    await advance(0)
    for (let step = 0; step < MAPPING_MAX_REREADS * 2; step += 1) await advance(MAPPING_REREAD_MS)
    expect(read).toHaveBeenCalledTimes(1 + MAPPING_MAX_REREADS)

    act(() => seedCards([mapCard('c3', DEVICE)]))
    await advance(10_000)
    expect(read).toHaveBeenCalledTimes(1 + MAPPING_MAX_REREADS)
    read.mockResolvedValueOnce(unmapped())
    read.mockResolvedValue(mapped())
    act(() => seedCards([]))
    await advance(0)
    expect(read).toHaveBeenCalledTimes(2 + MAPPING_MAX_REREADS)
    await advance(MAPPING_REREAD_MS)
    expect(read).toHaveBeenCalledTimes(3 + MAPPING_MAX_REREADS)
    expect(result.current.topics?.channels[0].partId).toBe('part-elbow')
    await advance(60_000)
    expect(read).toHaveBeenCalledTimes(3 + MAPPING_MAX_REREADS)
  })

  it('a second decision whose budget runs out stops after at most the bound again', async () => {
    read.mockResolvedValue(unmapped())
    renderHook(() => useRecordingTopics('p1', 'run-1'))
    await advance(0)
    act(() => seedCards([]))
    await advance(0)
    for (let step = 0; step < MAPPING_MAX_REREADS * 2; step += 1) await advance(MAPPING_REREAD_MS)
    act(() => seedCards([mapCard('c3', DEVICE)]))
    await advance(0)
    act(() => seedCards([]))
    await advance(0)
    for (let step = 0; step < MAPPING_MAX_REREADS * 2; step += 1) await advance(MAPPING_REREAD_MS)
    expect(read).toHaveBeenCalledTimes(1 + 2 * MAPPING_MAX_REREADS)
  })

  it('deciding one of two parked cards for a device reads again while the other stays parked', async () => {
    seedCards([mapCard('c1', DEVICE), mapCard('c2', DEVICE)])
    read.mockResolvedValueOnce(unmapped()).mockResolvedValueOnce(unmapped())
    read.mockResolvedValue(mapped())
    const { result } = renderHook(() => useRecordingTopics('p1', 'run-1'))
    await advance(0)
    expect(read).toHaveBeenCalledTimes(1)

    act(() => seedCards([mapCard('c1', DEVICE)]))
    await advance(0)
    expect(read).toHaveBeenCalledTimes(2)
    await advance(MAPPING_REREAD_MS)
    expect(read).toHaveBeenCalledTimes(3)
    expect(result.current.topics?.channels[0].partId).toBe('part-elbow')
  })
})

describe('isConvertedRun', () => {
  const run = (subject: RunSummary['subject']): RunSummary => ({
    id: 'run-1',
    robot_id: null,
    session_id: null,
    name: 'n',
    origin: 'recorded',
    status: 'completed',
    started_at: '2026-11-19T14:05:00.000Z',
    ended_at: null,
    packet_count: 0,
    drop_count: 0,
    artifact_id: null,
    subject
  })

  it('is a run whose subject source is recording', () => {
    const recording = { kind: 'recording' as const, root_id: null, part_ids: [] }
    expect(isConvertedRun(run({ ...recording, source: 'recording' }))).toBe(true)
    expect(isConvertedRun(run({ ...recording, source: 'live' }))).toBe(false)
    expect(isConvertedRun(run(null))).toBe(false)
    expect(isConvertedRun(run(undefined))).toBe(false)
    expect(isConvertedRun(null)).toBe(false)
  })
})
