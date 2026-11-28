/**
 * A robot computer's live video (SOLUSDEV-330 P10, spec 1.19): WebCodecs through an injected
 * decoder configured with the row's own codec (`robotLinkWire.ts`'s forms, checked first), fed
 * from a key unit (again after an error, a gap or a full, bounded queue), holding one frame at
 * most: a decoded frame closes the one before it, a drawn frame is closed. Not P5's replay decoder.
 */
import { MAX_VIDEO_HEIGHT, MAX_VIDEO_WIDTH } from '../data/benchStreams'
import { isVideoCodec } from './robotLinkWire'

/** The most undecoded units held, here or in the decoder; past it the video waits for a key. */
export const LIVE_BACKLOG_MAX = 30
// Decoder errors in a row (no frame between them) end the video; so do this many sizes past the
// bound over its whole life (a unit's stated size or a decoded frame's: a good frame between
// does not clear that count).
const LV_ERRORS_MAX = 5
const LV_NOTE_MS = 500 // the caller hears of frames at most this often
const LV_RATE_FRAMES = 30 // the newest frames the rate is read from
const LV_SPS_BYTES = 4096 // the most of an SPS read for its size (a real one is tens of bytes)
const LV_UE_ZEROS_MAX = 31 // an Exp-Golomb code past 32 bits is no size
const LV_POC_CYCLE_MAX = 255
const LV_HIGH = new Set([100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135])

export type LiveUnit = { key: boolean; captureUs: number; data: Uint8Array }
export type LiveChunk = { type: 'key' | 'delta'; timestamp: number; data: Uint8Array }
export type LiveDecoderConfig = { codec: string; optimizeForLatency: boolean }
export type LiveFrameLike = { displayWidth: number; displayHeight: number; close(): void }
export type LiveDecoderInit = { output: (f: LiveFrameLike) => void; error: (e: unknown) => void }
type LvNote = (stats: LiveVideoStats) => void
/** What the video needs of a `VideoDecoder` (its state and queue size read as calls). */
export interface LiveDecoderLike {
  state(): string
  queueSize(): number
  configure(config: LiveDecoderConfig): void
  decode(chunk: LiveChunk): void
  reset(): void
  close(): void
}
export interface LiveDrawContext {
  readonly canvas: { width: number; height: number }
  drawImage(frame: LiveFrameLike, x: number, y: number, width: number, height: number): void
}
export interface LiveVideoDeps {
  makeDecoder: (init: LiveDecoderInit) => LiveDecoderLike
  isConfigSupported: (config: LiveDecoderConfig) => Promise<boolean>
  now: () => number
}
export type LiveVideoPhase = 'checking' | 'playing' | 'unsupported' | 'failed' | 'closed'
export interface LiveVideoStats {
  phase: LiveVideoPhase
  width: number | null
  height: number | null
  fps: number | null
  lastFrameAt: number | null
}
/** `ready` settles once the codec is checked; `gap()`: a unit was lost, wait for a key unit. */
export type LiveVideo = Pick<LvVideo, 'ready' | 'push' | 'gap' | 'attach' | 'stats' | 'close'>

const LV_ENDED: ReadonlySet<LiveVideoPhase> = new Set(['unsupported', 'failed', 'closed'])
const LV_START = { phase: 'checking', width: null, height: null, fps: null, lastFrameAt: null }

const lvShut = (decoder: LiveDecoderLike | null): void =>
  decoder !== null && decoder.state() !== 'closed' ? decoder.close() : undefined

type LvSize = { width: number; height: number }
const LV_NO_SIZE: LvSize = { width: 0, height: 0 } // a size that cannot be read: past the bound

/** A size the robot states, within the stream row's own bound (1..1280 x 1..720). */
const lvInBound = ({ width: w, height: h }: LvSize): boolean =>
  Number.isInteger(w) &&
  Number.isInteger(h) &&
  w >= 1 &&
  h >= 1 &&
  w <= MAX_VIDEO_WIDTH &&
  h <= MAX_VIDEO_HEIGHT

const lvFits = (frame: LiveFrameLike): boolean =>
  lvInBound({ width: frame.displayWidth, height: frame.displayHeight })

/** A VP8 key frame's own size (its tag's bit 0 clear, its start code, 14-bit sides); null for a
 *  frame that states none (an inter frame, or one the decoder refuses for its start code). */
function lvVp8Size(data: Uint8Array): LvSize | null {
  const keyed = data.length >= 10 && (data[0] & 1) === 0
  if (!keyed || data[3] !== 0x9d || data[4] !== 0x01 || data[5] !== 0x2a) return null
  return { width: (data[6] | (data[7] << 8)) & 0x3fff, height: (data[8] | (data[9] << 8)) & 0x3fff }
}

/** An RBSP read bit by bit, its emulation-prevention bytes dropped; reading past it throws. */
class LvBitReader {
  private at = 0
  private readonly bytes: readonly number[]

  constructor(payload: Uint8Array) {
    const out: number[] = []
    let zeros = 0
    for (const byte of payload) {
      const prevention = zeros >= 2 && byte === 3
      if (!prevention) out.push(byte)
      zeros = !prevention && byte === 0 ? zeros + 1 : 0
    }
    this.bytes = out
  }

  u(n: number): number {
    let value = 0
    for (let i = 0; i < n; i += 1) value = value * 2 + this.bit()
    return value
  }

  ue(): number {
    let zeros = 0
    while (this.bit() === 0) if (++zeros > LV_UE_ZEROS_MAX) throw new RangeError('ue')
    return 2 ** zeros - 1 + this.u(zeros)
  }

  se(): number {
    const code = this.ue()
    return code % 2 === 1 ? (code + 1) / 2 : -code / 2
  }

  private bit(): number {
    if (this.at >= this.bytes.length * 8) throw new RangeError('rbsp')
    const bit = (this.bytes[this.at >> 3] >> (7 - (this.at & 7))) & 1
    this.at += 1
    return bit
  }
}

function lvSkipScaling(bits: LvBitReader, size: number): void {
  let last = 8
  let next = 8
  for (let j = 0; j < size && next !== 0; j += 1) {
    next = (last + bits.se() + 256) % 256
    last = next === 0 ? last : next
  }
}

/** The High profiles' fields before `log2_max_frame_num`: chroma, depths, scaling lists. */
function lvSkipHigh(bits: LvBitReader): void {
  const chroma = bits.ue()
  if (chroma === 3) bits.u(1)
  bits.ue()
  bits.ue()
  bits.u(1)
  if (bits.u(1) === 0) return
  for (let i = 0; i < (chroma === 3 ? 12 : 8); i += 1)
    if (bits.u(1) === 1) lvSkipScaling(bits, i < 6 ? 16 : 64)
}

function lvSkipPoc(bits: LvBitReader): void {
  const type = bits.ue()
  if (type === 0) bits.ue()
  if (type !== 1) return
  bits.u(1)
  bits.se()
  bits.se()
  const cycle = bits.ue()
  if (cycle > LV_POC_CYCLE_MAX) throw new RangeError('poc')
  for (let i = 0; i < cycle; i += 1) bits.se()
}

/** The coded size an SPS states (whole macroblocks: what the decoder allocates). */
function lvSpsSize(nal: Uint8Array): LvSize {
  try {
    const bits = new LvBitReader(nal.subarray(1, LV_SPS_BYTES))
    const profile = bits.u(8)
    bits.u(16)
    bits.ue()
    if (LV_HIGH.has(profile)) lvSkipHigh(bits)
    bits.ue()
    lvSkipPoc(bits)
    bits.ue()
    bits.u(1)
    const width = (bits.ue() + 1) * 16
    const maps = bits.ue() + 1
    return { width, height: (2 - bits.u(1)) * maps * 16 }
  } catch {
    return LV_NO_SIZE
  }
}

/** Each NAL unit of an Annex B access unit, from after its start code. */
function lvNals(data: Uint8Array): Uint8Array[] {
  const starts: number[] = []
  for (let at = data.indexOf(1, 2); at >= 0; at = data.indexOf(1, at + 1))
    if (data[at - 1] === 0 && data[at - 2] === 0) starts.push(at + 1)
  return starts.map((start, i) => data.subarray(start, starts[i + 1] ?? data.length))
}

/** Every size an encoded unit states is within the bound, read BEFORE any decode: a VP8 key
 *  frame's own, and every H.264 SPS the unit carries (one that cannot be read is past it). */
function lvStatedFits(codec: string, data: Uint8Array): boolean {
  if (codec === 'vp8') return lvInBound(lvVp8Size(data) ?? { width: 1, height: 1 })
  return lvNals(data).every((nal) => (nal[0] & 0x1f) !== 7 || lvInBound(lvSpsSize(nal)))
}

/** Draws the frame at its own size, then closes it (a drawn frame is never kept): null. The
 *  canvas is sized only when the size changes (a size set clears and resets it). */
function lvPaint(context: LiveDrawContext, frame: LiveFrameLike): null {
  const { displayWidth: width, displayHeight: height } = frame
  const { canvas } = context
  try {
    if (canvas.width !== width) canvas.width = width
    if (canvas.height !== height) canvas.height = height
    context.drawImage(frame, 0, 0, width, height)
  } catch {
    // A canvas that cannot draw keeps its last picture; the frame is closed all the same.
  } finally {
    frame.close()
  }
  return null
}

const lvRate = (at: readonly number[]): number | null =>
  at.length > 1 && at[at.length - 1] > at[0]
    ? Math.round(((at.length - 1) * 1000) / (at[at.length - 1] - at[0]))
    : null

class LvVideo {
  readonly ready: Promise<void>
  private readonly config: LiveDecoderConfig
  private decoder: LiveDecoderLike | null = null
  private generation = 0 // a stale decoder's frames are closed unseen
  private pending: readonly LiveUnit[] = []
  private awaitingKey = true
  private held: LiveFrameLike | null = null
  private context: LiveDrawContext | null = null
  private errors = 0
  private oversized = 0 // over the video's whole life: never cleared by a good frame
  private arrivals: readonly number[] = []
  private notedAt = Number.NEGATIVE_INFINITY
  private state: LiveVideoStats = LV_START as LiveVideoStats

  constructor(
    private readonly deps: LiveVideoDeps,
    codec: string,
    private readonly onChange: LvNote
  ) {
    this.config = { codec, optimizeForLatency: true }
    this.ready = isVideoCodec(codec) ? this.check() : Promise.resolve(this.end('unsupported'))
  }

  stats = (): LiveVideoStats => ({ ...this.state })
  gap = (): void => void (this.awaitingKey = true)
  close = (): void => (LV_ENDED.has(this.state.phase) ? undefined : this.end('closed'))

  push(unit: LiveUnit): void {
    if (LV_ENDED.has(this.state.phase) || (this.awaitingKey && !unit.key)) return
    if (!lvStatedFits(this.config.codec, unit.data)) return this.oversize()
    this.awaitingKey = false
    if (this.decoder !== null) return this.decodeOne(this.decoder, unit)
    if (this.pending.length < LIVE_BACKLOG_MAX) return void (this.pending = [...this.pending, unit])
    this.pending = unit.key ? [unit] : []
    this.awaitingKey = !unit.key
  }

  attach(context: LiveDrawContext | null): void {
    this.context = context
    if (context !== null && this.held !== null) this.held = lvPaint(context, this.held)
  }

  private async check(): Promise<void> {
    const supported = await this.deps.isConfigSupported({ ...this.config }).catch(() => false)
    if (this.state.phase !== 'checking') return
    if (!supported) return this.end('unsupported')
    this.start()
    const queued = this.pending
    this.pending = []
    if (this.decoder !== null) this.set({ phase: 'playing' })
    for (const unit of queued) if (this.decoder !== null) this.decodeOne(this.decoder, unit)
  }

  /** A new decoder, configured; a failure to make one counts as a decoder error. */
  private start(): void {
    const generation = ++this.generation
    try {
      this.decoder = this.deps.makeDecoder({
        output: (frame) => this.output(frame, generation),
        error: () => generation === this.generation && this.failed()
      })
      this.decoder.configure({ ...this.config })
    } catch {
      this.failed()
    }
  }

  private failed(): void {
    lvShut(this.decoder)
    this.decoder = null
    this.awaitingKey = true
    this.errors += 1
    if (this.errors >= LV_ERRORS_MAX) return this.end('failed')
    this.start()
  }

  /** A full decoder queue is dropped: the video waits for the next key unit. */
  private decodeOne(decoder: LiveDecoderLike, { key, captureUs, data }: LiveUnit): void {
    if (decoder.queueSize() >= LIVE_BACKLOG_MAX) {
      decoder.reset()
      decoder.configure({ ...this.config })
      this.awaitingKey = !key
      if (!key) return
    }
    try {
      decoder.decode({ type: key ? 'key' : 'delta', timestamp: captureUs, data })
    } catch {
      this.failed()
    }
  }

  /** A size past the bound: the unit or frame is dropped unseen, the video waits for a key unit
   *  and ends at the `LV_ERRORS_MAX`th of its whole life. */
  private oversize(): void {
    this.oversized += 1
    this.awaitingKey = true
    if (this.oversized >= LV_ERRORS_MAX) this.end('failed')
  }

  /** A frame past the row's bound (the stated size passed, the decoded one did not) is closed
   *  unseen, counts as oversized and as a decoder error. */
  private output(frame: LiveFrameLike, generation: number): void {
    if (generation !== this.generation || LV_ENDED.has(this.state.phase)) return frame.close()
    if (!lvFits(frame)) {
      frame.close()
      this.oversize()
      return LV_ENDED.has(this.state.phase) ? undefined : this.failed()
    }
    this.held?.close()
    this.held = frame
    this.errors = 0
    const now = this.deps.now()
    this.arrivals = [...this.arrivals, now].slice(-LV_RATE_FRAMES)
    const { displayWidth: width, displayHeight: height } = frame
    const resized = width !== this.state.width || height !== this.state.height
    const fps = lvRate(this.arrivals)
    this.state = { ...this.state, width, height, fps, lastFrameAt: now }
    if (this.context !== null) this.held = lvPaint(this.context, frame)
    if (resized || now - this.notedAt >= LV_NOTE_MS) this.set({})
  }

  private set(patch: Partial<LiveVideoStats>): void {
    this.state = { ...this.state, ...patch }
    this.notedAt = this.deps.now()
    this.onChange(this.stats())
  }

  private end(phase: LiveVideoPhase): void {
    this.generation += 1
    lvShut(this.decoder)
    this.decoder = null
    this.pending = []
    this.held?.close()
    this.held = null
    this.set({ phase })
  }
}

/** A live video of one stream, decoding `codec` (the stream row's own) through `deps`. */
export const createLiveVideo = (deps: LiveVideoDeps, codec: string, onChange: LvNote): LiveVideo =>
  new LvVideo(deps, codec, onChange)

/** The browser's `VideoDecoder`, wrapped; one that does not exist throws when made. */
export function browserLiveVideoDeps(): LiveVideoDeps {
  const { VideoDecoder: Decoder, EncodedVideoChunk: Chunk } = globalThis
  const makeDecoder = (init: LiveDecoderInit): LiveDecoderLike => {
    if (Decoder === undefined || Chunk === undefined) throw new Error('no video decoder')
    const decoder = new Decoder(init)
    return {
      state: () => decoder.state,
      queueSize: () => decoder.decodeQueueSize,
      configure: (config) => decoder.configure(config),
      decode: (chunk) => decoder.decode(new Chunk(chunk)),
      reset: () => decoder.reset(),
      close: () => decoder.close()
    }
  }
  const isConfigSupported = async (config: LiveDecoderConfig): Promise<boolean> =>
    Decoder !== undefined && (await Decoder.isConfigSupported(config)).supported === true
  return { makeDecoder, isConfigSupported, now: () => Date.now() }
}
