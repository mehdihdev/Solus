// SOLUSDEV-330 P5-09: the camera's H.264 encoder (1.13), over a fake `VideoEncoder`.
import { describe, expect, it, vi } from 'vitest'
import {
  KEY_EVERY_US,
  VIDEO_BITRATE,
  createCameraEncoder,
  type CameraEncoderInit,
  type EncodedChunkLike,
  type VideoEncoderLike
} from './cameraEncoder'
import type { VideoFrameLike } from './cameraSource'

class FakeEncoder implements VideoEncoderLike {
  encodeQueueSize = 0
  state = 'unconfigured'
  configured: unknown = null
  readonly encoded: { timestamp: number; keyFrame: boolean }[] = []
  readonly flush = vi.fn(async () => undefined)
  readonly close = vi.fn(() => {
    this.state = 'closed'
  })

  constructor(readonly init: CameraEncoderInit) {}

  configure(config: unknown): void {
    this.configured = config
    this.state = 'configured'
  }

  encode(frame: VideoFrameLike, options: { keyFrame: boolean }): void {
    this.encoded.push({ timestamp: frame.timestamp, keyFrame: options.keyFrame })
  }

  /** The encoder answers the frame it was given, as one chunk of `bytes`. */
  emit(timestamp: number, key: boolean, bytes: number[]): void {
    const chunk: EncodedChunkLike = {
      type: key ? 'key' : 'delta',
      timestamp,
      byteLength: bytes.length,
      copyTo: (destination) => destination.set(bytes)
    }
    this.init.output(chunk)
  }
}

const frame = (timestamp: number): VideoFrameLike => ({
  timestamp,
  format: 'I420',
  codedWidth: 640,
  codedHeight: 360,
  visibleRect: null,
  allocationSize: () => 0,
  copyTo: async () => [],
  close: vi.fn()
})

function rig(): {
  encoder: () => FakeEncoder
  units: { key: boolean; captureUs: number; data: Uint8Array }[]
  failed: ReturnType<typeof vi.fn>
  camera: ReturnType<typeof createCameraEncoder>
} {
  let made: FakeEncoder | null = null
  const units: { key: boolean; captureUs: number; data: Uint8Array }[] = []
  const failed = vi.fn()
  const camera = createCameraEncoder(
    {
      makeEncoder: (init) => {
        made = new FakeEncoder(init)
        return made
      }
    },
    { width: 640, height: 360, fps: 15 },
    (unit) => units.push(unit),
    failed
  )
  return { encoder: () => made!, units, failed, camera }
}

describe('createCameraEncoder', () => {
  it('configures H.264 constrained baseline, Annex B, real time, 1 Mbit/s', () => {
    const { encoder } = rig()
    expect(encoder().configured).toEqual({
      codec: 'avc1.42E01F',
      width: 640,
      height: 360,
      bitrate: VIDEO_BITRATE,
      framerate: 15,
      latencyMode: 'realtime',
      avc: { format: 'annexb' }
    })
    expect(VIDEO_BITRATE).toBe(1_000_000)
  })

  it('asks for a key frame first and then every second of capture time', () => {
    const { encoder, camera } = rig()
    const base = 1_700_000_000_000_000
    for (let index = 0; index < 32; index += 1) camera.encode(frame(index), base + index * 66_667)
    const keys = encoder()
      .encoded.filter((each) => each.keyFrame)
      .map((each) => each.timestamp)
    expect(keys).toEqual([0, 15, 30])
    expect(KEY_EVERY_US).toBe(1_000_000)
  })

  it('skips a frame while two are queued, and asks the key again on the next', () => {
    const { encoder, camera } = rig()
    encoder().encodeQueueSize = 2
    camera.encode(frame(0), 1_000)
    expect(encoder().encoded).toEqual([])
    encoder().encodeQueueSize = 1
    camera.encode(frame(1), 2_000)
    expect(encoder().encoded).toEqual([{ timestamp: 1, keyFrame: true }])
  })

  it('gives each unit its key flag, capture time and bytes', () => {
    const { encoder, units, camera } = rig()
    camera.encode(frame(10), 5_000_000)
    camera.encode(frame(20), 5_066_667)
    encoder().emit(10, true, [0, 0, 0, 1, 0x67])
    encoder().emit(20, false, [0, 0, 0, 1, 0x41])
    expect(units).toEqual([
      { key: true, captureUs: 5_000_000, data: Uint8Array.from([0, 0, 0, 1, 0x67]) },
      { key: false, captureUs: 5_066_667, data: Uint8Array.from([0, 0, 0, 1, 0x41]) }
    ])
  })

  it('drops a chunk whose frame it never encoded', () => {
    const { encoder, units } = rig()
    encoder().emit(99, true, [1])
    expect(units).toEqual([])
  })
})

describe('createCameraEncoder: failures and close', () => {
  it('an encoder error calls onFailed once and later frames are not encoded', () => {
    const { encoder, failed, camera } = rig()
    camera.encode(frame(0), 1_000)
    encoder().init.error(new DOMException('encode failed'))
    encoder().init.error(new DOMException('again'))
    camera.encode(frame(1), 2_000)
    expect(failed).toHaveBeenCalledTimes(1)
    expect(encoder().encoded).toHaveLength(1)
    expect(encoder().close).toHaveBeenCalled()
  })

  it('an encode that throws fails the encoder once', () => {
    const { encoder, failed, camera } = rig()
    encoder().encode = () => {
      throw new Error('bad frame')
    }
    camera.encode(frame(0), 1_000)
    camera.encode(frame(1), 2_000)
    expect(failed).toHaveBeenCalledTimes(1)
  })

  it('a configuration the encoder refuses fails at once', () => {
    const failed = vi.fn()
    const camera = createCameraEncoder(
      {
        makeEncoder: () => {
          throw new Error('not supported')
        }
      },
      { width: 640, height: 360, fps: 15 },
      () => undefined,
      failed
    )
    camera.encode(frame(0), 1_000)
    expect(failed).toHaveBeenCalledTimes(1)
  })

  it('close flushes, closes once, and later frames and chunks are ignored', async () => {
    const { encoder, units, camera } = rig()
    camera.encode(frame(0), 1_000)
    await camera.close()
    await camera.close()
    camera.encode(frame(1), 2_000)
    encoder().emit(0, true, [1])
    expect(encoder().flush).toHaveBeenCalledTimes(1)
    expect(encoder().close).toHaveBeenCalledTimes(1)
    expect(encoder().encoded).toHaveLength(1)
    expect(units).toEqual([])
  })

  it('a flush that fails still closes', async () => {
    const { encoder, camera } = rig()
    encoder().flush.mockRejectedValueOnce(new Error('flush failed'))
    await camera.close()
    expect(encoder().close).toHaveBeenCalledTimes(1)
  })

  // Entry 19: a retired encoder never reports, even while its flush is still running.
  it('an error once its close has begun does not call onFailed', async () => {
    const { encoder, failed, camera } = rig()
    let release = (): void => undefined
    encoder().flush.mockImplementationOnce(
      () => new Promise<undefined>((resolve) => (release = () => resolve(undefined)))
    )
    const closing = camera.close()
    encoder().init.error(new DOMException('encoding failed'))
    release()
    await closing
    expect(failed).not.toHaveBeenCalled()
    expect(encoder().close).toHaveBeenCalledTimes(1)
  })
})
