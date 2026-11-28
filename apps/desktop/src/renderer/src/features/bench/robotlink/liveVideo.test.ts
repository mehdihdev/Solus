// SOLUSDEV-330 P10-24 (spec 1.19 `liveVideo.ts`): the live decoder of a robot computer's video.
// The injected decoder is configured with the stream row's own codec string (never P5's replay
// config), units wait for a key unit (again after a decoder error or a gap), the queue of
// undecoded units is bounded and drops to the next key unit when full, and exactly one frame is
// ever open: each decoded frame closes the one before it at once, and a drawn frame is closed.
import { readFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it, vi } from 'vitest'
import {
  createLiveVideo,
  LIVE_BACKLOG_MAX,
  type LiveChunk,
  type LiveDecoderConfig,
  type LiveDecoderInit,
  type LiveDecoderLike,
  type LiveDrawContext,
  type LiveFrameLike,
  type LiveUnit,
  type LiveVideoDeps,
  type LiveVideoStats
} from './liveVideo'

class LvFakeDecoder implements LiveDecoderLike {
  status = 'unconfigured'
  queue = 0
  readonly configs: LiveDecoderConfig[] = []
  readonly chunks: LiveChunk[] = []
  resets = 0
  closes = 0
  constructor(readonly init: LiveDecoderInit) {}
  state(): string {
    return this.status
  }
  queueSize(): number {
    return this.queue
  }
  configure(config: LiveDecoderConfig): void {
    this.configs.push(config)
    this.status = 'configured'
  }
  decode(chunk: LiveChunk): void {
    this.chunks.push(chunk)
  }
  reset(): void {
    this.resets += 1
    this.status = 'unconfigured'
  }
  close(): void {
    this.closes += 1
    this.status = 'closed'
  }
}

/** Frames that count their own `close()` and how many are open at once. */
interface LvFrameCounter {
  make: (width?: number, height?: number) => LiveFrameLike & { closed: number }
  open: () => number
  peak: () => number
}

function frameCounter(): LvFrameCounter {
  let open = 0
  let peak = 0
  const make = (width = 640, height = 480): LiveFrameLike & { closed: number } => {
    open += 1
    peak = Math.max(peak, open)
    const frame = {
      displayWidth: width,
      displayHeight: height,
      closed: 0,
      close: () => {
        if (frame.closed === 0) open -= 1
        frame.closed += 1
      }
    }
    return frame
  }
  return { make, open: () => open, peak: () => peak }
}

interface LvRig {
  deps: LiveVideoDeps
  decoders: LvFakeDecoder[]
  changes: LiveVideoStats[]
  onChange: (stats: LiveVideoStats) => number
  tick: (ms: number) => void
  last: () => LvFakeDecoder
}

function rig(supported: boolean | Promise<boolean> = true): LvRig {
  const decoders: LvFakeDecoder[] = []
  let now = 1_000
  const deps: LiveVideoDeps = {
    makeDecoder: vi.fn((init: LiveDecoderInit) => {
      const decoder = new LvFakeDecoder(init)
      decoders.push(decoder)
      return decoder
    }),
    isConfigSupported: vi.fn(() => Promise.resolve(supported)),
    now: () => now
  }
  const changes: LiveVideoStats[] = []
  return {
    deps,
    decoders,
    changes,
    onChange: (stats: LiveVideoStats) => changes.push(stats),
    tick: (ms: number) => {
      now += ms
    },
    last: (): LvFakeDecoder => decoders[decoders.length - 1]
  }
}

const unit = (key: boolean, captureUs: number): LiveUnit => ({
  key,
  captureUs,
  data: new Uint8Array([0, 0, 0, 1, key ? 0x65 : 0x41])
})

interface LvDrawn {
  context: LiveDrawContext
  drawn: { width: number; height: number }[]
}

function drawContext(): LvDrawn {
  const drawn: { width: number; height: number }[] = []
  const context: LiveDrawContext = {
    canvas: { width: 300, height: 150 },
    drawImage: (frame, _x, _y, width, height) => {
      expect(frame).toBeDefined()
      drawn.push({ width, height })
    }
  }
  return { context, drawn }
}

describe('liveVideo: the codec', () => {
  it.each(['avc1.42E01F', 'avc1.64001f', 'vp8'])(
    'configures the injected decoder with the row own codec %s',
    async (codec) => {
      const r = rig()
      const video = createLiveVideo(r.deps, codec, r.onChange)
      await video.ready
      expect(r.deps.isConfigSupported).toHaveBeenCalledWith(expect.objectContaining({ codec }))
      expect(r.decoders).toHaveLength(1)
      expect(r.last().configs.map((config) => config.codec)).toEqual([codec])
      expect(video.stats().phase).toBe('playing')
      video.close()
    }
  )

  it.each(['avc1.42E01', 'VP8', 'vp9', 'avc1.42E01F;x', '', 'avc1.42e01g'])(
    'refuses the codec %j: no check, no decoder',
    async (codec) => {
      const r = rig()
      const video = createLiveVideo(r.deps, codec, r.onChange)
      await video.ready
      expect(r.deps.isConfigSupported).not.toHaveBeenCalled()
      expect(r.deps.makeDecoder).not.toHaveBeenCalled()
      expect(video.stats().phase).toBe('unsupported')
    }
  )

  it('makes no decoder when the browser cannot decode the codec, or the check fails', async () => {
    for (const answer of [Promise.resolve(false), Promise.reject(new Error('no'))]) {
      const r = rig(answer)
      const video = createLiveVideo(r.deps, 'vp8', r.onChange)
      await video.ready
      video.push(unit(true, 1))
      expect(r.deps.makeDecoder).not.toHaveBeenCalled()
      expect(video.stats().phase).toBe('unsupported')
    }
  })
})

describe('liveVideo: key units', () => {
  it('drops every unit until a key unit, then feeds them in order', async () => {
    const r = rig()
    const video = createLiveVideo(r.deps, 'avc1.42E01F', r.onChange)
    await video.ready
    video.push(unit(false, 1))
    video.push(unit(false, 2))
    video.push(unit(true, 3))
    video.push(unit(false, 4))
    expect(r.last().chunks.map((c) => [c.type, c.timestamp])).toEqual([
      ['key', 3],
      ['delta', 4]
    ])
    video.close()
  })

  it('keeps the units that arrive while the codec is checked, from a key unit', async () => {
    const r = rig()
    const video = createLiveVideo(r.deps, 'vp8', r.onChange)
    video.push(unit(false, 1))
    video.push(unit(true, 2))
    video.push(unit(false, 3))
    await video.ready
    expect(r.last().chunks.map((c) => c.timestamp)).toEqual([2, 3])
    video.close()
  })

  it('after a decoder error closes it, makes a new one and waits for the next key unit', async () => {
    const r = rig()
    const video = createLiveVideo(r.deps, 'avc1.64001f', r.onChange)
    await video.ready
    video.push(unit(true, 1))
    const first = r.last()
    first.init.error(new Error('bad unit'))
    expect(first.closes).toBe(1)
    expect(r.decoders).toHaveLength(2)
    const second = r.last()
    expect(second.configs.map((c) => c.codec)).toEqual(['avc1.64001f'])
    video.push(unit(false, 2))
    video.push(unit(true, 3))
    expect(second.chunks.map((c) => c.timestamp)).toEqual([3])
    video.close()
  })

  it('waits for a key unit again after a gap', async () => {
    const r = rig()
    const video = createLiveVideo(r.deps, 'vp8', r.onChange)
    await video.ready
    video.push(unit(true, 1))
    video.gap()
    video.push(unit(false, 2))
    video.push(unit(true, 3))
    expect(r.last().chunks.map((c) => c.timestamp)).toEqual([1, 3])
    video.close()
  })

  it('fails after errors in a row with no frame between them, and makes no more decoders', async () => {
    const r = rig()
    const video = createLiveVideo(r.deps, 'vp8', r.onChange)
    await video.ready
    for (let i = 0; i < 10 && video.stats().phase === 'playing'; i += 1) r.last().init.error(i)
    expect(video.stats().phase).toBe('failed')
    const made = r.decoders.length
    expect(made).toBeLessThanOrEqual(6)
    video.push(unit(true, 9))
    expect(r.decoders).toHaveLength(made)
    expect(r.decoders.every((decoder) => decoder.state() === 'closed')).toBe(true)
  })
})

describe('liveVideo: the bounded queue', () => {
  it('drops to the next key unit when the decoder queue is full', async () => {
    const r = rig()
    const video = createLiveVideo(r.deps, 'vp8', r.onChange)
    await video.ready
    video.push(unit(true, 1))
    const decoder = r.last()
    decoder.queue = LIVE_BACKLOG_MAX
    video.push(unit(false, 2))
    expect(decoder.resets).toBe(1)
    expect(decoder.configs).toHaveLength(2)
    decoder.queue = 0
    video.push(unit(false, 3))
    video.push(unit(true, 4))
    expect(decoder.chunks.map((c) => c.timestamp)).toEqual([1, 4])
    video.close()
  })

  it('never holds more than the bound while the codec is checked', async () => {
    let answer: (supported: boolean) => void = () => undefined
    const r = rig(new Promise<boolean>((resolve) => (answer = resolve)))
    const video = createLiveVideo(r.deps, 'vp8', r.onChange)
    video.push(unit(true, 0))
    for (let i = 1; i <= LIVE_BACKLOG_MAX * 4; i += 1) video.push(unit(false, i))
    answer(true)
    await video.ready
    expect(r.last().chunks.length).toBeLessThanOrEqual(LIVE_BACKLOG_MAX)
    video.close()
  })
})

describe('liveVideo: one frame at a time', () => {
  it('closes the previous frame at once: at most one open, the newest kept', async () => {
    const r = rig()
    const frames = frameCounter()
    const video = createLiveVideo(r.deps, 'vp8', r.onChange)
    await video.ready
    const made = [frames.make(), frames.make(), frames.make()]
    for (const frame of made) r.last().init.output(frame)
    expect(made.map((f) => f.closed)).toEqual([1, 1, 0])
    expect(frames.open()).toBe(1)
    video.close()
    expect(made[2].closed).toBe(1)
    expect(frames.open()).toBe(0)
  })

  it('draws each frame at its own size and closes it once drawn', async () => {
    const r = rig()
    const frames = frameCounter()
    const { context, drawn } = drawContext()
    const video = createLiveVideo(r.deps, 'avc1.42E01F', r.onChange)
    await video.ready
    const early = frames.make(320, 240)
    r.last().init.output(early)
    expect(early.closed).toBe(0)
    video.attach(context)
    expect(drawn).toEqual([{ width: 320, height: 240 }])
    expect(early.closed).toBe(1)
    const next = frames.make(640, 480)
    r.last().init.output(next)
    expect(next.closed).toBe(1)
    expect(context.canvas).toEqual({ width: 640, height: 480 })
    expect(frames.peak()).toBe(1)
    expect(video.stats()).toMatchObject({ width: 640, height: 480 })
    video.close()
  })

  it('closes a frame of a replaced decoder, or one that lands after close, at once', async () => {
    const r = rig()
    const frames = frameCounter()
    const video = createLiveVideo(r.deps, 'vp8', r.onChange)
    await video.ready
    const old = r.last()
    old.init.error('x')
    const stray = frames.make()
    old.init.output(stray)
    expect(stray.closed).toBe(1)
    video.close()
    const late = frames.make()
    r.last().init.output(late)
    expect(late.closed).toBe(1)
    expect(frames.open()).toBe(0)
  })

  it('measures the frame rate and tells the caller at most twice a second', async () => {
    const r = rig()
    const frames = frameCounter()
    const video = createLiveVideo(r.deps, 'vp8', r.onChange)
    await video.ready
    const before = r.changes.length
    for (let i = 0; i < 31; i += 1) {
      r.last().init.output(frames.make())
      r.tick(1000 / 30)
    }
    expect(video.stats().fps).toBe(30)
    expect(r.changes.length - before).toBeLessThanOrEqual(4)
    expect(video.stats().lastFrameAt).not.toBeNull()
    video.close()
  })
})

/** A canvas that counts each size it is given (a size set clears and resets a real canvas). */
function countingContext(): LvDrawn & { size: { width: number; height: number; sets: number } } {
  const drawn: { width: number; height: number }[] = []
  const size = { width: 300, height: 150, sets: 0 }
  const canvas = {
    get width() {
      return size.width
    },
    set width(value: number) {
      size.sets += 1
      size.width = value
    },
    get height() {
      return size.height
    },
    set height(value: number) {
      size.sets += 1
      size.height = value
    }
  }
  const context: LiveDrawContext = {
    canvas,
    drawImage: (_frame, _x, _y, width, height) => drawn.push({ width, height })
  }
  return { context, drawn, size }
}

// P10 review round 1: a decoded frame's size is the robot's to say, so it is bounded by the stream
// row's own 1280 x 720 before it sizes anything; a frame past it is dropped as a decoder error.
describe('liveVideo: a frame size past the bound', () => {
  it.each([
    [4096, 4096],
    [1281, 720],
    [1280, 721],
    [0, 480],
    [640, 0]
  ])('drops a %i x %i frame unseen and waits for a fresh key unit', async (width, height) => {
    const r = rig()
    const frames = frameCounter()
    const { context, drawn, size } = countingContext()
    const video = createLiveVideo(r.deps, 'vp8', r.onChange)
    await video.ready
    video.attach(context)
    video.push(unit(true, 1))
    const big = frames.make(width, height)
    r.last().init.output(big)
    expect(big.closed).toBe(1)
    expect(drawn).toEqual([])
    expect(size).toMatchObject({ width: 300, height: 150, sets: 0 })
    expect(video.stats()).toMatchObject({ width: null, height: null, lastFrameAt: null })
    video.push(unit(false, 2))
    video.push(unit(true, 3))
    expect(r.last().chunks.map((c) => c.timestamp)).toEqual([3])
    video.close()
  })

  it('fails after five oversized frames in a row', async () => {
    const r = rig()
    const frames = frameCounter()
    const video = createLiveVideo(r.deps, 'vp8', r.onChange)
    await video.ready
    for (let i = 0; i < 5; i += 1) r.last().init.output(frames.make(4096, 4096))
    expect(video.stats().phase).toBe('failed')
    expect(frames.open()).toBe(0)
  })

  it('draws a 1280 x 720 frame, and sizes the canvas only when the size changes', async () => {
    const r = rig()
    const frames = frameCounter()
    const { context, drawn, size } = countingContext()
    const video = createLiveVideo(r.deps, 'vp8', r.onChange)
    await video.ready
    video.attach(context)
    r.last().init.output(frames.make(640, 480))
    r.last().init.output(frames.make(640, 480))
    expect(size).toMatchObject({ width: 640, height: 480, sets: 2 })
    r.last().init.output(frames.make(1280, 720))
    expect(size).toMatchObject({ width: 1280, height: 720, sets: 4 })
    expect(drawn).toHaveLength(3)
    video.close()
  })

  it('fails at the fifth oversized frame even with good frames between them', async () => {
    const r = rig()
    const frames = frameCounter()
    const video = createLiveVideo(r.deps, 'vp8', r.onChange)
    await video.ready
    for (let i = 0; i < 4; i += 1) {
      r.last().init.output(frames.make(4096, 4096))
      r.last().init.output(frames.make(640, 480))
    }
    expect(video.stats().phase).toBe('playing')
    r.last().init.output(frames.make(4096, 4096))
    expect(video.stats().phase).toBe('failed')
    expect(frames.open()).toBe(0)
  })
})

/** A bit writer for test SPS: fields as H.264 codes them, then the stop bit and emulation bytes. */
class LvBits {
  private readonly bits: number[] = []
  u(n: number, value: number): this {
    for (let i = n - 1; i >= 0; i -= 1) this.bits.push(Math.floor(value / 2 ** i) % 2)
    return this
  }
  ue(value: number): this {
    const width = (value + 1).toString(2).length
    return this.u(width - 1, 0).u(width, value + 1)
  }
  se(value: number): this {
    return this.ue(value <= 0 ? -2 * value : 2 * value - 1)
  }
  nal(head: number): number[] {
    const bits = [...this.bits, 1]
    while (bits.length % 8 !== 0) bits.push(0)
    const out = [head]
    for (let i = 0; i < bits.length; i += 8) {
      const byte = bits.slice(i, i + 8).reduce((acc, bit) => acc * 2 + bit, 0)
      if (out.length >= 2 && out[out.length - 1] === 0 && out[out.length - 2] === 0 && byte <= 3)
        out.push(3)
      out.push(byte)
    }
    return out
  }
}

type LvSps = { profile?: number; mbsWide: number; mapsHigh: number; frames?: 0 | 1; id?: number }
/** High's extra head: 4:2:0, 8-bit, two scaling lists (one ended at once, one read whole). */
function lvHighHead(bits: LvBits): LvBits {
  bits.ue(1).ue(0).ue(0).u(1, 0).u(1, 1).u(1, 1).se(-8)
  for (let i = 1; i < 6; i += 1) bits.u(1, 0)
  bits.u(1, 1) // the first 8 x 8 list, read to its end
  for (let i = 0; i < 64; i += 1) bits.se(i === 0 ? 1 : 0)
  return bits.u(1, 0)
}
/** An SPS: baseline (POC type 2), or High with scaling lists and POC type 1 (`profile` 100). */
function lvSps({ profile = 66, mbsWide, mapsHigh, frames = 1, id = 0 }: LvSps): number[] {
  const high = profile === 100
  const head = new LvBits()
    .u(8, profile)
    .u(8, 0)
    .u(8, high ? 31 : 0)
    .ue(id)
  const bits = (high ? lvHighHead(head) : head).ue(0).ue(high ? 1 : 2)
  if (high) bits.u(1, 0).se(0).se(-1).ue(2).se(1).se(2)
  bits
    .ue(1)
    .u(1, 0)
    .ue(mbsWide - 1)
    .ue(mapsHigh - 1)
    .u(1, frames)
  return bits.u(1, 1).u(1, 0).u(1, 0).nal(0x67)
}
const LV_START4 = [0, 0, 0, 1]
const LV_PPS_IDR = [...LV_START4, 0x68, 0xce, 0x38, 0x80, ...LV_START4, 0x65, 0x88, 0x84]
const lvH264Key = (sps: number[], captureUs: number): LiveUnit => ({
  key: true,
  captureUs,
  data: new Uint8Array([...LV_START4, 0x09, 0xf0, ...LV_START4, ...sps, ...LV_PPS_IDR])
})
/** A VP8 key frame's 10-byte head: the tag (key), the start code, 14-bit sides and scale bits. */
const lvVp8Key = (width: number, height: number, captureUs: number, scale = 0): LiveUnit => ({
  key: true,
  captureUs,
  data: new Uint8Array([
    0x50,
    0x2a,
    0x00,
    0x9d,
    0x01,
    0x2a,
    width & 0xff,
    ((width >> 8) & 0x3f) | (scale << 6),
    height & 0xff,
    ((height >> 8) & 0x3f) | (scale << 6),
    0x00,
    0x11
  ])
})

// P10 review round 2 (K34 b): the size a key unit states is bounded BEFORE WebCodecs decodes it,
// and the oversized count is the video's whole life: a good frame between does not clear it.
describe('liveVideo: a VP8 size past the bound, before the decode', () => {
  it.each([
    ['16383 x 16383', 16383, 16383],
    ['1281 x 720', 1281, 720],
    ['1280 x 721', 1280, 721],
    ['0 x 480', 0, 480]
  ])('never decodes a VP8 key frame of %s, and waits for a fresh key unit', async (_n, w, h) => {
    const r = rig()
    const video = createLiveVideo(r.deps, 'vp8', r.onChange)
    await video.ready
    video.push(lvVp8Key(w, h, 1))
    video.push(unit(false, 2))
    video.push(lvVp8Key(640, 480, 3, 3))
    expect(r.last().chunks.map((c) => c.timestamp)).toEqual([3])
    expect(video.stats().phase).toBe('playing')
    video.close()
  })

  it('decodes VP8 key frames up to 1280 x 720', async () => {
    const r = rig()
    const video = createLiveVideo(r.deps, 'vp8', r.onChange)
    await video.ready
    video.push(lvVp8Key(1280, 720, 1))
    video.push(lvVp8Key(1, 1, 2))
    expect(r.last().chunks.map((c) => c.timestamp)).toEqual([1, 2])
    video.close()
  })

  it('fails at the fifth oversized VP8 key frame with good ones between, decoding none of them', async () => {
    const r = rig()
    const video = createLiveVideo(r.deps, 'vp8', r.onChange)
    await video.ready
    for (let i = 0; i < 5; i += 1) {
      video.push(lvVp8Key(16383, 16383, i * 10))
      video.push(lvVp8Key(640, 480, i * 10 + 1))
    }
    const decoded = r.decoders.flatMap((d) => d.chunks.map((c) => c.timestamp))
    expect(decoded).toEqual([1, 11, 21, 31])
    expect(video.stats().phase).toBe('failed')
    expect(r.decoders.every((decoder) => decoder.state() === 'closed')).toBe(true)
  })

  it('bounds an oversized unit that arrives while the codec is checked', async () => {
    const r = rig()
    const video = createLiveVideo(r.deps, 'vp8', r.onChange)
    video.push(lvVp8Key(16383, 16383, 1))
    video.push(lvVp8Key(640, 480, 2))
    await video.ready
    expect(r.last().chunks.map((c) => c.timestamp)).toEqual([2])
    video.close()
  })
})

describe('liveVideo: an H.264 size past the bound, before the decode', () => {
  it.each([
    ['a baseline 1280 x 720', { mbsWide: 80, mapsHigh: 45 }],
    ['a High 640 x 480 with scaling lists', { profile: 100, mbsWide: 40, mapsHigh: 30 }],
    ['an interlaced 640 x 480', { mbsWide: 40, mapsHigh: 15, frames: 0 as const }]
  ])('decodes an H.264 key unit whose SPS states %s', async (_n, sps) => {
    const r = rig()
    const video = createLiveVideo(r.deps, 'avc1.42E01F', r.onChange)
    await video.ready
    video.push(lvH264Key(lvSps(sps), 1))
    expect(r.last().chunks.map((c) => c.timestamp)).toEqual([1])
    video.close()
  })

  it.each([
    ['16384 x 16384', lvSps({ mbsWide: 1024, mapsHigh: 1024 })],
    ['1296 x 720', lvSps({ mbsWide: 81, mapsHigh: 45 })],
    ['1280 x 736', lvSps({ mbsWide: 80, mapsHigh: 23, frames: 0 })],
    ['a High 16384 x 480', lvSps({ profile: 100, mbsWide: 1024, mapsHigh: 30 })],
    [
      '16384 x 16384, through an emulation-prevention byte',
      lvSps({ mbsWide: 1024, mapsHigh: 1024, id: 63 })
    ],
    ['nothing past its profile (cut short)', [0x67, 0x42, 0x00]],
    [
      'an Exp-Golomb code past 32 bits',
      [0x67, 0x42, 0x00, 0x1f, 0x00, 0x00, 0x03, 0x00, 0x00, 0x03, 0x00, 0x80]
    ]
  ])('never decodes an H.264 unit whose SPS states %s', async (_n, sps) => {
    const r = rig()
    const video = createLiveVideo(r.deps, 'avc1.64001f', r.onChange)
    await video.ready
    video.push(lvH264Key(sps, 1))
    video.push(unit(false, 2))
    video.push(lvH264Key(lvSps({ mbsWide: 40, mapsHigh: 30 }), 3))
    expect(r.last().chunks.map((c) => c.timestamp)).toEqual([3])
    video.close()
  })

  it('reads the emulation-prevention byte the test SPS carries', () => {
    const sps = lvSps({ mbsWide: 1024, mapsHigh: 1024, id: 63 })
    expect(sps.join(',')).toContain('0,0,3,')
  })
})

describe('liveVideo: the end paths', () => {
  it('closes the decoder and drops what it held; a closed video ignores units', async () => {
    const r = rig()
    const video = createLiveVideo(r.deps, 'vp8', r.onChange)
    await video.ready
    video.push(unit(true, 1))
    video.close()
    video.close()
    expect(r.last().closes).toBe(1)
    video.push(unit(true, 2))
    expect(r.last().chunks).toHaveLength(1)
    expect(video.stats().phase).toBe('closed')
  })

  it('makes no decoder when closed while the codec is checked', async () => {
    const r = rig()
    const video = createLiveVideo(r.deps, 'vp8', r.onChange)
    video.close()
    await video.ready
    expect(r.deps.makeDecoder).not.toHaveBeenCalled()
  })
})

describe('the robot link desktop law', () => {
  const here = path.dirname(fileURLToPath(import.meta.url))
  const FILES = ['liveVideo.ts', 'robotStreamSocket.ts', 'useRobotStream.ts']
  const FORBIDDEN = [
    /blob:/,
    /createObjectURL/,
    /\bWorker\b/,
    /MediaRecorder/,
    // spelled in two halves: the bench-wide rule (benchScreenCss.test.ts) sweeps every bench
    // file, tests included, for this very word
    new RegExp('inner' + 'HTML'),
    /console\./,
    /\bfetch\(/,
    /\bnew VideoDecoder\(/
  ]

  it.each(FILES)('%s holds no blob URL, Worker, recorder, raw fetch or console call', (file) => {
    const text = readFileSync(path.join(here, file), 'utf8')
    for (const word of FORBIDDEN) expect(text).not.toMatch(word)
  })
})
