/**
 * The app's stills (SOLUSDEV-330 P7, bench-sessions.md §15.3 "Stills for SOL"): the camera's
 * last three, kept in memory only from the frame tap at 1 Hz, sent only in answer to the
 * server's `still` request. Browser APIs come in as dependencies, so tests run without them.
 */
import {
  CAMERA_HEIGHT,
  CAMERA_WIDTH,
  type ImageBitmapLike,
  type ThumbnailDeps,
  type VideoFrameLike
} from './cameraSource'

export const STILL_FRAME_VERSION = 2
export const STILL_HEADER_BYTES = 26
export const STILL_WIRE_MAX_BYTES = 256 * 1024
export const STILL_RING_SIZE = 3
export const STILL_RING_HZ = 1
export const STILL_ANSWERS_PER_SECOND = 4
/** The oldest still an answer carries: the server's `STILL_MAX_AGE_S` (5 s, look_types.py) less
 * a 0.5 s margin. The server refuses an older one and counts it toward closing the socket 4429. */
export const STILL_MAX_AGE_US = 4_500_000
/** A `next` request's wait for a tapped frame; the server's request is open 2 s. */
export const STILL_NEXT_WAIT_MS = 1_500

const SR_QUALITY = 0.75
const SR_QUALITY_SMALL = 0.5
const SR_SIZES = new Set([
  `${CAMERA_WIDTH}x${CAMERA_HEIGHT}`,
  `${CAMERA_WIDTH / 2}x${CAMERA_HEIGHT / 2}`
])
const SR_UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const SR_ID_BYTES = 16

export interface StillShot {
  captureUs: number
  jpeg: Uint8Array
  width: number
  height: number
}

interface SrCanvas {
  getContext(kind: '2d'): { drawImage(image: ImageBitmapLike, x: number, y: number): void } | null
  convertToBlob(options: {
    type: 'image/jpeg'
    quality: number
  }): Promise<{ arrayBuffer(): Promise<ArrayBuffer> }>
}

export interface StillEncodeDeps {
  createImageBitmap: ThumbnailDeps['createImageBitmap']
  makeCanvas: (width: number, height: number) => SrCanvas
}

/** The server's `still` message, checked. */
export interface StillRequest {
  requestId: string
  mode: 'ring' | 'next'
  atUs: number
  count: number
  maxWidth: number
  maxHeight: number
}

/** What a sender answers a still request from: the kept stills, and the next tapped frame. */
export interface StillSource {
  ring(atUs: number, count: number): StillShot[]
  next(maxWidth: number, maxHeight: number): Promise<StillShot | null>
}

const srWhole = (value: unknown): value is number =>
  typeof value === 'number' && Number.isSafeInteger(value) && value >= 0

const srMode = (value: unknown): StillRequest['mode'] | null =>
  value === 'ring' || value === 'next' ? value : null

const srCount = (value: unknown): value is number =>
  srWhole(value) && value >= 1 && value <= STILL_RING_SIZE

/** The `still` message's fields, or null for any out of bounds (the socket then closes 4400). */
export function stillRequestOf(frame: Readonly<Record<string, unknown>>): StillRequest | null {
  const { request_id: requestId, at_us: atUs, count, max_width: width, max_height: height } = frame
  const mode = srMode(frame.mode)
  if (typeof requestId !== 'string' || !SR_UUID.test(requestId) || !srWhole(atUs)) return null
  if (mode === null || !srCount(count)) return null
  if (!srWhole(width) || !srWhole(height) || !SR_SIZES.has(`${width}x${height}`)) return null
  return { requestId, mode, atUs, count, maxWidth: width, maxHeight: height }
}

interface SrKept {
  shot: StillShot
  /** When it was kept, on the keeper's monotonic clock (ms). */
  keptMs: number
}

/** The kept stills: the last `STILL_RING_SIZE`, the oldest out, each with when it was kept. */
export class StillRing {
  private kept: readonly SrKept[] = []

  add(shot: StillShot, keptMs = 0): void {
    this.kept = [...this.kept, { shot, keptMs }].slice(-STILL_RING_SIZE)
  }

  /** At most `count` of those kept at or after `keptSinceMs`, nearest `atUs` first; equally
   * near, the earlier first. */
  nearest(atUs: number, count: number, keptSinceMs = Number.NEGATIVE_INFINITY): StillShot[] {
    const far = (shot: StillShot): number => Math.abs(shot.captureUs - atUs)
    return this.kept
      .filter((each) => each.keptMs >= keptSinceMs)
      .map((each) => each.shot)
      .sort((a, b) => far(a) - far(b) || a.captureUs - b.captureUs)
      .slice(0, Math.max(0, count))
  }

  clear(): void {
    this.kept = []
  }
}

type SrSize = Pick<StillShot, 'width' | 'height'>

function srFit(frame: VideoFrameLike, maxWidth: number, maxHeight: number): SrSize | null {
  const width = frame.visibleRect?.width ?? frame.codedWidth
  const height = frame.visibleRect?.height ?? frame.codedHeight
  if (!(width > 0 && height > 0)) return null
  const scale = Math.min(1, maxWidth / width, maxHeight / height)
  const side = (value: number): number => Math.max(1, Math.round(value * scale))
  return { width: side(width), height: side(height) }
}

async function srJpeg(canvas: SrCanvas, quality: number): Promise<Uint8Array> {
  const blob = await canvas.convertToBlob({ type: 'image/jpeg', quality })
  return new Uint8Array(await blob.arrayBuffer())
}

/** The frame as a JPEG fit to `maxWidth x maxHeight` (aspect kept, never upscaled) at 0.75,
 * again at 0.5 when over `STILL_WIRE_MAX_BYTES`; null when still over or on any failure. Its
 * `captureUs` is the frame's own time. The bitmap is closed whatever happens; the frame is not. */
export async function encodeStill(
  frame: VideoFrameLike,
  maxWidth: number,
  maxHeight: number,
  deps: StillEncodeDeps
): Promise<StillShot | null> {
  const fit = srFit(frame, maxWidth, maxHeight)
  if (fit === null) return null
  const { width, height } = fit
  let bitmap: ImageBitmapLike | null = null
  try {
    bitmap = await deps.createImageBitmap(frame, { resizeWidth: width, resizeHeight: height })
    const canvas = deps.makeCanvas(width, height)
    const context = canvas.getContext('2d')
    if (context === null) return null
    context.drawImage(bitmap, 0, 0)
    const first = await srJpeg(canvas, SR_QUALITY)
    const jpeg =
      first.byteLength > STILL_WIRE_MAX_BYTES ? await srJpeg(canvas, SR_QUALITY_SMALL) : first
    return jpeg.byteLength > STILL_WIRE_MAX_BYTES
      ? null
      : { captureUs: frame.timestamp, jpeg, width, height }
  } catch {
    return null
  } finally {
    bitmap?.close()
  }
}

/** One still as 1.6's version-2 binary frame: version, index, the request id's 16 bytes, the
 * capture time as a big-endian signed 64-bit count of microseconds, then the JPEG. */
export function stillFrame(requestId: string, index: number, shot: StillShot): ArrayBuffer {
  if (!SR_UUID.test(requestId)) throw new Error('Invalid request id for a still')
  if (!Number.isInteger(index) || index < 0 || index >= STILL_RING_SIZE)
    throw new Error('Invalid index for a still')
  if (!srWhole(shot.captureUs)) throw new Error('Invalid capture time for a still')
  const buffer = new ArrayBuffer(STILL_HEADER_BYTES + shot.jpeg.byteLength)
  const view = new DataView(buffer)
  view.setUint8(0, STILL_FRAME_VERSION)
  view.setUint8(1, index)
  const hex = requestId.replace(/-/g, '')
  for (let at = 0; at < SR_ID_BYTES; at += 1)
    view.setUint8(2 + at, Number.parseInt(hex.slice(at * 2, at * 2 + 2), 16))
  view.setBigInt64(2 + SR_ID_BYTES, BigInt(shot.captureUs))
  new Uint8Array(buffer, STILL_HEADER_BYTES).set(shot.jpeg)
  return buffer
}

/** The stills' browser half: `createImageBitmap` and `OffscreenCanvas`. */
export function browserStillDeps(): StillEncodeDeps {
  return {
    createImageBitmap: (frame, options) =>
      createImageBitmap(frame as unknown as ImageBitmapSource, options),
    makeCanvas: (width, height) => new OffscreenCanvas(width, height) as unknown as SrCanvas
  }
}
