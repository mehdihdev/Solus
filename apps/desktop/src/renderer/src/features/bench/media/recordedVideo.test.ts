// SOLUSDEV-330 P5-16: a recorded camera's decoder (spec 1.15). With a fake `VideoDecoder`: it is
// configured for H.264 constrained baseline in Annex B with no description; units are fed from
// a key unit, each once; the frame nearest the asked time is drawn; a seek resets the decoder and
// waits for a key again; close closes the decoder and every frame it holds. One key unit decodes
// to one drawn frame for a strip slot.
import { describe, expect, it, vi } from 'vitest'
import type { VideoFrameLike } from './cameraSource'
import type { RecordedUnit } from './recordedFrames'
import {
  createRecordedVideo,
  decodeKeyFrame,
  type DecoderChunkLike,
  type VideoDecoderInitLike,
  type VideoDecoderLike
} from './recordedVideo'

interface FakeFrame extends VideoFrameLike {
  closed: boolean
}

function frame(timestamp: number): FakeFrame {
  const made = {
    timestamp,
    format: 'I420',
    codedWidth: 640,
    codedHeight: 360,
    visibleRect: null,
    closed: false,
    allocationSize: () => 0,
    copyTo: async () => [],
    close: () => {
      made.closed = true
    }
  }
  return made
}

class FakeDecoder implements VideoDecoderLike {
  state = 'unconfigured'
  configured: unknown[] = []
  decoded: DecoderChunkLike[] = []
  resets = 0
  frames: FakeFrame[] = []
  /** Answers each decoded chunk with its frame at once, unless held. */
  hold = false

  constructor(readonly init: VideoDecoderInitLike) {}

  configure(config: unknown): void {
    this.state = 'configured'
    this.configured.push(config)
  }

  decode(chunk: DecoderChunkLike): void {
    this.decoded.push(chunk)
    if (!this.hold) this.emit(chunk.timestamp)
  }

  emit(timestamp: number): FakeFrame {
    const made = frame(timestamp)
    this.frames.push(made)
    this.init.output(made)
    return made
  }

  flush = vi.fn(async () => undefined)

  reset(): void {
    this.resets += 1
    this.state = 'unconfigured'
  }

  close(): void {
    this.state = 'closed'
  }
}

interface DecodeRig {
  video: ReturnType<typeof createRecordedVideo>
  draw: ReturnType<typeof vi.fn<(frame: VideoFrameLike) => void>>
  onFailed: ReturnType<typeof vi.fn>
  decoder: () => FakeDecoder
}

function setup(): DecodeRig {
  const decoders: FakeDecoder[] = []
  const draw = vi.fn<(frame: VideoFrameLike) => void>()
  const onFailed = vi.fn()
  const video = createRecordedVideo(
    {
      makeDecoder: (init) => {
        const made = new FakeDecoder(init)
        decoders.push(made)
        return made
      }
    },
    draw,
    onFailed
  )
  return { video, draw, onFailed, decoder: () => decoders[0] }
}

const unit = (captureUs: number, key = false): RecordedUnit => ({
  key,
  captureUs,
  data: new Uint8Array([0, 0, 1, key ? 0x65 : 0x41, 1])
})
const drawnAt = (draw: ReturnType<typeof vi.fn>): number[] =>
  draw.mock.calls.map(([f]) => (f as VideoFrameLike).timestamp)

describe('createRecordedVideo', () => {
  it('configures H.264 baseline with no description', () => {
    const { decoder } = setup()
    expect(decoder().configured).toEqual([{ codec: 'avc1.42E01F' }])
  })

  it('feeds from the key unit, each unit once, with its capture time and type', () => {
    const { video, decoder } = setup()
    video.feed([unit(900), unit(1000, true), unit(1066), unit(1133)])
    video.feed([unit(1000, true), unit(1066), unit(1133), unit(1200)])

    expect(decoder().decoded.map((c) => [c.type, c.timestamp])).toEqual([
      ['key', 1000],
      ['delta', 1066],
      ['delta', 1133],
      ['delta', 1200]
    ])
  })

  it('shows the frame nearest the asked time, once, and closes the ones before it', () => {
    const { video, decoder, draw } = setup()
    video.feed([unit(1000, true), unit(1066), unit(1133), unit(1200)])
    video.show(1140)
    video.show(1150)

    expect(drawnAt(draw)).toEqual([1133])
    expect(decoder().frames.map((f) => f.closed)).toEqual([true, true, false, false])
    video.show(1190)
    expect(drawnAt(draw)).toEqual([1133, 1200])
  })

  it('draws a frame that comes after the ask once it arrives', () => {
    const { video, decoder, draw } = setup()
    decoder().hold = true
    video.feed([unit(1000, true)])
    video.show(1010)
    expect(draw).not.toHaveBeenCalled()
    decoder().emit(1000)
    expect(drawnAt(draw)).toEqual([1000])
  })
})

describe('createRecordedVideo: seek, close and failure', () => {
  it('on a seek resets the decoder, closes its frames and waits for a key again', () => {
    const { video, decoder } = setup()
    video.feed([unit(1000, true), unit(1066)])
    video.reset()

    expect(decoder().resets).toBe(1)
    expect(decoder().configured).toHaveLength(2)
    expect(decoder().frames.every((f) => f.closed)).toBe(true)
    video.feed([unit(500), unit(600, true)])
    expect(decoder().decoded.map((c) => c.timestamp)).toEqual([1000, 1066, 600])
  })

  it('close closes the decoder and its frames, and feeds nothing after', () => {
    const { video, decoder } = setup()
    video.feed([unit(1000, true)])
    video.close()

    expect(decoder().state).toBe('closed')
    expect(decoder().frames.every((f) => f.closed)).toBe(true)
    video.feed([unit(2000, true)])
    expect(decoder().decoded).toHaveLength(1)
  })

  it('reads failed when the decoder errs, and when none can be made', () => {
    const { decoder, onFailed } = setup()
    decoder().init.error(new DOMException('bad'))
    expect(onFailed).toHaveBeenCalledTimes(1)

    const failed = vi.fn()
    createRecordedVideo(
      {
        makeDecoder: () => {
          throw new Error('no decoder')
        }
      },
      vi.fn(),
      failed
    )
    expect(failed).toHaveBeenCalledTimes(1)
  })
})

describe('decodeKeyFrame', () => {
  it('decodes one key unit, draws its frame and closes frame and decoder', async () => {
    const decoders: FakeDecoder[] = []
    const draw = vi.fn()
    const drawn = await decodeKeyFrame(
      {
        makeDecoder: (init) => {
          const made = new FakeDecoder(init)
          decoders.push(made)
          return made
        }
      },
      unit(1000, true),
      draw
    )

    expect(drawn).toBe(true)
    expect(draw).toHaveBeenCalledTimes(1)
    expect(decoders[0].frames[0].closed).toBe(true)
    expect(decoders[0].state).toBe('closed')
  })

  it('answers false for a unit that is not key, and for a decoder that throws', async () => {
    const make = vi.fn((init: VideoDecoderInitLike) => new FakeDecoder(init))
    expect(await decodeKeyFrame({ makeDecoder: make }, unit(1000), vi.fn())).toBe(false)
    expect(make).not.toHaveBeenCalled()
    const broken = {
      makeDecoder: () => {
        throw new Error('no decoder')
      }
    }
    expect(await decodeKeyFrame(broken, unit(1000, true), vi.fn())).toBe(false)
  })
})

// SOLUSDEV-330 P6-24 (spec 1.15, 1.19): a converted recording's JPEG and PNG pictures. Each unit
// is one picture, drawn through an injected `createImageBitmap(new Blob([bytes], { type }))` made
// into a frame (never an object URL, never the H.264 decoder).
interface PictureRig {
  video: ReturnType<typeof createRecordedVideo>
  draw: ReturnType<typeof vi.fn<(frame: VideoFrameLike) => void>>
  blobs: Blob[]
  bitmaps: { closed: boolean }[]
  frames: FakeFrame[]
  decoder: () => FakeDecoder
  /** Resolves every picture decode started so far. */
  settle: () => Promise<void>
}

const picture = (captureUs: number, codec: 'jpeg' | 'png' = 'jpeg'): RecordedUnit => ({
  key: true,
  captureUs,
  data: new Uint8Array(codec === 'jpeg' ? [0xff, 0xd8, 0xff, 1] : [0x89, 0x50, 0x4e, 0x47]),
  codec
})

interface PictureDeps {
  createImageBitmap: ReturnType<
    typeof vi.fn<(picture: Blob) => Promise<{ closed: boolean; close: () => void }>>
  >
  frameOfBitmap: ReturnType<typeof vi.fn<(bitmap: unknown, timestampUs: number) => FakeFrame>>
}

function pictureDeps(
  blobs: Blob[],
  bitmaps: { closed: boolean }[],
  frames: FakeFrame[]
): PictureDeps {
  return {
    createImageBitmap: vi.fn(async (picture: Blob) => {
      blobs.push(picture)
      const bitmap = {
        closed: false,
        close: () => {
          bitmap.closed = true
        }
      }
      bitmaps.push(bitmap)
      return bitmap
    }),
    frameOfBitmap: vi.fn((_bitmap: unknown, timestampUs: number) => {
      const made = frame(timestampUs)
      frames.push(made)
      return made
    })
  }
}

function pictureRig(): PictureRig {
  const blobs: Blob[] = []
  const bitmaps: { closed: boolean }[] = []
  const frames: FakeFrame[] = []
  const decoders: FakeDecoder[] = []
  const draw = vi.fn<(frame: VideoFrameLike) => void>()
  const video = createRecordedVideo(
    {
      makeDecoder: (init) => {
        const made = new FakeDecoder(init)
        decoders.push(made)
        return made
      },
      ...pictureDeps(blobs, bitmaps, frames)
    },
    draw
  )
  const settle = async (): Promise<void> => {
    for (let i = 0; i < 20; i += 1) await Promise.resolve()
  }
  return { video, draw, blobs, bitmaps, frames, decoder: () => decoders[0], settle }
}

describe('createRecordedVideo: pictures', () => {
  it('draws a JPEG unit through createImageBitmap of a typed Blob, never the H.264 decoder', async () => {
    const rig = pictureRig()
    rig.video.feed([picture(1000)])
    rig.video.show(1000)
    await rig.settle()

    expect(rig.blobs).toHaveLength(1)
    expect(rig.blobs[0].type).toBe('image/jpeg')
    expect(new Uint8Array(await rig.blobs[0].arrayBuffer())).toEqual(picture(1000).data)
    expect(drawnAt(rig.draw)).toEqual([1000])
    expect(rig.bitmaps[0].closed).toBe(true)
    expect(rig.decoder().decoded).toEqual([])
  })

  it('draws a PNG unit with the PNG type', async () => {
    const rig = pictureRig()
    rig.video.feed([picture(1000, 'png')])
    rig.video.show(1000)
    await rig.settle()

    expect(rig.blobs[0].type).toBe('image/png')
    expect(drawnAt(rig.draw)).toEqual([1000])
  })

  it('shows the picture nearest the asked time, each unit decoded once', async () => {
    const rig = pictureRig()
    rig.video.feed([picture(1000), picture(1100), picture(1200)])
    rig.video.feed([picture(1100), picture(1200), picture(1300)])
    rig.video.show(1180)
    await rig.settle()

    expect(rig.blobs).toHaveLength(4)
    expect(drawnAt(rig.draw).at(-1)).toBe(1200)
    expect(rig.frames[0].closed).toBe(true)
  })
})

describe('createRecordedVideo: pictures across a seek, a failure and close', () => {
  it('a seek forgets every picture, and a decode that lands after it is closed, not drawn', async () => {
    const rig = pictureRig()
    rig.video.feed([picture(1000), picture(1100)])
    rig.video.reset()
    rig.video.show(1000)
    await rig.settle()

    expect(rig.draw).not.toHaveBeenCalled()
    expect(rig.frames.every((f) => f.closed)).toBe(true)

    rig.video.feed([picture(1000)])
    rig.video.show(1000)
    await rig.settle()
    expect(drawnAt(rig.draw)).toEqual([1000])
  })

  it('skips a picture that does not decode and draws the next', async () => {
    const rig = pictureRig()
    const deps = pictureDeps([], [], [])
    deps.createImageBitmap.mockRejectedValueOnce(new Error('broken'))
    const draw = vi.fn<(frame: VideoFrameLike) => void>()
    const onFailed = vi.fn()
    const video = createRecordedVideo(
      { makeDecoder: (init) => new FakeDecoder(init), ...deps },
      draw,
      onFailed
    )
    video.feed([picture(1000), picture(1100)])
    video.show(1100)
    await rig.settle()

    expect(drawnAt(draw)).toEqual([1100])
    expect(onFailed).not.toHaveBeenCalled()
  })

  it('fails once with no picture decoder given', async () => {
    const onFailed = vi.fn()
    const video = createRecordedVideo(
      { makeDecoder: (init) => new FakeDecoder(init) },
      vi.fn(),
      onFailed
    )
    video.feed([picture(1000)])
    await pictureRig().settle()
    expect(onFailed).toHaveBeenCalledTimes(1)
  })

  it('closes a picture that lands after close', async () => {
    const rig = pictureRig()
    rig.video.feed([picture(1000)])
    rig.video.close()
    await rig.settle()

    expect(rig.draw).not.toHaveBeenCalled()
    expect(rig.frames.every((f) => f.closed)).toBe(true)
  })
})

describe('decodeKeyFrame: pictures', () => {
  it('draws one picture for a strip slot through the same injected decode', async () => {
    const blobs: Blob[] = []
    const bitmaps: { closed: boolean }[] = []
    const frames: FakeFrame[] = []
    const make = vi.fn((init: VideoDecoderInitLike) => new FakeDecoder(init))
    const draw = vi.fn()
    const drawn = await decodeKeyFrame(
      { makeDecoder: make, ...pictureDeps(blobs, bitmaps, frames) },
      picture(1000, 'png'),
      draw
    )

    expect(drawn).toBe(true)
    expect(blobs[0].type).toBe('image/png')
    expect(draw).toHaveBeenCalledWith(frames[0])
    expect(frames[0].closed).toBe(true)
    expect(bitmaps[0].closed).toBe(true)
    expect(make).not.toHaveBeenCalled()
  })

  it('answers false for a picture that does not decode, or with no picture decoder', async () => {
    const deps = pictureDeps([], [], [])
    deps.createImageBitmap.mockRejectedValueOnce(new Error('broken'))
    const make = (init: VideoDecoderInitLike): FakeDecoder => new FakeDecoder(init)
    expect(await decodeKeyFrame({ makeDecoder: make, ...deps }, picture(1000), vi.fn())).toBe(false)
    expect(await decodeKeyFrame({ makeDecoder: make }, picture(1000), vi.fn())).toBe(false)
  })
})
