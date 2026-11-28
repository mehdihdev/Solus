/**
 * The camera's encoder (SOLUSDEV-330 P5, bench-sessions.md §15): H.264 constrained baseline
 * in Annex B at 1 Mbit/s (ruling 2), a key frame first and then every second of capture time,
 * so a recording can start at any second. The `VideoEncoder` is injected; the caller closes
 * its frames (the encoder clones what it keeps).
 */
import type { CameraSettings, VideoFrameLike } from './cameraSource'
import type { MediaUnit } from './mediaSender'

export const VIDEO_BITRATE = 1_000_000
export const KEY_EVERY_US = 1_000_000
/** Frames waiting in the encoder past which a frame is skipped. */
const CE_QUEUE_MAX = 2
/** Frames encoded whose chunk has not come back, past which the oldest is forgotten. */
const CE_PENDING_MAX = 16
const CE_CODEC = 'avc1.42E01F'

export interface EncodedChunkLike {
  readonly type: 'key' | 'delta'
  readonly timestamp: number
  readonly byteLength: number
  copyTo(destination: Uint8Array): void
}

export interface CameraEncoderInit {
  output: (chunk: EncodedChunkLike) => void
  error: (error: DOMException) => void
}

export interface CameraEncoderConfig {
  codec: string
  width: number
  height: number
  bitrate: number
  framerate: number
  latencyMode: 'realtime'
  avc: { format: 'annexb' }
}

/** What the camera needs of a `VideoEncoder`; a real one fits. */
export interface VideoEncoderLike {
  readonly encodeQueueSize: number
  readonly state: string
  configure(config: CameraEncoderConfig): void
  encode(frame: VideoFrameLike, options: { keyFrame: boolean }): void
  flush(): Promise<void>
  close(): void
}

export interface CameraEncoderDeps {
  makeEncoder: (init: CameraEncoderInit) => VideoEncoderLike
}

export interface CameraEncoder {
  encode(frame: VideoFrameLike, captureUs: number): void
  close(): Promise<void>
}

class CeEncoder implements CameraEncoder {
  private encoder: VideoEncoderLike | null = null
  private failed = false
  /** Set when `close` begins: a retired encoder never reports a failure. */
  private closing = false
  private closed = false
  private lastKeyUs: number | null = null
  /** A frame's timestamp to its capture time, until its chunk comes back. */
  private pending = new Map<number, number>()

  constructor(
    deps: CameraEncoderDeps,
    size: CameraSettings,
    private readonly onUnit: (unit: MediaUnit) => void,
    private readonly onFailed: () => void
  ) {
    try {
      const encoder = deps.makeEncoder({
        output: (chunk) => this.output(chunk),
        error: () => this.fail()
      })
      this.encoder = encoder
      encoder.configure({
        codec: CE_CODEC,
        width: size.width,
        height: size.height,
        bitrate: VIDEO_BITRATE,
        framerate: size.fps,
        latencyMode: 'realtime',
        avc: { format: 'annexb' }
      })
    } catch {
      this.fail()
    }
  }

  encode(frame: VideoFrameLike, captureUs: number): void {
    const encoder = this.encoder
    if (encoder === null || this.failed || this.closed) return
    if (encoder.encodeQueueSize >= CE_QUEUE_MAX) return
    const keyFrame = this.lastKeyUs === null || captureUs - this.lastKeyUs >= KEY_EVERY_US
    // Remembered first: an encoder may answer within `encode`.
    this.remember(frame.timestamp, captureUs)
    try {
      encoder.encode(frame, { keyFrame })
    } catch {
      this.fail()
      return
    }
    if (keyFrame) this.lastKeyUs = captureUs
  }

  async close(): Promise<void> {
    if (this.closed || this.closing) return
    this.closing = true
    const encoder = this.encoder
    if (encoder !== null && !this.failed && encoder.state === 'configured')
      await encoder.flush().catch(() => undefined)
    this.closed = true
    this.pending = new Map()
    this.shut()
  }

  private remember(timestamp: number, captureUs: number): void {
    const next = new Map(this.pending)
    next.set(timestamp, captureUs)
    while (next.size > CE_PENDING_MAX) next.delete(next.keys().next().value as number)
    this.pending = next
  }

  private output(chunk: EncodedChunkLike): void {
    const captureUs = this.pending.get(chunk.timestamp)
    if (this.closed || captureUs === undefined) return
    const next = new Map(this.pending)
    next.delete(chunk.timestamp)
    this.pending = next
    const data = new Uint8Array(chunk.byteLength)
    chunk.copyTo(data)
    this.onUnit({ key: chunk.type === 'key', captureUs, data })
  }

  private fail(): void {
    if (this.failed || this.closing) return
    this.failed = true
    this.shut()
    this.onFailed()
  }

  private shut(): void {
    const encoder = this.encoder
    if (encoder === null || encoder.state === 'closed') return
    try {
      encoder.close()
    } catch {
      // An encoder that cannot close is already gone.
    }
  }
}

/** One encoder for one recording of one stream; a new one starts with a key frame. */
export function createCameraEncoder(
  deps: CameraEncoderDeps,
  size: CameraSettings,
  onUnit: (unit: MediaUnit) => void,
  onFailed: () => void
): CameraEncoder {
  return new CeEncoder(deps, size, onUnit, onFailed)
}
