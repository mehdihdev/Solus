/**
 * A recorded camera's decoder (SOLUSDEV-330 P5, spec 1.15): H.264 constrained baseline in Annex B,
 * configured with no description (each key unit carries its own parameter sets). Units are fed
 * from a key unit, each once; decoded frames wait, at most 64, and the one nearest the asked time
 * is drawn; the ones before it are closed. A seek resets the decoder, which then waits for a key
 * unit again. The `VideoDecoder` is injected, so tests run without one.
 *
 * P6 (spec 1.15, 1.19): a converted recording's JPEG or PNG unit is one picture, re-encoded by the
 * converter. It is decoded, one at a time and in order, through the injected
 * `createImageBitmap(new Blob([bytes], { type }))` and made a frame (`new VideoFrame(bitmap)`), so
 * it waits and is drawn as a decoded frame is. Never an object URL; a picture that does not decode
 * is skipped.
 */
import type { ImageBitmapLike, VideoFrameLike } from './cameraSource'
import type { RecordedCodec, RecordedUnit } from './recordedFrames'

export interface DecoderChunkLike {
  type: 'key' | 'delta'
  /** The unit's capture time, µs since the Unix epoch. */
  timestamp: number
  data: Uint8Array
}

export interface VideoDecoderInitLike {
  output: (frame: VideoFrameLike) => void
  error: (error: DOMException) => void
}

/** What the replay needs of a `VideoDecoder`; the browser's, wrapped, fits. */
export interface VideoDecoderLike {
  readonly state: string
  configure(config: { codec: string }): void
  decode(chunk: DecoderChunkLike): void
  flush(): Promise<void>
  reset(): void
  close(): void
}

export interface RecordedVideoDeps {
  makeDecoder: (init: VideoDecoderInitLike) => VideoDecoderLike
  /** A JPEG or PNG picture's bitmap: the browser's `createImageBitmap` of a typed `Blob`. */
  createImageBitmap?: (picture: Blob) => Promise<ImageBitmapLike>
  /** The bitmap as a frame at `timestampUs` (the browser's `new VideoFrame(bitmap)`). */
  frameOfBitmap?: (bitmap: ImageBitmapLike, timestampUs: number) => VideoFrameLike
}

export interface RecordedVideo {
  /** Decodes the units after the last one fed, from a key unit. */
  feed(units: readonly RecordedUnit[]): void
  /** Draws the decoded frame nearest `atUs` (now, or once one arrives). */
  show(atUs: number): void
  /** A seek: forgets every frame and waits for a key unit. */
  reset(): void
  close(): void
}

const RV_CONFIG = { codec: 'avc1.42E01F' }
const RV_FRAMES_MAX = 64

const rvChunk = (unit: RecordedUnit): DecoderChunkLike => ({
  type: unit.key ? 'key' : 'delta',
  timestamp: unit.captureUs,
  data: unit.data
})

function rvShut(decoder: VideoDecoderLike | null): void {
  if (decoder === null || decoder.state === 'closed') return
  try {
    decoder.close()
  } catch {
    // A decoder that cannot close is already gone.
  }
}

const RV_PICTURE_TYPES: Partial<Record<RecordedCodec, string>> = {
  jpeg: 'image/jpeg',
  png: 'image/png'
}

/** A picture's MIME type, else null (an H.264 unit). */
const rvPictureType = (unit: RecordedUnit): string | null =>
  RV_PICTURE_TYPES[unit.codec ?? 'h264'] ?? null

/** One picture as a frame at its capture time; throws when it does not decode. */
async function rvPictureFrame(
  deps: RecordedVideoDeps,
  unit: RecordedUnit,
  type: string
): Promise<VideoFrameLike> {
  const { createImageBitmap: decode, frameOfBitmap } = deps
  if (decode === undefined || frameOfBitmap === undefined) throw new Error('no picture decoder')
  const bitmap = await decode(new Blob([unit.data.slice()], { type }))
  try {
    return frameOfBitmap(bitmap, unit.captureUs)
  } finally {
    bitmap.close()
  }
}

/** The index of the frame nearest `atUs`; frames are in time order. */
function rvNearest(frames: readonly VideoFrameLike[], atUs: number): number {
  let best = 0
  frames.forEach((frame, i) => {
    if (Math.abs(frame.timestamp - atUs) < Math.abs(frames[best].timestamp - atUs)) best = i
  })
  return best
}

class RvVideo implements RecordedVideo {
  private decoder: VideoDecoderLike | null = null
  private frames: VideoFrameLike[] = []
  private drawn: VideoFrameLike | null = null
  private wantUs: number | null = null
  private lastFedUs = Number.NEGATIVE_INFINITY
  private needKey = true
  private failed = false
  private closed = false
  /** Pictures decode one at a time, in order; a seek moves to a new generation. */
  private pictures: Promise<void> = Promise.resolve()
  private generation = 0

  constructor(
    private readonly deps: RecordedVideoDeps,
    private readonly draw: (frame: VideoFrameLike) => void,
    private readonly onFailed: () => void
  ) {
    try {
      this.decoder = deps.makeDecoder({
        output: (frame) => this.output(frame),
        error: () => this.fail()
      })
      this.decoder.configure(RV_CONFIG)
    } catch {
      this.fail()
    }
  }

  feed(units: readonly RecordedUnit[]): void {
    const decoder = this.decoder
    if (decoder === null || this.failed || this.closed) return
    try {
      for (const unit of units) this.feedOne(decoder, unit)
    } catch {
      this.fail()
    }
  }

  show(atUs: number): void {
    this.wantUs = atUs
    this.showNearest()
  }

  reset(): void {
    this.generation += 1
    this.dropFrames()
    this.needKey = true
    this.lastFedUs = Number.NEGATIVE_INFINITY
    this.wantUs = null
    const decoder = this.decoder
    if (decoder === null || this.failed || this.closed) return
    try {
      decoder.reset()
      decoder.configure(RV_CONFIG)
    } catch {
      this.fail()
    }
  }

  close(): void {
    if (this.closed) return
    this.closed = true
    this.dropFrames()
    rvShut(this.decoder)
  }

  private feedOne(decoder: VideoDecoderLike, unit: RecordedUnit): void {
    if (unit.captureUs <= this.lastFedUs) return
    const type = rvPictureType(unit)
    if (type !== null) return this.feedPicture(unit, type)
    if (this.needKey && !unit.key) return
    this.needKey = false
    this.lastFedUs = unit.captureUs
    decoder.decode(rvChunk(unit))
  }

  /** Queues one picture after the ones before it; one that does not decode is skipped. */
  private feedPicture(unit: RecordedUnit, type: string): void {
    if (this.deps.createImageBitmap === undefined || this.deps.frameOfBitmap === undefined) {
      this.fail()
      return
    }
    this.lastFedUs = unit.captureUs
    const generation = this.generation
    const current = (): boolean => generation === this.generation && !this.failed && !this.closed
    this.pictures = this.pictures.then(async () => {
      if (!current()) return
      try {
        const frame = await rvPictureFrame(this.deps, unit, type)
        if (current()) this.output(frame)
        else frame.close()
      } catch {
        // A picture that does not decode is skipped: the last one stays drawn.
      }
    })
  }

  private output(frame: VideoFrameLike): void {
    if (this.closed) {
      frame.close()
      return
    }
    const kept = [...this.frames, frame]
    while (kept.length > RV_FRAMES_MAX) kept.shift()?.close()
    this.frames = kept
    this.showNearest()
  }

  private showNearest(): void {
    if (this.wantUs === null || this.frames.length === 0) return
    const index = rvNearest(this.frames, this.wantUs)
    const frame = this.frames[index]
    this.frames.slice(0, index).forEach((old) => old.close())
    this.frames = this.frames.slice(index)
    if (frame === this.drawn) return
    this.drawn = frame
    try {
      this.draw(frame)
    } catch {
      // A canvas that cannot draw leaves the last picture.
    }
  }

  private dropFrames(): void {
    this.frames.forEach((frame) => frame.close())
    this.frames = []
    this.drawn = null
  }

  private fail(): void {
    if (this.failed) return
    this.failed = true
    this.dropFrames()
    rvShut(this.decoder)
    this.onFailed()
  }
}

/** One decoder for one camera's replay. */
export function createRecordedVideo(
  deps: RecordedVideoDeps,
  draw: (frame: VideoFrameLike) => void,
  onFailed: () => void = () => undefined
): RecordedVideo {
  return new RvVideo(deps, draw, onFailed)
}

/** Decodes one picture and draws it (a strip slot); false when nothing was drawn. */
async function rvDrawPicture(
  deps: RecordedVideoDeps,
  unit: RecordedUnit,
  type: string,
  draw: (frame: VideoFrameLike) => void
): Promise<boolean> {
  let frame: VideoFrameLike | null = null
  try {
    frame = await rvPictureFrame(deps, unit, type)
    draw(frame)
    return true
  } catch {
    return false
  } finally {
    frame?.close()
  }
}

/** Decodes one key unit and draws its frame (a strip slot); false when nothing was drawn. */
export async function decodeKeyFrame(
  deps: RecordedVideoDeps,
  unit: RecordedUnit,
  draw: (frame: VideoFrameLike) => void
): Promise<boolean> {
  if (!unit.key) return false
  const type = rvPictureType(unit)
  if (type !== null) return rvDrawPicture(deps, unit, type, draw)
  let drawn = false
  let decoder: VideoDecoderLike | null = null
  const output = (frame: VideoFrameLike): void => {
    try {
      if (!drawn) draw(frame)
      drawn = true
    } catch {
      // Drawn as nothing: the slot stays empty.
    } finally {
      frame.close()
    }
  }
  try {
    decoder = deps.makeDecoder({ output, error: () => undefined })
    decoder.configure(RV_CONFIG)
    decoder.decode(rvChunk(unit))
    await decoder.flush()
  } catch {
    return false
  } finally {
    rvShut(decoder)
  }
  return drawn
}

/** The browser's picture decode: a typed `Blob`'s bitmap, made a `VideoFrame` at its time. */
const rvBrowserPictures: Pick<RecordedVideoDeps, 'createImageBitmap' | 'frameOfBitmap'> = {
  createImageBitmap: (blob) => globalThis.createImageBitmap(blob),
  frameOfBitmap: (bitmap, timestampUs) => {
    const Frame = globalThis.VideoFrame
    if (Frame === undefined) throw new Error('no VideoFrame')
    const image = bitmap as unknown as CanvasImageSource
    return new Frame(image, { timestamp: timestampUs }) as unknown as VideoFrameLike
  }
}

/** The browser's `VideoDecoder`, wrapped; one that does not exist throws when made. */
export function browserRecordedVideoDeps(): RecordedVideoDeps {
  return {
    ...rvBrowserPictures,
    makeDecoder: (init) => {
      const Decoder = globalThis.VideoDecoder
      const Chunk = globalThis.EncodedVideoChunk
      if (Decoder === undefined || Chunk === undefined) throw new Error('no VideoDecoder')
      const decoder = new Decoder({
        output: (frame) => init.output(frame as unknown as VideoFrameLike),
        error: init.error
      })
      return {
        get state() {
          return decoder.state
        },
        configure: (config) => decoder.configure(config),
        decode: (chunk) => decoder.decode(new Chunk(chunk)),
        flush: () => decoder.flush(),
        reset: () => decoder.reset(),
        close: () => decoder.close()
      }
    }
  }
}
