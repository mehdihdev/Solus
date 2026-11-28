// SOLUSDEV-330 P5B-08 (spec 1.5, decision 32): the shell's camera host. The bench feeds it while
// shown; leaving the page keeps only the cameras whose own session records, each until a read of
// the session list shows the recording stopped. Over the real stream hook with a fake camera and
// a fake sender, and an injected read of the session list.
import { act, render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../../lib/api/envelope.types'
import type { BenchSession } from '../../../lib/api/resources'
import { useAuthStore } from '../../../store/authStore'
import { useWorkspaceStore } from '../../../store/workspaceStore'
import { workspaceSessionGeneration } from '../../graph/workspaceSession'
import { BenchRealtimeContext, type BenchRealtimeData } from '../BenchRealtime'
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchPart, PartView } from '../benchScreen.types'
import { benchSampleRing } from '../data/benchSampleRing'
import { ACTIVE_SESSIONS_POLL_MS } from '../useActiveBenchSessions'
import { CameraWindow, type CameraWindowProps } from '../windows/CameraWindow'
import { useCameraHostStore, type CameraHostFeed } from './cameraHostStore'
import { pickKey, useCameraPickStore } from './cameraPicks'
import type { CameraSource, VideoFrameLike } from './cameraSource'
import { useCameraStreamStore } from './cameraStreamStore'
import { AWAY_RECORD_OFF_TURN_MS } from './awayRecordingWatch'
import type { MediaSenderState } from './mediaSender'
import { useCameraOnAwayTitle } from './cameraAwayTitle'
import { ShellCameraHost } from './ShellCameraHost'
import {
  useCameraStream,
  type CameraDeps,
  type CameraStreamInput,
  type MediaSenderLike
} from './useCameraStream'

const PROJECT = 'p1'
const EMAIL = 'a@example.test'
const CAM_A = '00000000-0000-4000-8000-0000000000d1'
const CAM_B = '00000000-0000-4000-8000-0000000000d2'
const S1 = '00000000-0000-4000-8000-000000000201'
const { camera } = BENCH_COPY

const schView = (id: string, name: string): PartView => ({
  entity_id: id,
  name,
  model: null,
  root_id: id,
  robot_id: null,
  robot_name: null,
  robot_in_graph: null,
  in_graph: true,
  plain: false,
  device_keys: [`usb:${name}`],
  channels: [
    {
      name: 'frame',
      unit: null,
      display: 'video',
      range: null,
      role: null,
      declared: true,
      live: false
    }
  ],
  limits: [],
  bands: [],
  status: { kind: 'connected', at: null, session_id: null },
  subassembly: null,
  cad_node_id: null,
  truncated: false
})
const schPart = (id: string, name: string): BenchPart => ({
  partId: id,
  itemId: id,
  addedAt: 1,
  view: schView(id, name),
  kind: 'camera'
})
const FRONT = schPart(CAM_A, 'front_cam')
const REAR = schPart(CAM_B, 'rear_cam')
const DEVICE = { [CAM_A]: 'cam-front', [CAM_B]: 'cam-rear' }

const realtime: BenchRealtimeData = {
  project: PROJECT,
  ready: true,
  blocked: false,
  clock: 0,
  devices: [],
  receivedAt: 0,
  focused: null,
  events: [],
  eventsFailed: false
}

/** This computer's fake cameras and senders: what opened, stopped and closed, per device. */
interface SchCapture {
  deps: CameraDeps
  opened: string[]
  stopped: string[]
  tracks: Record<string, EventTarget>
  /** `emit` moves the sender's state, as its socket's messages would. */
  senders: {
    sessionId: string
    close: ReturnType<typeof vi.fn>
    emit: (state: MediaSenderState) => void
  }[]
}

const schFrame = (timestamp: number): VideoFrameLike =>
  ({
    timestamp,
    format: 'I420',
    codedWidth: 640,
    codedHeight: 360,
    visibleRect: null,
    allocationSize: () => 0,
    copyTo: async () => [],
    close: () => undefined
  }) as unknown as VideoFrameLike

/** One frame, then frames until stopped; the track's `ended` event is the capture ending. */
function schSource(deviceId: string, capture: SchCapture): CameraSource {
  let end = (): void => undefined
  const ended = new Promise<void>((resolve) => (end = resolve))
  const track = new EventTarget()
  capture.tracks[deviceId] = track
  return {
    stream: { id: deviceId, getVideoTracks: () => [] } as unknown as MediaStream,
    track: track as unknown as MediaStreamTrack,
    settings: () => ({ width: 640, height: 360, fps: 15 }),
    frames: async function* () {
      yield schFrame(1_000)
      await ended
    },
    stop: () => {
      capture.stopped.push(deviceId)
      end()
    }
  }
}

const SCH_OPEN: MediaSenderState = {
  phase: 'open',
  streamId: 'stream-1',
  deviceId: 'device-1',
  recording: false,
  closeCode: null,
  attempt: 0
}

function schCapture(): SchCapture {
  const capture: SchCapture = {
    deps: undefined as unknown as CameraDeps,
    opened: [],
    stopped: [],
    tracks: {},
    senders: []
  }
  capture.deps = {
    openSource: async (deviceId) => {
      capture.opened.push(deviceId)
      return schSource(deviceId, capture)
    },
    makeSender: (sessionId): MediaSenderLike => {
      const close = vi.fn()
      let listener: (state: MediaSenderState) => void = () => undefined
      capture.senders.push({ sessionId, close, emit: (state) => listener(state) })
      return {
        state: SCH_OPEN,
        start: vi.fn(),
        onState: (next) => {
          listener = next
          return () => (listener = () => undefined)
        },
        sendPackets: vi.fn(),
        sendUnit: vi.fn(),
        close,
        renew: vi.fn()
      }
    },
    encoder: {
      makeEncoder: () => {
        throw new Error('no encoder in this test')
      }
    },
    thumbnail: async () => new Uint8ClampedArray(64 * 36 * 4),
    luma: async () => null,
    now: () => 1
  }
  return capture
}

let capture: SchCapture
const useSchStream = (input: CameraStreamInput): ReturnType<typeof useCameraStream> =>
  useCameraStream({ ...input, deps: capture.deps })
const read = vi.fn<(projectId: string) => Promise<BenchSession[]>>()

const schSession = (recording: boolean): BenchSession => ({
  id: S1,
  mode: 'real',
  provider: 'local_media',
  status: 'active',
  link: 'streaming',
  label: 'cameras',
  created_at: '2026-11-22T09:00:00Z',
  ended_at: null,
  device: null,
  device_ids: [],
  counts: { ingested: 0, unresolved: 0 },
  last_summary: null,
  mine: true,
  recording: recording
    ? { run_id: '00000000-0000-4000-8000-000000000900', started_at: '2026-11-22T10:00:00Z' }
    : null
})

function schFeed(change: Partial<CameraHostFeed> = {}): CameraHostFeed {
  return {
    generation: workspaceSessionGeneration(),
    projectId: PROJECT,
    email: EMAIL,
    parts: [FRONT],
    cameraSessions: new Map([
      [CAM_A, S1],
      [CAM_B, S1]
    ]),
    sessionsRead: true,
    recordingSessions: new Set([S1]),
    benchRecording: false,
    ...change
  }
}

const windowProps = (part: BenchPart): CameraWindowProps => ({
  part,
  span: 2,
  check: undefined,
  link: null,
  findings: [],
  pick: undefined,
  onPick: vi.fn(),
  mountedAt: 0,
  projectId: PROJECT,
  deps: { listCameras: async () => [{ deviceId: 'cam-front', label: 'USB camera' }] }
})

/** The rail's words for the cameras on off the page, as the shell reads them. */
function SchMark(): ReactNode {
  return <span data-testid="sch-mark">{useCameraOnAwayTitle() ?? 'none'}</span>
}

/** The shell's host, the mark, and the bench's window for the front camera when `shown`. */
const schTree = (shown: boolean): ReactNode => (
  <BenchRealtimeContext.Provider value={realtime}>
    <ShellCameraHost useStream={useSchStream} read={read} />
    <SchMark />
    {shown && <CameraWindow {...windowProps(FRONT)} />}
  </BenchRealtimeContext.Provider>
)

const settle = (): Promise<void> =>
  act(async () => {
    for (let tick = 0; tick < 8; tick += 1) await Promise.resolve()
  })

const schMark = (): string | null => screen.getByTestId('sch-mark').textContent

/** The bench is shown with this feed; its captures open. */
async function schOnPage(feed: CameraHostFeed): Promise<ReturnType<typeof render>> {
  for (const part of feed.parts) {
    const deviceId = DEVICE[part.partId]
    const key = pickKey(EMAIL, PROJECT, part.partId)
    useCameraPickStore.getState().setPick(key, { deviceId, label: 'USB camera' })
  }
  const view = render(schTree(true))
  act(() => useCameraHostStore.getState().feedFromBench(feed))
  await settle()
  return view
}

/** The person leaves the Live Bench page. */
async function schLeave(view: ReturnType<typeof render>): Promise<void> {
  view.rerender(schTree(false))
  act(() => useCameraHostStore.getState().leaveBench())
  await settle()
}

const schEnd = async (deviceId: string): Promise<void> => {
  act(() => void capture.tracks[deviceId].dispatchEvent(new Event('ended')))
  await settle()
}

beforeEach(() => {
  capture = schCapture()
  localStorage.clear()
  read.mockReset().mockResolvedValue([schSession(true)])
  useWorkspaceStore.getState().reset()
  useCameraPickStore.setState({ picks: {} })
  useCameraStreamStore.setState({ entries: {} })
  useCameraHostStore.getState().reset()
  benchSampleRing.reset()
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('ShellCameraHost: leaving the page', () => {
  it('runs nothing with no feed', async () => {
    render(schTree(false))
    await settle()
    expect(capture.opened).toEqual([])
    expect(read).not.toHaveBeenCalled()
  })

  it('keeps a recording camera running, and shows the same stream on return', async () => {
    const view = await schOnPage(schFeed())
    expect(capture.opened).toEqual(['cam-front'])
    await schLeave(view)
    expect(capture.stopped).toEqual([])
    expect(capture.senders[0].close).not.toHaveBeenCalled()
    expect(schMark()).toBe(camera.onAway(1))

    view.rerender(schTree(true))
    act(() => useCameraHostStore.getState().feedFromBench(schFeed()))
    await settle()
    expect(capture.opened).toEqual(['cam-front'])
    expect(document.querySelector('video')?.srcObject).toMatchObject({ id: 'cam-front' })
    expect(schMark()).toBe('none')
  })

  it('stops every camera when nothing records (closed as a stop, 1000)', async () => {
    const view = await schOnPage(schFeed({ recordingSessions: new Set() }))
    await schLeave(view)
    expect(capture.stopped).toEqual(['cam-front'])
    expect(capture.senders[0].close).toHaveBeenCalledWith('stopped')
    expect(useCameraStreamStore.getState().entries).toEqual({})
    expect(read).not.toHaveBeenCalled()
    expect(schMark()).toBe('none')
  })
})

describe('ShellCameraHost: off the page', () => {
  it('Stop recording, then leaving at once: the first read rests the camera as a stop', async () => {
    read.mockResolvedValue([schSession(false)])
    const view = await schOnPage(schFeed())
    await schLeave(view)
    expect(read).toHaveBeenCalledWith(PROJECT, { signal: expect.any(AbortSignal) })
    expect(capture.stopped).toEqual(['cam-front'])
    expect(capture.senders[0].close).toHaveBeenCalledTimes(1)
    expect(capture.senders[0].close).toHaveBeenCalledWith('stopped')
    expect(schMark()).toBe('none')
  })

  it('a recording that stops while away: the next good read stops the camera', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const view = await schOnPage(schFeed())
    await schLeave(view)
    expect(capture.stopped).toEqual([])
    read.mockResolvedValue([schSession(false)])
    await act(() => vi.advanceTimersByTimeAsync(ACTIVE_SESSIONS_POLL_MS + 10))
    await settle()
    expect(capture.stopped).toEqual(['cam-front'])
    expect(capture.senders[0].close).toHaveBeenCalledWith('stopped')
  })

  it('a failed read while away stops nothing', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    read.mockRejectedValue(new Error('the sessions read timed out'))
    const view = await schOnPage(schFeed())
    // Its socket says record on: an open socket that never does is released at 10 s (R4.3).
    act(() => capture.senders[0].emit({ ...SCH_OPEN, recording: true }))
    await schLeave(view)
    await act(() => vi.advanceTimersByTimeAsync(2 * ACTIVE_SESSIONS_POLL_MS + 10))
    await settle()
    expect(read.mock.calls.length).toBeGreaterThanOrEqual(3)
    expect(capture.stopped).toEqual([])
    expect(capture.senders[0].close).not.toHaveBeenCalled()
    expect(schMark()).toBe(camera.onAway(1))
  })

  it('a capture that ends while away stays inert: the mark goes, its window says so on return', async () => {
    const view = await schOnPage(schFeed())
    await schLeave(view)
    await schEnd('cam-front')
    expect(capture.senders[0].close).toHaveBeenCalledWith('capture_ended')
    expect(useCameraHostStore.getState().kept.has(CAM_A)).toBe(true)
    expect(schMark()).toBe('none')

    view.rerender(schTree(true))
    act(() => useCameraHostStore.getState().feedFromBench(schFeed()))
    await settle()
    expect(screen.getByText(camera.ended)).toBeInTheDocument()
    expect(capture.opened).toEqual(['cam-front'])
  })

  it('two cameras of one robot: one ending releases neither the other nor the mark', async () => {
    const view = await schOnPage(schFeed({ parts: [FRONT, REAR] }))
    await schLeave(view)
    expect(schMark()).toBe(camera.onAway(2))
    await schEnd('cam-front')
    expect(capture.stopped).toEqual(['cam-front'])
    expect(useCameraHostStore.getState().kept.size).toBe(2)
    expect(schMark()).toBe(camera.onAway(1))
  })
})

// Round 1, R2 rulings 2 and 4: a kept camera is released off the page by its own socket's
// `record off` (after `record on`) and by a refusal for good of the away read; the rail's mark
// follows the kept set after every release.
describe('ShellCameraHost: releases off the page, and the mark', () => {
  const recordOn = { ...SCH_OPEN, recording: true }

  it("its own socket's lasting record off releases that camera only, and the mark counts one", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const view = await schOnPage(schFeed({ parts: [FRONT, REAR] }))
    act(() => capture.senders.forEach((sender) => sender.emit(recordOn)))
    await schLeave(view)
    expect(schMark()).toBe(camera.onAway(2))

    act(() => capture.senders[0].emit(SCH_OPEN))
    await act(() => vi.advanceTimersByTimeAsync(AWAY_RECORD_OFF_TURN_MS))
    await settle()

    expect(capture.stopped).toHaveLength(1)
    expect(capture.senders[0].close).toHaveBeenCalledWith('stopped')
    expect(capture.senders[1].close).not.toHaveBeenCalled()
    expect(useCameraHostStore.getState().kept.size).toBe(1)
    expect(schMark()).toBe(camera.onAway(1))
  })

  it('a reconnect (record dropped with the socket) releases nothing', async () => {
    const view = await schOnPage(schFeed())
    act(() => capture.senders[0].emit(recordOn))
    await schLeave(view)

    act(() => capture.senders[0].emit({ ...SCH_OPEN, phase: 'reconnecting', streamId: null }))
    await settle()

    expect(capture.stopped).toEqual([])
    expect(schMark()).toBe(camera.onAway(1))
  })

  // Round 2, R4 ruling 6 (D16): not the person's act and not the recording's end, so a fault.
  it.each([401, 403, 404])(
    'a %i of the away read releases every camera, closed as a capture that ended; the mark goes',
    async (status) => {
      read.mockRejectedValue(new ApiError(status, 'refused', 'refused'))
      const view = await schOnPage(schFeed({ parts: [FRONT, REAR] }))
      await schLeave(view)

      expect([...capture.stopped].sort()).toEqual(['cam-front', 'cam-rear'])
      expect(capture.senders.map((sender) => sender.close.mock.calls)).toEqual([
        [['capture_ended']],
        [['capture_ended']]
      ])
      expect(useCameraHostStore.getState().kept.size).toBe(0)
      expect(schMark()).toBe('none')
    }
  )
})

// Round 1, R2 ruling 3: the host's own boundary is keyed by the feed's generation.
describe('ShellCameraHost: a render error in the host', () => {
  it('draws nothing, and a feed of a new generation starts clean', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined)
    const broken = { ...FRONT }
    Object.defineProperty(broken, 'kind', {
      get: () => {
        throw new Error('a malformed part')
      }
    })
    render(schTree(false))
    act(() => useCameraHostStore.getState().feedFromBench(schFeed({ parts: [broken] })))
    await settle()
    expect(capture.opened).toEqual([])

    act(() => useWorkspaceStore.setState({ project: { id: 'p2', name: 'Strider' } }))
    const key = pickKey(EMAIL, 'p2', CAM_A)
    useCameraPickStore.getState().setPick(key, { deviceId: 'cam-front', label: 'USB camera' })
    act(() => useCameraHostStore.getState().feedFromBench(schFeed({ projectId: 'p2' })))
    await settle()

    expect(capture.opened).toEqual(['cam-front'])
  })
})

// Round 2, R4 rulings 1, 2 and 4: over the real stream hook and runner.
describe('ShellCameraHost: what its own stream says, on the page and off it', () => {
  const recordOn = { ...SCH_OPEN, recording: true }
  const pass = async (ms: number): Promise<void> => {
    await act(() => vi.advanceTimersByTimeAsync(ms))
  }

  it('a direct turn away (record off, record on 300 ms later) releases nothing', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const view = await schOnPage(schFeed())
    act(() => capture.senders[0].emit(recordOn))
    await schLeave(view)

    act(() => capture.senders[0].emit(SCH_OPEN))
    await pass(300)
    act(() => capture.senders[0].emit(recordOn))
    await pass(2 * AWAY_RECORD_OFF_TURN_MS)
    await settle()

    expect(capture.stopped).toEqual([])
    expect(capture.senders[0].close).not.toHaveBeenCalled()
    expect(schMark()).toBe(camera.onAway(1))
  })

  it('a record on then off heard while the page was shown releases 2.5 s after the leave', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const view = await schOnPage(schFeed())
    act(() => capture.senders[0].emit(recordOn))
    act(() => capture.senders[0].emit(SCH_OPEN))
    expect(useCameraStreamStore.getState().entries[CAM_A]?.heardRecordOn).toBe(true)
    await schLeave(view)
    expect(capture.stopped).toEqual([])

    await pass(AWAY_RECORD_OFF_TURN_MS)
    await settle()

    expect(capture.stopped).toEqual(['cam-front'])
    expect(capture.senders[0].close).toHaveBeenCalledWith('stopped')
    expect(schMark()).toBe('none')
  })

  it('a link the server closed for good is not kept by a leave', async () => {
    const view = await schOnPage(schFeed())
    act(() => capture.senders[0].emit({ ...SCH_OPEN, phase: 'closed', streamId: null }))
    await schLeave(view)

    expect(capture.stopped).toEqual(['cam-front'])
    expect(useCameraHostStore.getState().kept.size).toBe(0)
  })

  it('a link the server closes while away releases that camera at once', async () => {
    const view = await schOnPage(schFeed({ parts: [FRONT, REAR] }))
    act(() => capture.senders.forEach((sender) => sender.emit(recordOn)))
    await schLeave(view)

    act(() => capture.senders[1].emit({ ...SCH_OPEN, phase: 'failed', streamId: null }))
    await settle()

    expect(capture.stopped).toEqual(['cam-rear'])
    expect(schMark()).toBe(camera.onAway(1))
  })
})

// Round 2, R4 ruling 5: a later visit clears a caught boundary and never remounts a healthy one.
describe('ShellCameraHost: a later visit after a render error', () => {
  const recordOn = { ...SCH_OPEN, recording: true }
  let throwFor: string | null = null
  const useFlakyStream = (input: CameraStreamInput): ReturnType<typeof useCameraStream> => {
    const state = useCameraStream({ ...input, deps: capture.deps })
    if (input.part.entity_id === throwFor) throw new Error('a runner that throws')
    return state
  }
  const flakyTree = (shown: boolean): ReactNode => (
    <BenchRealtimeContext.Provider value={realtime}>
      <ShellCameraHost useStream={useFlakyStream} read={read} />
      <SchMark />
      {shown && <CameraWindow {...windowProps(FRONT)} />}
    </BenchRealtimeContext.Provider>
  )

  beforeEach(() => {
    throwFor = null
    vi.spyOn(console, 'error').mockImplementation(() => undefined)
  })

  it('a kept runner that threw away runs again on return; the healthy one is not reopened', async () => {
    for (const part of [FRONT, REAR])
      useCameraPickStore.getState().setPick(pickKey(EMAIL, PROJECT, part.partId), {
        deviceId: DEVICE[part.partId],
        label: 'USB'
      })
    const view = render(flakyTree(true))
    act(() => useCameraHostStore.getState().feedFromBench(schFeed({ parts: [FRONT, REAR] })))
    await settle()
    act(() => capture.senders.forEach((sender) => sender.emit(recordOn)))
    view.rerender(flakyTree(false))
    act(() => useCameraHostStore.getState().leaveBench())
    await settle()
    const frontStream = useCameraStreamStore.getState().entries[CAM_A]?.stream.stream

    throwFor = CAM_B
    act(() => capture.senders[1].emit({ ...recordOn, deviceId: 'device-2' }))
    await settle()
    expect(useCameraStreamStore.getState().entries[CAM_B]).toBeUndefined()
    expect(useCameraHostStore.getState().kept.has(CAM_B)).toBe(true)

    throwFor = null
    view.rerender(flakyTree(true))
    act(() => useCameraHostStore.getState().feedFromBench(schFeed({ parts: [FRONT, REAR] })))
    await settle()

    expect(useCameraStreamStore.getState().entries[CAM_B]).toBeDefined()
    expect(capture.opened.filter((device) => device === 'cam-rear')).toHaveLength(2)
    expect(capture.opened.filter((device) => device === 'cam-front')).toHaveLength(1)
    expect(useCameraStreamStore.getState().entries[CAM_A]?.stream.stream).toBe(frontStream)
    expect(capture.senders[0].close).not.toHaveBeenCalled()
  })

  it('a host that caught an error draws its runners again on the next visit, same generation', async () => {
    const key = pickKey(EMAIL, PROJECT, CAM_A)
    useCameraPickStore.getState().setPick(key, { deviceId: 'cam-front', label: 'USB camera' })
    const broken = { ...FRONT }
    Object.defineProperty(broken, 'kind', {
      get: () => {
        throw new Error('a malformed part')
      }
    })
    render(schTree(false))
    act(() => useCameraHostStore.getState().feedFromBench(schFeed({ parts: [broken] })))
    await settle()
    expect(capture.opened).toEqual([])

    act(() => useCameraHostStore.getState().leaveBench())
    act(() => useCameraHostStore.getState().feedFromBench(schFeed()))
    await settle()

    expect(capture.opened).toEqual(['cam-front'])
  })
})

describe('ShellCameraHost: another project, account or sign-in', () => {
  it('a project change while away stops every camera and clears the store', async () => {
    const view = await schOnPage(schFeed({ parts: [FRONT, REAR] }))
    await schLeave(view)
    act(() => useWorkspaceStore.setState({ project: { id: 'p2', name: 'Strider' } }))
    await settle()
    expect([...capture.stopped].sort()).toEqual(['cam-front', 'cam-rear'])
    expect(capture.senders.every((sender) => sender.close.mock.calls.length === 1)).toBe(true)
    expect(useCameraHostStore.getState().feed).toBeNull()
    expect(schMark()).toBe('none')
  })

  it('another sign-in state while away stops every camera', async () => {
    const view = await schOnPage(schFeed())
    await schLeave(view)
    act(() => useAuthStore.setState({ status: 'unauthenticated', user: null }))
    await settle()
    expect(capture.stopped).toEqual(['cam-front'])
    expect(useCameraHostStore.getState().kept.size).toBe(0)
  })

  it('a stream hook that throws draws nothing and leaves the tree standing', async () => {
    const broken = (): ReturnType<typeof useCameraStream> => {
      throw new Error('no camera here')
    }
    vi.spyOn(console, 'error').mockImplementation(() => undefined)
    render(
      <>
        <ShellCameraHost useStream={broken} read={read} />
        <p>still here</p>
      </>
    )
    act(() => useCameraHostStore.getState().feedFromBench(schFeed()))
    await settle()
    expect(screen.getByText('still here')).toBeInTheDocument()
  })
})
