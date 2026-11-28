/**
 * One camera's stills (SOLUSDEV-330 P7, bench-sessions.md §15.3 "Stills for SOL"): the ring fed
 * from the frame tap at 1 Hz, and the one `next` request waiting for a frame.
 */
import { CAMERA_HEIGHT, CAMERA_WIDTH, type VideoFrameLike } from './cameraSource'
import {
  STILL_MAX_AGE_US,
  STILL_RING_HZ,
  StillRing,
  encodeStill,
  type StillEncodeDeps,
  type StillShot,
  type StillSource
} from './stillRing'

const SR_KEEP_EVERY_US = 1_000_000 / STILL_RING_HZ
const SR_MAX_AGE_MS = STILL_MAX_AGE_US / 1000

/** The encoder's deps and a monotonic clock in ms (`performance.now` in the browser): a still's
 * real age is measured on it, so a wall clock step of any size never makes an old still fresh. */
export interface StillKeeperDeps extends StillEncodeDeps {
  monotonicMs: () => number
}

type SrWaiter = { maxWidth: number; maxHeight: number; resolve: (shot: StillShot | null) => void }

/** One camera's stills: the ring fed from the tap, and the one `next` request waiting for a
 * frame (a newer one answers it with none). */
export class StillKeeper extends StillRing implements StillSource {
  private lastKeptUs: number | null = null
  private waiter: SrWaiter | null = null
  /** Moves at every clear: an encode begun before it keeps nothing. */
  private epoch = 0
  private stopped = false

  constructor(private readonly deps: StillKeeperDeps) {
    super()
  }

  /** The tap's frame at its sent time: kept at most once a second, and the answer of a waiting
   * `next`; either is dropped when made later than `STILL_MAX_AGE_US` after the frame came.
   * Never rejects; never closes the frame (the tap does). */
  async feed(frame: VideoFrameLike, captureUs: number): Promise<void> {
    if (this.stopped) return
    const { epoch, waiter, lastKeptUs } = this
    const takenMs = this.deps.monotonicMs()
    this.waiter = null
    const keep = lastKeptUs === null || Math.abs(captureUs - lastKeptUs) >= SR_KEEP_EVERY_US
    if (keep) this.lastKeptUs = captureUs
    const encode = async (width: number, height: number): Promise<StillShot | null> => {
      const shot = await encodeStill(frame, width, height, this.deps)
      return shot === null || epoch !== this.epoch ? null : { ...shot, captureUs }
    }
    const [kept, answer] = await Promise.all([
      keep ? encode(CAMERA_WIDTH, CAMERA_HEIGHT) : null,
      waiter === null ? null : encode(waiter.maxWidth, waiter.maxHeight)
    ])
    const fresh = takenMs >= this.keptSinceMs()
    waiter?.resolve(fresh ? answer : null)
    if (kept !== null && fresh) this.add(kept, takenMs)
  }

  /** Only stills kept within `STILL_MAX_AGE_US` on the monotonic clock: no frame has to come
   * for a frozen camera's stills to age out. */
  ring(atUs: number, count: number): StillShot[] {
    return this.nearest(atUs, count, this.keptSinceMs())
  }

  private keptSinceMs(): number {
    return this.deps.monotonicMs() - SR_MAX_AGE_MS
  }

  next(maxWidth: number, maxHeight: number): Promise<StillShot | null> {
    this.waiter?.resolve(null)
    this.waiter = null
    if (this.stopped) return Promise.resolve(null)
    return new Promise((resolve) => {
      this.waiter = { maxWidth, maxHeight, resolve }
    })
  }

  clear(): void {
    this.epoch += 1
    super.clear()
    this.lastKeptUs = null
    this.waiter?.resolve(null)
    this.waiter = null
  }

  stop(): void {
    this.stopped = true
    this.clear()
  }
}
