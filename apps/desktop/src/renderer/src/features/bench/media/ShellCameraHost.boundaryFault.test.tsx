// SOLUSDEV-330 P5b round 3, R6 ruling 6 (findings #2, #9): a camera runner that a boundary took
// away after a render error is neither the person's act nor the recording's end. Its stream
// closes as a capture that ended (4000), so the session's judge raises its gap, not as a stop
// (1000, a rest). Over the real host, boundaries and stream hook, with a fake camera and sender:
// the mark is set in the boundary's commit, before the stream hook's cleanup asks for the reason.
import { act, render } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import { useWorkspaceStore } from '../../../store/workspaceStore'
import { workspaceSessionGeneration } from '../../graph/workspaceSession'
import type { BenchPart, PartView } from '../benchScreen.types'
import { useCameraHostStore, type CameraHostFeed } from './cameraHostStore'
import { pickKey, useCameraPickStore } from './cameraPicks'
import type { CameraSource, VideoFrameLike } from './cameraSource'
import { useCameraStreamStore } from './cameraStreamStore'
import type { MediaSenderState } from './mediaSender'
import { ShellCameraHost } from './ShellCameraHost'
import {
  useCameraStream,
  type CameraDeps,
  type CameraStreamInput,
  type MediaSenderLike
} from './useCameraStream'

const SBF_PROJECT = 'p1'
const SBF_EMAIL = 'a@example.test'
const SBF_FRONT_ID = '00000000-0000-4000-8000-0000000000e1'
const SBF_REAR_ID = '00000000-0000-4000-8000-0000000000e2'
const SBF_SESSION = '00000000-0000-4000-8000-000000000301'
const SBF_DEVICE: Record<string, string> = {
  [SBF_FRONT_ID]: 'cam-front',
  [SBF_REAR_ID]: 'cam-rear'
}

const sbfPart = (id: string, name: string): BenchPart => ({
  partId: id,
  itemId: id,
  addedAt: 1,
  kind: 'camera',
  view: {
    entity_id: id,
    name,
    root_id: id,
    in_graph: true,
    device_keys: [`usb:${name}`],
    channels: [{ name: 'frame', display: 'video', declared: true, live: false }],
    limits: [],
    bands: [],
    status: { kind: 'connected', at: null, session_id: null }
  } as unknown as PartView
})
const SBF_FRONT = sbfPart(SBF_FRONT_ID, 'front_cam')
const SBF_REAR = sbfPart(SBF_REAR_ID, 'rear_cam')

const SBF_OPEN: MediaSenderState = {
  phase: 'open',
  streamId: 'stream-1',
  deviceId: 'device-1',
  recording: true,
  closeCode: null,
  attempt: 0
}

interface SbfSender {
  deviceOrder: number
  close: ReturnType<typeof vi.fn>
  emit: (state: MediaSenderState) => void
}
let sbfSenders: SbfSender[]

function sbfSource(deviceId: string): CameraSource {
  let end = (): void => undefined
  const ended = new Promise<void>((resolve) => (end = resolve))
  const frame = {
    timestamp: 1_000,
    format: 'I420',
    codedWidth: 640,
    codedHeight: 360,
    visibleRect: null,
    allocationSize: () => 0,
    copyTo: async () => [],
    close: () => undefined
  }
  return {
    stream: { id: deviceId, getVideoTracks: () => [] } as unknown as MediaStream,
    track: new EventTarget() as unknown as MediaStreamTrack,
    settings: () => ({ width: 640, height: 360, fps: 15 }),
    frames: async function* () {
      yield frame as unknown as VideoFrameLike
      await ended
    },
    stop: () => end()
  }
}

const sbfDeps: CameraDeps = {
  openSource: async (deviceId) => sbfSource(deviceId),
  makeSender: (): MediaSenderLike => {
    const close = vi.fn()
    let listener: (state: MediaSenderState) => void = () => undefined
    sbfSenders.push({ deviceOrder: sbfSenders.length, close, emit: (state) => listener(state) })
    return {
      state: SBF_OPEN,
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

/** The part whose runner throws on its next render, else null. */
let sbfThrowFor: string | null
const useSbfStream = (input: CameraStreamInput): ReturnType<typeof useCameraStream> => {
  const state = useCameraStream({ ...input, deps: sbfDeps })
  if (input.part.entity_id === sbfThrowFor) throw new Error('a runner that throws')
  return state
}
/** The away read: the cameras' session is active and recording. */
const sbfRead = vi.fn(
  async (): Promise<BenchSession[]> => [
    {
      id: SBF_SESSION,
      mode: 'real',
      provider: 'local_media',
      status: 'active',
      link: 'streaming',
      mine: true,
      recording: {
        run_id: '00000000-0000-4000-8000-000000000901',
        started_at: '2026-11-22T10:00:00Z'
      }
    } as unknown as BenchSession
  ]
)

function sbfFeed(parts: readonly BenchPart[]): CameraHostFeed {
  return {
    generation: workspaceSessionGeneration(),
    projectId: SBF_PROJECT,
    email: SBF_EMAIL,
    parts,
    cameraSessions: new Map(parts.map((part) => [part.partId, SBF_SESSION])),
    sessionsRead: true,
    recordingSessions: new Set([SBF_SESSION]),
    benchRecording: false
  }
}

const sbfSettle = (): Promise<void> =>
  act(async () => {
    for (let tick = 0; tick < 8; tick += 1) await Promise.resolve()
  })

/** The shell's host with both cameras on the page, their sockets saying `record on`. */
async function sbfOnPage(): Promise<void> {
  for (const part of [SBF_FRONT, SBF_REAR]) {
    const key = pickKey(SBF_EMAIL, SBF_PROJECT, part.partId)
    useCameraPickStore.getState().setPick(key, { deviceId: SBF_DEVICE[part.partId], label: 'USB' })
  }
  render(<ShellCameraHost useStream={useSbfStream} read={sbfRead} />)
  act(() => useCameraHostStore.getState().feedFromBench(sbfFeed([SBF_FRONT, SBF_REAR])))
  await sbfSettle()
  act(() => sbfSenders.forEach((sender) => sender.emit(SBF_OPEN)))
  await sbfSettle()
}

/** The rear camera's runner throws at its next render (its socket's next word moves it). */
async function sbfRearThrows(): Promise<void> {
  sbfThrowFor = SBF_REAR_ID
  act(() => sbfSenders[1].emit({ ...SBF_OPEN, deviceId: 'device-2' }))
  await sbfSettle()
}

beforeEach(() => {
  sbfSenders = []
  sbfThrowFor = null
  localStorage.clear()
  useWorkspaceStore.getState().reset()
  useCameraPickStore.setState({ picks: {} })
  useCameraStreamStore.setState({ entries: {} })
  useCameraHostStore.getState().reset()
  vi.spyOn(console, 'error').mockImplementation(() => undefined)
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('ShellCameraHost: a runner its boundary took away closes as a fault', () => {
  it('on the page: that camera closes as a capture that ended, the other one runs on', async () => {
    await sbfOnPage()
    expect(sbfSenders).toHaveLength(2)

    await sbfRearThrows()

    expect(useCameraStreamStore.getState().entries[SBF_REAR_ID]).toBeUndefined()
    expect(sbfSenders[1].close.mock.calls).toEqual([['capture_ended']])
    expect(sbfSenders[0].close).not.toHaveBeenCalled()
  })

  it('off the page: closed as a capture that ended, marked faulted, and still kept', async () => {
    await sbfOnPage()
    act(() => useCameraHostStore.getState().leaveBench())
    await sbfSettle()
    expect(useCameraHostStore.getState().kept.size).toBe(2)

    await sbfRearThrows()

    expect(sbfSenders[1].close.mock.calls).toEqual([['capture_ended']])
    expect(sbfSenders[0].close).not.toHaveBeenCalled()
    const host = useCameraHostStore.getState()
    expect(host.faulted.has(SBF_REAR_ID)).toBe(true)
    expect(host.faulted.has(SBF_FRONT_ID)).toBe(false)
    expect(host.kept.has(SBF_REAR_ID)).toBe(true)
  })

  it('a render error in the host itself closes every camera it ran as a capture that ended', async () => {
    await sbfOnPage()
    act(() => useCameraHostStore.getState().leaveBench())
    await sbfSettle()
    const broken = { ...SBF_FRONT }
    Object.defineProperty(broken, 'kind', {
      get: () => {
        throw new Error('a malformed part')
      }
    })

    act(() => useCameraHostStore.getState().feedFromBench(sbfFeed([broken, SBF_REAR])))
    await sbfSettle()

    expect(sbfSenders.map((sender) => sender.close.mock.calls)).toEqual([
      [['capture_ended']],
      [['capture_ended']]
    ])
  })
})
