/**
 * The camera on this computer (SOLUSDEV-330 P5, live-bench.md, the camera window): listing
 * the video inputs, opening one at the bench's size, reading its frames, and the two small
 * reads the frame tap takes of a frame (the centre crop's luma and a thumbnail). Every
 * browser API (`navigator.mediaDevices`, `MediaStreamTrackProcessor`, `createImageBitmap`,
 * `OffscreenCanvas`) comes in as a dependency, so tests run without any of them.
 */
import { SIGNATURE_SIDE, THUMB_HEIGHT, THUMB_WIDTH } from './frameMeasures'

/** Ruling 2: 640 x 360; 15 fps keeps the frame tap and the encoder cheap. */
export const CAMERA_WIDTH = 640
export const CAMERA_HEIGHT = 360
export const CAMERA_FPS = 15
const CS_FPS_MAX = 30
const CS_LISTED_MAX = 16

export interface MediaDeviceInfoLike {
  readonly deviceId: string
  readonly kind: string
  readonly label: string
}

export interface CameraConstraints {
  audio: false
  video: {
    deviceId: { exact: string }
    width: { ideal: number; max: number }
    height: { ideal: number; max: number }
    frameRate: { ideal: number; max: number }
    resizeMode: 'crop-and-scale'
  }
}

/** What the camera code needs of `navigator.mediaDevices`; the real one fits. */
export interface MediaDevicesLike {
  enumerateDevices(): Promise<readonly MediaDeviceInfoLike[]>
  getUserMedia(constraints: CameraConstraints): Promise<MediaStream>
}

export interface LocalCamera {
  deviceId: string
  label: string
}

export interface RectLike {
  x: number
  y: number
  width: number
  height: number
}

export interface PlaneLayoutLike {
  offset: number
  stride: number
}

/** What the bench reads of a `VideoFrame`; a real one fits. */
export interface VideoFrameLike {
  readonly timestamp: number
  readonly format: string | null
  readonly codedWidth: number
  readonly codedHeight: number
  readonly visibleRect: RectLike | null
  allocationSize(options?: { rect?: RectLike }): number
  copyTo(destination: Uint8Array, options?: { rect?: RectLike }): Promise<PlaneLayoutLike[]>
  close(): void
}

export interface FrameReaderLike {
  read(): Promise<ReadableStreamReadResult<VideoFrameLike>>
  cancel(): Promise<void>
}

/** The track's frames, as `new MediaStreamTrackProcessor({ track }).readable` gives them. */
export type FrameReadable = (track: MediaStreamTrack) => { getReader(): FrameReaderLike }

export interface CameraSettings {
  width: number
  height: number
  fps: number
}

export interface CameraSource {
  stream: MediaStream
  track: MediaStreamTrack
  settings(): CameraSettings
  /** Read once: a second iteration yields nothing. Ends at `stop` or when the track ends. */
  frames(): AsyncIterable<VideoFrameLike>
  stop(): void
}

export interface ImageBitmapLike {
  close(): void
}

export interface ThumbnailDeps {
  createImageBitmap: (
    frame: VideoFrameLike,
    options: { resizeWidth: number; resizeHeight: number }
  ) => Promise<ImageBitmapLike>
  makeCanvas: (
    width: number,
    height: number
  ) => {
    getContext(kind: '2d'): {
      drawImage(image: ImageBitmapLike, x: number, y: number): void
      getImageData(x: number, y: number, width: number, height: number): { data: Uint8ClampedArray }
    } | null
  }
}

/** Formats whose first plane is the luma (Y) plane, one byte a pixel. */
const CS_Y_PLANE = new Set(['I420', 'I420A', 'NV12'])
/** Four bytes a pixel: where red, green and blue sit. */
const CS_RGB_ORDER: Readonly<Record<string, readonly [number, number, number]>> = {
  RGBA: [0, 1, 2],
  RGBX: [0, 1, 2],
  BGRA: [2, 1, 0],
  BGRX: [2, 1, 0]
}

export function cameraConstraints(deviceId: string): CameraConstraints {
  return {
    audio: false,
    video: {
      deviceId: { exact: deviceId },
      width: { ideal: CAMERA_WIDTH, max: CAMERA_WIDTH },
      height: { ideal: CAMERA_HEIGHT, max: CAMERA_HEIGHT },
      frameRate: { ideal: CAMERA_FPS, max: CS_FPS_MAX },
      resizeMode: 'crop-and-scale'
    }
  }
}

/** This computer's video inputs, at most 16. */
export async function listCameras(media: MediaDevicesLike): Promise<LocalCamera[]> {
  const devices = await media.enumerateDevices()
  return devices
    .filter((device) => device.kind === 'videoinput')
    .slice(0, CS_LISTED_MAX)
    .map((device) => ({ deviceId: device.deviceId, label: device.label }))
}

function csPositive(value: number | undefined, fallback: number): number {
  return value !== undefined && Number.isFinite(value) && value > 0 ? value : fallback
}

function csBrowserFrames(track: MediaStreamTrack): { getReader(): FrameReaderLike } {
  const Processor = (
    globalThis as {
      MediaStreamTrackProcessor?: new (init: { track: MediaStreamTrack }) => {
        readable: { getReader(): FrameReaderLike }
      }
    }
  ).MediaStreamTrackProcessor
  if (Processor === undefined) throw new Error('This computer cannot read camera frames')
  return new Processor({ track }).readable
}

class CsCameraSource implements CameraSource {
  private reader: FrameReaderLike | null = null
  private stopped = false
  private read = false

  constructor(
    readonly stream: MediaStream,
    readonly track: MediaStreamTrack,
    private readonly readable: FrameReadable
  ) {}

  settings(): CameraSettings {
    const settings = this.track.getSettings()
    return {
      width: csPositive(settings.width, CAMERA_WIDTH),
      height: csPositive(settings.height, CAMERA_HEIGHT),
      fps: csPositive(settings.frameRate, CAMERA_FPS)
    }
  }

  async *frames(): AsyncGenerator<VideoFrameLike, void, undefined> {
    if (this.stopped || this.read) return
    this.read = true
    const reader = this.readable(this.track).getReader()
    this.reader = reader
    while (!this.stopped) {
      const { done, value } = await reader.read()
      if (done) return
      if (this.stopped) {
        value.close()
        return
      }
      yield value
    }
  }

  stop(): void {
    if (this.stopped) return
    this.stopped = true
    this.reader?.cancel().catch(() => undefined)
    for (const track of this.stream.getTracks()) track.stop()
  }
}

/** Opens one camera by its exact device id, capped at the bench's size by the browser. */
export async function openCamera(
  media: MediaDevicesLike,
  deviceId: string,
  readable: FrameReadable = csBrowserFrames
): Promise<CameraSource> {
  const stream = await media.getUserMedia(cameraConstraints(deviceId))
  const track = stream.getVideoTracks()[0]
  if (track === undefined) {
    for (const each of stream.getTracks()) each.stop()
    throw new Error('The camera gave no video track')
  }
  return new CsCameraSource(stream, track, readable)
}

/** The centre crop, at most `SIGNATURE_SIDE` square, on even coordinates (chroma planes). */
function csCentreRect(frame: VideoFrameLike): RectLike | null {
  const visible = frame.visibleRect ?? {
    x: 0,
    y: 0,
    width: frame.codedWidth,
    height: frame.codedHeight
  }
  const even = (value: number): number => Math.floor(value / 2) * 2
  const width = even(Math.min(SIGNATURE_SIDE, visible.width))
  const height = even(Math.min(SIGNATURE_SIDE, visible.height))
  if (width < 2 || height < 2) return null
  const x = even(visible.x + (visible.width - width) / 2)
  const y = even(visible.y + (visible.height - height) / 2)
  return { x, y, width, height }
}

function csLumaOf(r: number, g: number, b: number): number {
  return Math.round(0.299 * r + 0.587 * g + 0.114 * b)
}

/** One luma byte a pixel of the rect's rows, read from one plane. */
function csPlaneLuma(
  bytes: Uint8Array,
  layout: PlaneLayoutLike,
  rect: RectLike,
  order: readonly [number, number, number] | null
): Uint8Array {
  const out = new Uint8Array(rect.width * rect.height)
  const step = order === null ? 1 : 4
  for (let row = 0; row < rect.height; row += 1) {
    const start = layout.offset + row * layout.stride
    for (let col = 0; col < rect.width; col += 1) {
      const at = start + col * step
      out[row * rect.width + col] =
        order === null
          ? bytes[at]
          : csLumaOf(bytes[at + order[0]], bytes[at + order[1]], bytes[at + order[2]])
    }
  }
  return out
}

/** The centre crop's luma (at most 64 x 64 bytes), or null for a format the bench cannot
 * read (the caller then signs the thumbnail instead). */
export async function centreLuma(frame: VideoFrameLike): Promise<Uint8Array | null> {
  const format = frame.format
  if (format === null) return null
  const order = CS_RGB_ORDER[format] ?? null
  if (order === null && !CS_Y_PLANE.has(format)) return null
  const rect = csCentreRect(frame)
  if (rect === null) return null
  const bytes = new Uint8Array(frame.allocationSize({ rect }))
  const layouts = await frame.copyTo(bytes, { rect })
  const layout = layouts[0]
  if (layout === undefined) return null
  return csPlaneLuma(bytes, layout, rect, order)
}

/** One BT.601 luma byte per RGBA pixel. */
export function rgbaLuma(rgba: Uint8ClampedArray): Uint8Array {
  const pixels = Math.floor(rgba.length / 4)
  const out = new Uint8Array(pixels)
  for (let pixel = 0; pixel < pixels; pixel += 1)
    out[pixel] = csLumaOf(rgba[pixel * 4], rgba[pixel * 4 + 1], rgba[pixel * 4 + 2])
  return out
}

/** The frame as a 64 x 36 RGBA thumbnail. The bitmap is closed whatever happens. */
export async function frameThumbnail(
  frame: VideoFrameLike,
  deps: ThumbnailDeps
): Promise<Uint8ClampedArray> {
  const bitmap = await deps.createImageBitmap(frame, {
    resizeWidth: THUMB_WIDTH,
    resizeHeight: THUMB_HEIGHT
  })
  try {
    const context = deps.makeCanvas(THUMB_WIDTH, THUMB_HEIGHT).getContext('2d')
    if (context === null) throw new Error('The thumbnail canvas has no 2D context')
    context.drawImage(bitmap, 0, 0)
    return context.getImageData(0, 0, THUMB_WIDTH, THUMB_HEIGHT).data
  } finally {
    bitmap.close()
  }
}

/** The thumbnail's browser half: `createImageBitmap` and `OffscreenCanvas`. */
export function browserThumbnailDeps(): ThumbnailDeps {
  return {
    createImageBitmap: (frame, options) =>
      createImageBitmap(frame as unknown as ImageBitmapSource, options),
    makeCanvas: (width, height) =>
      new OffscreenCanvas(width, height) as unknown as ReturnType<ThumbnailDeps['makeCanvas']>
  }
}
