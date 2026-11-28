// SOLUSDEV-330 P5 review fixes (batch D2, entries 6, 17 and 37): a camera's Replay on its canvas,
// through the real decoder wrapper with a fake `VideoDecoder`. A backward move of the playhead is
// a seek; a seek clears the canvas at once; a read whose units all lie after the playhead still
// draws the nearest; a playhead no segment covers leaves the canvas clear; the canvas takes the
// frame's visible size, not its coded size.
import { act, renderHook, type RenderHookResult } from '@testing-library/react'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { SensorReference } from '../runs/runsApi'
import type { VideoFrameLike } from './cameraSource'
import { fetchRecordedFrames } from './recordedFrames'
import {
  browserRecordedVideoDeps,
  type VideoDecoderInitLike,
  type VideoDecoderLike
} from './recordedVideo'
import { RecordedVideoProvider } from './RecordedVideoContext'
import {
  useRecordedPlayback,
  type RecordedPlayback,
  type RecordedVideoValue
} from './recordedVideoPlayback'

vi.mock('./recordedFrames', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./recordedFrames')>()),
  fetchRecordedFrames: vi.fn()
}))
vi.mock('./recordedVideo', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./recordedVideo')>()),
  browserRecordedVideoDeps: vi.fn()
}))

const DEVICE = 'usb:BENCH-FIXTURE-CAMERA-0001'
const STARTED = '2026-11-19T14:05:00.000Z'
const T0 = Date.parse(STARTED)
/** The first segment starts 0.3 s after the run, as a real recording's does. */
const SEGMENT_FROM_MS = 300
const ROW: SensorReference = {
  artifact_id: 'v1',
  timestamp: STARTED,
  kind: 'camera',
  device_id: DEVICE,
  segment: {
    from_at: new Date(T0 + SEGMENT_FROM_MS).toISOString(),
    to_at: new Date(T0 + 60_000).toISOString(),
    codec: 'avc1.42E01F',
    producer: 'solus-desktop'
  }
}

const fetchFrames = vi.mocked(fetchRecordedFrames)
const makeDeps = vi.mocked(browserRecordedVideoDeps)

interface Size {
  codedWidth: number
  codedHeight: number
  visibleRect: VideoFrameLike['visibleRect']
  displayWidth?: number
  displayHeight?: number
}

const CODED_ONLY: Size = { codedWidth: 640, codedHeight: 360, visibleRect: null }
let frameSize: Size = CODED_ONLY

function fakeFrame(timestamp: number): VideoFrameLike {
  return {
    timestamp,
    format: 'I420',
    ...frameSize,
    allocationSize: () => 0,
    copyTo: async () => [],
    close: () => undefined
  }
}

/** A decoder that answers each decoded unit with its frame at once. */
function fakeDecoder(init: VideoDecoderInitLike): VideoDecoderLike {
  return {
    state: 'configured',
    configure: vi.fn(),
    decode: (chunk: { timestamp: number }) => init.output(fakeFrame(chunk.timestamp)),
    flush: async () => undefined,
    reset: vi.fn(),
    close: vi.fn()
  }
}

/** A frames body (`SVU1`) of key units at these times, ms from `STARTED`. */
function framesBody(atMs: readonly number[]): ArrayBuffer {
  const unitBytes = 4 + 9 + 1
  const bytes = new Uint8Array(8 + atMs.length * unitBytes)
  bytes.set([0x53, 0x56, 0x55, 0x31])
  const view = new DataView(bytes.buffer)
  atMs.forEach((ms, i) => {
    const at = 8 + i * unitBytes
    view.setUint32(at, 9 + 1)
    bytes[at + 4] = 0x01
    view.setBigInt64(at + 5, BigInt((T0 + ms) * 1000))
  })
  return bytes.buffer
}

const context = { drawImage: vi.fn(), clearRect: vi.fn() }
let canvas: HTMLCanvasElement

/** A canvas whose 2d context is the spied `context`. */
function fakeCanvas(): HTMLCanvasElement {
  const made = document.createElement('canvas')
  vi.spyOn(made, 'getContext').mockImplementation(function () {
    return context
  } as unknown as HTMLCanvasElement['getContext'])
  return made
}

function value(playheadMs: number): RecordedVideoValue {
  return { projectId: 'p1', runId: 'run-1', startedAt: STARTED, sensors: [ROW], playheadMs }
}

/** The hook's view, and a move of the provider's playhead that lets the effects run. */
interface RvcpView extends RenderHookResult<RecordedPlayback, unknown> {
  move: (next: number) => Promise<void>
}

/** The hook inside a provider whose playhead the test moves. */
function renderAt(playheadMs: number): RvcpView {
  const ref = { current: canvas }
  let at = playheadMs
  const view = renderHook(() => useRecordedPlayback(DEVICE, ref), {
    wrapper: ({ children }: { children: ReactNode }) => (
      <RecordedVideoProvider value={value(at)}>{children}</RecordedVideoProvider>
    )
  })
  const move = async (next: number): Promise<void> => {
    at = next
    view.rerender()
    await act(async () => {})
  }
  return { ...view, move }
}

const lastDrawnMs = (): number | undefined => {
  const call = context.drawImage.mock.calls.at(-1) as [VideoFrameLike, ...number[]] | undefined
  return call === undefined ? undefined : call[0].timestamp / 1000 - T0
}

beforeEach(() => {
  frameSize = CODED_ONLY
  context.drawImage.mockReset()
  context.clearRect.mockReset()
  canvas = fakeCanvas()
  makeDeps.mockReset().mockReturnValue({ makeDecoder: (init) => fakeDecoder(init) })
  fetchFrames.mockReset().mockImplementation(async () => framesBody([]))
})

describe('useRecordedPlayback: a backward move is a seek (entry 6)', () => {
  it('reads again from the new playhead and draws its frame after playing forward', async () => {
    fetchFrames.mockImplementation(async (_p, _r, _a, ask) =>
      framesBody([ask.fromMs, ask.fromMs + 500, ask.fromMs + 1000, ask.fromMs + 1500])
    )
    const view = renderAt(5000)
    await act(async () => {})
    for (const at of [5500, 6100, 7100, 8100]) await view.move(at)
    expect(lastDrawnMs()).toBe(8000)
    const reads = fetchFrames.mock.calls.length

    await view.move(6000)
    expect(fetchFrames.mock.calls.length).toBe(reads + 1)
    expect(fetchFrames.mock.calls.at(-1)?.[3]).toEqual({ fromMs: 6000, toMs: 8000 })
    expect(lastDrawnMs()).toBe(6000)
  })

  it('reads nothing again while the playhead holds still', async () => {
    const view = renderAt(5000)
    await act(async () => {})
    await view.move(5000)
    expect(fetchFrames).toHaveBeenCalledTimes(1)
  })
})

describe('useRecordedPlayback: a seek clears the canvas (entry 37)', () => {
  it('clears at once on a seek, then draws the first frame when every unit is after it', async () => {
    fetchFrames.mockImplementation(async (_p, _r, _a, ask) =>
      framesBody(ask.fromMs < SEGMENT_FROM_MS ? [400, 900] : [ask.fromMs])
    )
    const view = renderAt(26_600)
    await act(async () => {})
    expect(lastDrawnMs()).toBe(26_600)
    context.clearRect.mockClear()
    context.drawImage.mockClear()

    await view.move(100)
    expect(context.clearRect).toHaveBeenCalledWith(0, 0, canvas.width, canvas.height)
    expect(fetchFrames.mock.calls.at(-1)?.slice(2, 4)).toEqual(['v1', { fromMs: 100, toMs: 2100 }])
    expect(lastDrawnMs()).toBe(400)
  })

  it('stays clear when the read for the new playhead answers no unit', async () => {
    fetchFrames.mockImplementation(async (_p, _r, _a, ask) =>
      framesBody(ask.fromMs < SEGMENT_FROM_MS ? [] : [ask.fromMs])
    )
    const view = renderAt(26_600)
    await act(async () => {})
    context.drawImage.mockClear()

    await view.move(0)
    expect(context.clearRect).toHaveBeenCalled()
    expect(context.drawImage).not.toHaveBeenCalled()
  })

  it('clears when the playhead leaves every segment, and reads again on coming back', async () => {
    fetchFrames.mockImplementation(async (_p, _r, _a, ask) => framesBody([ask.fromMs]))
    const view = renderAt(26_600)
    await act(async () => {})
    context.clearRect.mockClear()
    const reads = fetchFrames.mock.calls.length

    await view.move(90_000)
    expect(context.clearRect).toHaveBeenCalledTimes(1)
    expect(fetchFrames.mock.calls.length).toBe(reads)

    await view.move(20_000)
    expect(fetchFrames.mock.calls.at(-1)?.[3]).toEqual({ fromMs: 20_000, toMs: 22_000 })
    expect(lastDrawnMs()).toBe(20_000)
  })
})

describe('useRecordedPlayback: the canvas size (entry 17)', () => {
  it('takes the visible rect, not the coded size, and draws it at that size', async () => {
    frameSize = {
      codedWidth: 640,
      codedHeight: 368,
      visibleRect: { x: 0, y: 0, width: 640, height: 360 }
    }
    fetchFrames.mockImplementation(async (_p, _r, _a, ask) => framesBody([ask.fromMs]))
    renderAt(5000)
    await act(async () => {})
    expect([canvas.width, canvas.height]).toEqual([640, 360])
    expect(context.drawImage.mock.calls.at(-1)?.slice(1)).toEqual([0, 0, 640, 360])
  })

  it('takes the display size with no visible rect, else the coded size', async () => {
    frameSize = { ...CODED_ONLY, codedHeight: 368, displayWidth: 640, displayHeight: 360 }
    fetchFrames.mockImplementation(async (_p, _r, _a, ask) => framesBody([ask.fromMs]))
    renderAt(5000)
    await act(async () => {})
    expect([canvas.width, canvas.height]).toEqual([640, 360])

    frameSize = { codedWidth: 320, codedHeight: 240, visibleRect: null }
    canvas = fakeCanvas()
    renderAt(5000)
    await act(async () => {})
    expect([canvas.width, canvas.height]).toEqual([320, 240])
  })

  it('outside a provider reads nothing and draws nothing', async () => {
    renderHook(() => useRecordedPlayback(DEVICE, { current: canvas }))
    await act(async () => {})
    expect(fetchFrames).not.toHaveBeenCalled()
    expect(context.drawImage).not.toHaveBeenCalled()
  })
})
