// SOLUSDEV-330 P5-09 / P7-16: the camera stream hook's shared test rig — a fake camera, fake
// frames, a fake encoder and a fake media sender, the wall clock the test's own. Used by
// useCameraStream.test.ts and useCameraStream.stills.test.ts; it declares no test and no mock.
import { act, renderHook } from '@testing-library/react'
import { vi } from 'vitest'
import type { PartView, PartViewChannel } from '../benchScreen.types'
import type { CameraEncoderInit, EncodedChunkLike, VideoEncoderLike } from './cameraEncoder'
import type { CameraSource, VideoFrameLike } from './cameraSource'
import type { WirePacket } from './frameMeasures'
import type { MediaSenderState, MediaStreamOpen, MediaUnit } from './mediaSender'
import type { StillSource } from './stillRing'
import { useCameraStream, type CameraDeps, type MediaSenderLike } from './useCameraStream'

export const WALL_START_MS = 1_700_000_000_000
export const FRAME_US = 66_667

export interface UcsFrame extends VideoFrameLike {
  close: ReturnType<typeof vi.fn>
  level: number
}

export const frame = (timestamp: number, level = 100): UcsFrame => ({
  timestamp,
  level,
  format: 'I420',
  codedWidth: 640,
  codedHeight: 360,
  visibleRect: null,
  allocationSize: () => 0,
  copyTo: async () => [],
  close: vi.fn()
})

class UcsTrack extends EventTarget {
  readonly kind = 'video'
  readonly label = 'USB camera'
  readonly stop = vi.fn()
}

export class UcsSource implements CameraSource {
  readonly stream = { id: 'stream' } as unknown as MediaStream
  readonly fakeTrack = new UcsTrack()
  readonly track = this.fakeTrack as unknown as MediaStreamTrack
  readonly stop = vi.fn(() => this.end())
  private readonly queue: UcsFrame[] = []
  private wake: (() => void) | null = null
  private ended = false

  settings(): { width: number; height: number; fps: number } {
    return { width: 640, height: 360, fps: 15 }
  }

  push(next: UcsFrame): void {
    this.queue.push(next)
    this.wake?.()
  }

  end(): void {
    this.ended = true
    this.wake?.()
  }

  async *frames(): AsyncGenerator<VideoFrameLike, void, undefined> {
    while (!this.ended) {
      const next = this.queue.shift()
      if (next !== undefined) {
        yield next
        continue
      }
      await new Promise<void>((resolve) => {
        this.wake = resolve
      })
      this.wake = null
    }
  }
}

export class UcsSender implements MediaSenderLike {
  state: MediaSenderState = {
    phase: 'connecting',
    streamId: null,
    deviceId: null,
    recording: false,
    closeCode: null,
    attempt: 0
  }
  readonly started: MediaStreamOpen[] = []
  readonly packets: WirePacket[] = []
  readonly units: MediaUnit[] = []
  readonly close = vi.fn(() => this.set({ phase: 'closed', streamId: null, recording: false }))
  readonly renew = vi.fn(() =>
    this.set({ phase: 'reconnecting', streamId: null, recording: false })
  )
  private readonly listeners = new Set<(state: MediaSenderState) => void>()

  constructor(
    readonly sessionId: string,
    readonly stills: StillSource | null = null
  ) {}

  start(open: MediaStreamOpen): void {
    this.started.push(open)
  }

  onState(listener: (state: MediaSenderState) => void): () => void {
    this.listeners.add(listener)
    return () => this.listeners.delete(listener)
  }

  sendPackets(packets: readonly WirePacket[]): void {
    if (this.state.phase === 'open') this.packets.push(...packets)
  }

  sendUnit(unit: MediaUnit): void {
    if (this.state.phase === 'open' && this.state.recording) this.units.push(unit)
  }

  set(change: Partial<MediaSenderState>): void {
    this.state = { ...this.state, ...change }
    for (const listener of [...this.listeners]) listener(this.state)
  }

  opened(streamId: string, recording = false): void {
    this.set({ phase: 'open', streamId, deviceId: 'usb:BENCH-CAM', recording })
  }
}

/** Answers each encoded frame at once with one chunk; a key when asked. */
export class UcsEncoder implements VideoEncoderLike {
  encodeQueueSize = 0
  state = 'unconfigured'
  constructor(private readonly init: CameraEncoderInit) {}
  configure(): void {
    this.state = 'configured'
  }
  encode(each: VideoFrameLike, options: { keyFrame: boolean }): void {
    const chunk: EncodedChunkLike = {
      type: options.keyFrame ? 'key' : 'delta',
      timestamp: each.timestamp,
      byteLength: 1,
      copyTo: (destination) => destination.set([options.keyFrame ? 1 : 0])
    }
    this.init.output(chunk)
  }
  flush = async (): Promise<void> => undefined
  close(): void {
    this.state = 'closed'
  }
  fail(): void {
    this.init.error(new DOMException('encoder failed'))
  }
}

export interface UcsRig {
  deps: CameraDeps
  sources: UcsSource[]
  senders: UcsSender[]
  encoders: UcsEncoder[]
  advance: (ms: number) => void
}

export let wallMs = WALL_START_MS

/** Puts the wall clock back at its start: each test file calls it before each test. */
export function resetWall(): void {
  wallMs = WALL_START_MS
}

export function rig(): UcsRig {
  const sources: UcsSource[] = []
  const senders: UcsSender[] = []
  const encoders: UcsEncoder[] = []
  const deps: CameraDeps = {
    openSource: vi.fn(async () => {
      const source = new UcsSource()
      sources.push(source)
      return source
    }),
    makeSender: vi.fn((sessionId: string, _projectId: string, stills?: StillSource) => {
      const sender = new UcsSender(sessionId, stills)
      senders.push(sender)
      return sender
    }),
    encoder: {
      makeEncoder: (init) => {
        const encoder = new UcsEncoder(init)
        encoders.push(encoder)
        return encoder
      }
    },
    thumbnail: async (each) =>
      new Uint8ClampedArray(64 * 36 * 4).fill((each as UcsFrame).level ?? 0),
    luma: async (each) => new Uint8Array(64 * 64).fill((each as UcsFrame).level ?? 0),
    now: () => wallMs
  }
  return {
    deps,
    sources,
    senders,
    encoders,
    advance: (ms) => {
      wallMs += ms
    }
  }
}

const channel = (name: string, unit: string): PartViewChannel => ({
  name,
  unit,
  display: 'plot',
  range: null,
  role: null,
  declared: true,
  live: false
})

const part = (id = 'cam'): PartView =>
  ({
    entity_id: id,
    channels: [channel('cam.brightness', '%'), channel('cam.frame_rate', 'Hz')]
  }) as unknown as PartView

interface UcsProps {
  sessionId: string | null
  deviceId: string | null
  partId?: string
}

export function mount(
  test: UcsRig,
  props: UcsProps
): ReturnType<typeof renderHook<ReturnType<typeof useCameraStream>, UcsProps>> {
  return renderHook(
    (current: UcsProps) =>
      useCameraStream({
        projectId: 'p1',
        sessionId: current.sessionId,
        part: part(current.partId),
        deviceId: current.deviceId,
        deps: test.deps
      }),
    { initialProps: props }
  )
}

/** Lets the hook's async tap run between frames (imported `as settle` by the tests). */
export async function settleUcs(): Promise<void> {
  await act(async () => {
    for (let tick = 0; tick < 6; tick += 1) await Promise.resolve()
  })
}
