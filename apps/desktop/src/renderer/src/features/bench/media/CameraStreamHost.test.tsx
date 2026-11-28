// SOLUSDEV-330 P5 review, ruling D1.1 (entries 1, 5, and the live proof's Replay): the capture
// does not live in the window. The host runs one capture per camera part on the bench, keyed by
// the part, over the real stream hook with a fake camera and a fake sender; the windows only
// display it. Whatever unmounts or regroups a window (a session view, one camera to two, Replay)
// never stops the camera, never closes its sender and never opens it a second time.
import { act, fireEvent, render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { BenchRealtimeContext, type BenchRealtimeData } from '../BenchRealtime'
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchPart, PartView } from '../benchScreen.types'
import { BenchRingContext, benchSampleRing } from '../data/benchSampleRing'
import { CamerasGroupWindow } from '../windows/CamerasGroupWindow'
import { CameraWindow, type CameraWindowProps } from '../windows/CameraWindow'
import { pickKey, useCameraPickStore } from './cameraPicks'
import type { CameraSource } from './cameraSource'
import { CameraStreamHost } from './CameraStreamHost'
import { selectCameraStream, useCameraStreamStore } from './cameraStreamStore'
import type { MediaSenderState } from './mediaSender'
import { fetchRecordedFrames } from './recordedFrames'
import { createRecordedVideo } from './recordedVideo'
import { RecordedVideoProvider } from './RecordedVideoContext'
import {
  useCameraStream,
  type CameraDeps,
  type CameraStreamInput,
  type MediaSenderLike
} from './useCameraStream'

vi.mock('./recordedFrames', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./recordedFrames')>()),
  fetchRecordedFrames: vi.fn()
}))
vi.mock('./recordedVideo', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./recordedVideo')>()),
  createRecordedVideo: vi.fn()
}))

const PROJECT = 'p1'
const EMAIL = 'a@example.test'
const CAM_A = '00000000-0000-4000-8000-0000000000c1'
const CAM_B = '00000000-0000-4000-8000-0000000000c2'
const { camera } = BENCH_COPY

const cshView = (id: string, name: string): PartView => ({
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
const cshPart = (id: string, name: string): BenchPart => ({
  partId: id,
  itemId: id,
  addedAt: 1,
  view: cshView(id, name),
  kind: 'camera'
})
const FRONT = cshPart(CAM_A, 'front_cam')
const REAR = cshPart(CAM_B, 'rear_cam')
const IMU: BenchPart = { ...cshPart('imu-1', 'imu'), kind: 'imu' }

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
interface CshCapture {
  deps: CameraDeps
  opened: string[]
  stopped: string[]
  senders: { sessionId: string; close: ReturnType<typeof vi.fn> }[]
}

function cshSource(deviceId: string, capture: CshCapture): CameraSource {
  let end = (): void => undefined
  const ended = new Promise<void>((resolve) => (end = resolve))
  return {
    stream: { id: deviceId, getVideoTracks: () => [] } as unknown as MediaStream,
    track: new EventTarget() as unknown as MediaStreamTrack,
    settings: () => ({ width: 640, height: 360, fps: 15 }),
    frames: async function* () {
      yield* []
      await ended
    },
    stop: () => {
      capture.stopped.push(deviceId)
      end()
    }
  }
}

const CSH_SENDER_STATE: MediaSenderState = {
  phase: 'connecting',
  streamId: null,
  deviceId: null,
  recording: false,
  closeCode: null,
  attempt: 0
}

function cshCapture(): CshCapture {
  const capture: CshCapture = {
    deps: undefined as unknown as CameraDeps,
    opened: [],
    stopped: [],
    senders: []
  }
  capture.deps = {
    openSource: async (deviceId) => {
      capture.opened.push(deviceId)
      return cshSource(deviceId, capture)
    },
    makeSender: (sessionId): MediaSenderLike => {
      const close = vi.fn()
      capture.senders.push({ sessionId, close })
      return {
        state: CSH_SENDER_STATE,
        start: vi.fn(),
        onState: () => () => undefined,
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
    now: () => 0
  }
  return capture
}

let capture: CshCapture
const useCshStream = (input: CameraStreamInput): ReturnType<typeof useCameraStream> =>
  useCameraStream({ ...input, deps: capture.deps })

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

type CshShown = 'one' | 'group' | 'none' | 'replay'

interface CshTree {
  parts: readonly BenchPart[]
  shown: CshShown
  /** The merged list's camera sessions: what was read, and this screen's own starts over it. */
  sessions?: ReadonlyMap<string, string>
  /** False: the session list itself is unknown (a failed read, or reads switched off). */
  read?: boolean
  email?: string | null
}

function cshWindows(parts: readonly BenchPart[], shown: CshShown): ReactNode {
  const cameras = parts.filter((p) => p.kind === 'camera')
  if (shown === 'none') return null
  if (shown === 'group')
    return <CamerasGroupWindow cameras={cameras.map(windowProps)} span={4} mountedAt={0} />
  const one = <CameraWindow {...windowProps(cameras[0])} />
  if (shown === 'one') return one
  const video = { projectId: PROJECT, runId: 'run-1', startedAt: '2026-11-19T14:05:00.000Z' }
  return (
    <BenchRingContext.Provider value={{ ring: benchSampleRing, driven: 'recording' }}>
      <RecordedVideoProvider value={{ ...video, sensors: [], playheadMs: 0 }}>
        {one}
      </RecordedVideoProvider>
    </BenchRingContext.Provider>
  )
}

function cshTree(tree: CshTree): ReactNode {
  const { parts, shown, sessions = new Map(), read = true, email = EMAIL } = tree
  return (
    <BenchRealtimeContext.Provider value={realtime}>
      <CameraStreamHost
        projectId={PROJECT}
        parts={parts}
        cameraSessions={sessions}
        sessionsRead={read}
        email={email}
        useStream={useCshStream}
      />
      {cshWindows(parts, shown)}
    </BenchRealtimeContext.Provider>
  )
}

const settle = (): Promise<void> =>
  act(async () => {
    for (let tick = 0; tick < 6; tick += 1) await Promise.resolve()
  })

const pickFor = (partId: string, deviceId: string, label = 'USB camera'): void =>
  useCameraPickStore.getState().setPick(pickKey(EMAIL, PROJECT, partId), { deviceId, label })

beforeEach(() => {
  capture = cshCapture()
  localStorage.clear()
  useCameraPickStore.setState({ picks: {} })
  useCameraStreamStore.setState({ entries: {} })
  benchSampleRing.reset()
  // A frames body with no unit, and a decoder that draws nothing.
  const empty = new Uint8Array([0x53, 0x56, 0x55, 0x31, 0, 0, 0, 0]).buffer
  vi.mocked(fetchRecordedFrames).mockReset().mockResolvedValue(empty)
  vi.mocked(createRecordedVideo)
    .mockReset()
    .mockReturnValue({ feed: vi.fn(), show: vi.fn(), reset: vi.fn(), close: vi.fn() })
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('CameraStreamHost: the capture outlives its window', () => {
  it('a session view and back never stops the camera, never closes its sender, never reopens it', async () => {
    pickFor(CAM_A, 'cam-front')
    const sessions = new Map([[CAM_A, 's1']])
    const { rerender } = render(cshTree({ parts: [FRONT], shown: 'one', sessions }))
    await settle()
    rerender(cshTree({ parts: [FRONT], shown: 'none', sessions }))
    await settle()
    rerender(cshTree({ parts: [FRONT], shown: 'one', sessions }))
    await settle()
    expect(capture.opened).toEqual(['cam-front'])
    expect(capture.stopped).toEqual([])
    expect(capture.senders.map((s) => s.sessionId)).toEqual(['s1'])
    expect(capture.senders[0].close).not.toHaveBeenCalled()
    expect(document.querySelector('video')?.srcObject).toMatchObject({ id: 'cam-front' })
  })

  it('one camera to two and back neither stops nor reopens the first camera', async () => {
    pickFor(CAM_A, 'cam-front')
    pickFor(CAM_B, 'cam-rear')
    const { rerender } = render(cshTree({ parts: [FRONT], shown: 'one' }))
    await settle()
    rerender(cshTree({ parts: [FRONT, REAR], shown: 'group' }))
    await settle()
    expect(screen.getByRole('region', { name: camera.group(2) })).toBeInTheDocument()
    rerender(cshTree({ parts: [FRONT], shown: 'one' }))
    await settle()
    expect(capture.opened).toEqual(['cam-front', 'cam-rear'])
    expect(capture.stopped).toEqual(['cam-rear'])
  })

  it('a pick held in memory (no email) survives the regrouping', async () => {
    const { rerender } = render(cshTree({ parts: [FRONT], shown: 'one', email: null }))
    fireEvent.click(await screen.findByRole('button', { name: camera.pickButton }))
    await settle()
    expect(capture.opened).toEqual(['cam-front'])
    rerender(cshTree({ parts: [FRONT, REAR], shown: 'group', email: null }))
    await settle()
    const front = document.querySelector(`[data-bench-tile="${CAM_A}"]`) as HTMLElement
    expect(front).toHaveTextContent(camera.picked('USB camera'))
    expect(capture.opened).toEqual(['cam-front'])
    expect(capture.stopped).toEqual([])
  })

  it('a part taken off the bench stops its capture and leaves the registry', async () => {
    pickFor(CAM_A, 'cam-front')
    pickFor(CAM_B, 'cam-rear')
    const sessions = new Map([
      [CAM_A, 's1'],
      [CAM_B, 's1']
    ])
    const { rerender } = render(cshTree({ parts: [FRONT, REAR], shown: 'group', sessions }))
    await settle()
    rerender(cshTree({ parts: [FRONT], shown: 'one', sessions }))
    await settle()
    expect(capture.stopped).toEqual(['cam-rear'])
    expect(capture.senders[1].close).toHaveBeenCalledTimes(1)
    expect(capture.senders[0].close).not.toHaveBeenCalled()
    const entries = useCameraStreamStore.getState()
    expect(selectCameraStream(entries, CAM_B)).toBeNull()
    expect(selectCameraStream(entries, CAM_A)?.stream.phase).toBe('live')
  })

  it('entering and leaving Replay never stops the camera or closes its sender', async () => {
    pickFor(CAM_A, 'cam-front')
    const sessions = new Map([[CAM_A, 's1']])
    const { rerender } = render(cshTree({ parts: [FRONT], shown: 'one', sessions }))
    await settle()
    rerender(cshTree({ parts: [FRONT], shown: 'replay', sessions }))
    await settle()
    expect(document.querySelector('canvas')).not.toBeNull()
    expect(document.querySelector('video')).toBeNull()
    rerender(cshTree({ parts: [FRONT], shown: 'one', sessions }))
    await settle()
    expect(capture.opened).toEqual(['cam-front'])
    expect(capture.stopped).toEqual([])
    expect(capture.senders[0].close).not.toHaveBeenCalled()
  })
})

// Round 3, ruling C3.1 (T3): an unknown session list is not "no session". A failed read closes
// nothing (the server takes a 1000 as the person's rest); only a list that was read moves a runner.
describe('CameraStreamHost: an unknown session list', () => {
  const S1 = new Map([[CAM_A, 's1']])

  it('a list that turns unknown and comes back closes no sender and opens no camera again', async () => {
    pickFor(CAM_A, 'cam-front')
    const { rerender } = render(cshTree({ parts: [FRONT], shown: 'one', sessions: S1 }))
    await settle()
    rerender(cshTree({ parts: [FRONT], shown: 'one', read: false }))
    await settle()
    expect(capture.senders[0].close).not.toHaveBeenCalled()
    rerender(cshTree({ parts: [FRONT], shown: 'one', sessions: new Map(S1) }))
    await settle()
    expect(capture.opened).toEqual(['cam-front'])
    expect(capture.stopped).toEqual([])
    expect(capture.senders.map((s) => s.sessionId)).toEqual(['s1'])
    expect(capture.senders[0].close).not.toHaveBeenCalled()
  })

  it('a list that was read and no longer lists the session detaches the sender (1000)', async () => {
    pickFor(CAM_A, 'cam-front')
    const { rerender } = render(cshTree({ parts: [FRONT], shown: 'one', sessions: S1 }))
    await settle()
    rerender(cshTree({ parts: [FRONT], shown: 'one', read: false }))
    await settle()
    rerender(cshTree({ parts: [FRONT], shown: 'one', sessions: new Map() }))
    await settle()
    expect(capture.senders[0].close).toHaveBeenCalledTimes(1)
    expect(capture.senders[0].close).toHaveBeenCalledWith('stopped')
    expect(capture.stopped).toEqual([])
  })

  it('a cold start with an unknown list, then a first list, attaches the sender once', async () => {
    pickFor(CAM_A, 'cam-front')
    const { rerender } = render(cshTree({ parts: [FRONT], shown: 'one', read: false }))
    await settle()
    expect(capture.senders).toEqual([])
    rerender(cshTree({ parts: [FRONT], shown: 'one', sessions: S1 }))
    await settle()
    rerender(cshTree({ parts: [FRONT], shown: 'one', read: false }))
    await settle()
    expect(capture.opened).toEqual(['cam-front'])
    expect(capture.senders.map((s) => s.sessionId)).toEqual(['s1'])
    expect(capture.senders[0].close).not.toHaveBeenCalled()
  })

  // Round 4, ruling E2.1: this screen's own start laid over an unread list names only its own
  // part. The part it names attaches at once; every other part keeps its last known session.
  it('an unread list naming only another part: this part keeps its session, the named one attaches', async () => {
    pickFor(CAM_A, 'cam-front')
    pickFor(CAM_B, 'cam-rear')
    const { rerender } = render(cshTree({ parts: [FRONT], shown: 'one', sessions: S1 }))
    await settle()
    const started = new Map([[CAM_B, 's2']])
    rerender(cshTree({ parts: [FRONT, REAR], shown: 'group', sessions: started, read: false }))
    await settle()
    expect(capture.senders.map((s) => s.sessionId)).toEqual(['s1', 's2'])
    expect(capture.senders[0].close).not.toHaveBeenCalled()
    expect(capture.stopped).toEqual([])
  })
})

// Round 1, R2 rulings 1 and 3: each runner publishes the session it streams on (the keep rule
// reads it while the list is unread), and sits in its own silent boundary.
describe('CameraStreamHost: each runner on its own', () => {
  const sessionOf = (partId: string): string | null | undefined =>
    selectCameraStream(useCameraStreamStore.getState(), partId)?.sessionId

  it('publishes the session its capture streams on, kept while the list is unread', async () => {
    pickFor(CAM_A, 'cam-front')
    const { rerender } = render(cshTree({ parts: [FRONT], shown: 'one', read: false }))
    await settle()
    expect(sessionOf(CAM_A)).toBeNull()
    rerender(cshTree({ parts: [FRONT], shown: 'one', sessions: new Map([[CAM_A, 's1']]) }))
    await settle()
    expect(sessionOf(CAM_A)).toBe('s1')
    rerender(cshTree({ parts: [FRONT], shown: 'one', read: false }))
    await settle()
    expect(sessionOf(CAM_A)).toBe('s1')
    rerender(cshTree({ parts: [FRONT], shown: 'one', sessions: new Map() }))
    await settle()
    expect(sessionOf(CAM_A)).toBeNull()
  })

  it('one runner that throws stops that camera only: the other plays on', async () => {
    pickFor(CAM_A, 'cam-front')
    pickFor(CAM_B, 'cam-rear')
    vi.spyOn(console, 'error').mockImplementation(() => undefined)
    const useSome = (input: CameraStreamInput): ReturnType<typeof useCameraStream> => {
      if (input.part.entity_id === CAM_A) throw new Error('a malformed part view')
      return useCshStream(input)
    }
    render(
      <CameraStreamHost
        projectId={PROJECT}
        parts={[FRONT, REAR]}
        cameraSessions={new Map([[CAM_B, 's1']])}
        email={EMAIL}
        useStream={useSome}
      />
    )
    await settle()

    expect(capture.opened).toEqual(['cam-rear'])
    expect(capture.stopped).toEqual([])
    const entries = useCameraStreamStore.getState()
    expect(selectCameraStream(entries, CAM_A)).toBeNull()
    expect(selectCameraStream(entries, CAM_B)?.stream.phase).toBe('live')
  })
})

describe('CameraStreamHost: what it runs', () => {
  it('runs a capture for camera parts only, with no DOM of its own', async () => {
    pickFor(CAM_A, 'cam-front')
    pickFor('imu-1', 'cam-imu')
    const { container } = render(cshTree({ parts: [IMU, FRONT], shown: 'none' }))
    await settle()
    expect(capture.opened).toEqual(['cam-front'])
    expect(container).toBeEmptyDOMElement()
    expect(selectCameraStream(useCameraStreamStore.getState(), 'imu-1')).toBeNull()
  })

  it('a session that arrives after the camera opened opens no camera a second time', async () => {
    pickFor(CAM_A, 'cam-front')
    const { rerender } = render(cshTree({ parts: [FRONT], shown: 'one' }))
    await settle()
    rerender(cshTree({ parts: [FRONT], shown: 'one', sessions: new Map([[CAM_A, 's1']]) }))
    await settle()
    expect(capture.opened).toEqual(['cam-front'])
    expect(capture.senders.map((s) => s.sessionId)).toEqual(['s1'])
  })

  it("the window's Change camera forgets the pick: the capture stops and the prompt shows", async () => {
    pickFor(CAM_A, 'cam-front')
    render(cshTree({ parts: [FRONT], shown: 'one' }))
    await settle()
    fireEvent.click(screen.getByRole('button', { name: camera.change }))
    await settle()
    expect(capture.stopped).toEqual(['cam-front'])
    expect(useCameraPickStore.getState().picks[pickKey(EMAIL, PROJECT, CAM_A)]).toBeUndefined()
    expect(await screen.findByRole('combobox', { name: camera.pickTitle })).toBeInTheDocument()
  })

  it('unmounting the host (the shell going away) stops every capture', async () => {
    pickFor(CAM_A, 'cam-front')
    const { unmount } = render(
      cshTree({ parts: [FRONT], shown: 'one', sessions: new Map([[CAM_A, 's1']]) })
    )
    await settle()
    unmount()
    expect(capture.stopped).toEqual(['cam-front'])
    expect(capture.senders[0].close).toHaveBeenCalledTimes(1)
    expect(useCameraStreamStore.getState().entries).toEqual({})
  })
})
