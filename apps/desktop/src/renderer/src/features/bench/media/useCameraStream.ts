/**
 * One camera part's live stream (SOLUSDEV-330 P5, live-bench.md, the camera window;
 * bench-sessions.md §15). With a picked camera it opens it and plays it; with the person's
 * own `local_media` session it also opens the media socket, sends the camera's measures at
 * the frame tap's 5 Hz, and, while a run records the session, the encoded video. The camera
 * opens per project, part and device; the session's sender attaches and detaches on it, so a
 * session that arrives or ends never reopens the camera. The camera host calls it (one per
 * camera part), never a window. Frames that end, however, end the camera (as `ended` does).
 *
 * Capture times are wall time: a frame's own clock is anchored to `Date.now()` at the first
 * frame and anchored again when it drifts more than 1 s; whichever way the anchor moves, a
 * sent time is at least the last one plus 1 µs on a stream (the socket refuses a unit that
 * goes back). A wall clock stepped back more than 4 s renews the stream instead (its times
 * start again from now, its video from a key unit). The first second of a capture, or of a
 * new stream, sends no frame rate. Every frame is closed once read, a tap's once its two
 * reads are done.
 */
import { useEffect, useRef, useState } from 'react'
import { apiBaseUrl } from '../../../lib/api/client'
import { useAuthStore } from '../../../store/authStore'
import type { PartView } from '../benchScreen.types'
import { createCameraEncoder, type CameraEncoder, type CameraEncoderDeps } from './cameraEncoder'
import {
  browserThumbnailDeps,
  centreLuma,
  frameThumbnail,
  openCamera,
  rgbaLuma,
  type CameraSettings,
  type CameraSource,
  type MediaDevicesLike,
  type VideoFrameLike
} from './cameraSource'
import {
  FRAME_TAP_HZ,
  frameSignature,
  framesInLastSecond,
  lumaChange,
  meanLuma,
  measureNames,
  measurePacket,
  measureValues,
  type Measure,
  type MeasureValues
} from './frameMeasures'
import {
  MediaSender,
  mediaSocketUrl,
  type MediaCloseReason,
  type MediaSenderState,
  type MediaStreamOpen,
  type MediaUnit
} from './mediaSender'
import { StillKeeper, type StillKeeperDeps } from './stillKeeper'
import { browserStillDeps, type StillSource } from './stillRing'

/** What the hook needs of a `MediaSender`; the real one fits. */
export type MediaSenderLike = Pick<
  MediaSender,
  'state' | 'start' | 'onState' | 'sendPackets' | 'sendUnit' | 'close' | 'renew'
>

export interface CameraDeps {
  openSource: (deviceId: string) => Promise<CameraSource>
  /** `stills` only when the camera keeps them (`CameraDeps.stills` given). */
  makeSender: (sessionId: string, projectId: string, stills?: StillSource) => MediaSenderLike
  /** The stills' encoder (P7, 1.16); absent: no still is kept and every request has none. */
  stills?: StillKeeperDeps
  encoder: CameraEncoderDeps
  /** The frame as a 64 x 36 RGBA thumbnail. */
  thumbnail: (frame: VideoFrameLike) => Promise<Uint8ClampedArray>
  /** The centre crop's luma, or null for a format the bench cannot read. */
  luma: (frame: VideoFrameLike) => Promise<Uint8Array | null>
  now: () => number
}

export interface CameraStreamState {
  stream: MediaStream | null
  /** `failed`: the camera could not be opened (or ended before its first frame); `ended`: a
   *  capture that had delivered frames ended (its track ended, or its frame loop finished). */
  phase: 'no_pick' | 'opening' | 'live' | 'failed' | 'ended'
  /** Null before a session is known. */
  link: MediaSenderState['phase'] | null
  fps: number | null
  width: number | null
  height: number | null
  behindMs: number | null
  lastFrameAt: number | null
  recording: boolean
  encoderFailed: boolean
  /** This stream's socket has said `record on`; false again on a new stream or with no session
   *  (round 2, R4 ruling 2). Absent reads as false. */
  heardRecordOn?: boolean
}

export interface CameraStreamInput {
  projectId: string
  sessionId: string | null
  part: PartView
  deviceId: string | null
  deps?: CameraDeps
  /** Asked when the capture stops because its runner went away: a fault release closes as a
   *  capture that ended (round 2, R4 ruling 6). Absent: a stop. */
  stopReason?: () => MediaCloseReason
}

const UCS_TAP_US = 1_000_000 / FRAME_TAP_HZ
const UCS_REANCHOR_US = 1_000_000
const UCS_SECOND_US = 1_000_000
/** A backward wall step past which the stream is renewed: under the media socket's 5 s bound
 * on a time ahead of its clock (bench-sessions.md §15), which closes 4400 for good. */
const UCS_STEP_BACK_US = 4_000_000
/** Frame times kept for the frame rate: one second's, and never more than this. */
const UCS_FRAME_TIMES_MAX = 128
/** The sender's phases that leave the kept stills behind (its stream is over). */
const UCS_STILLS_GONE: ReadonlySet<MediaSenderState['phase']> = new Set([
  'closed',
  'failed',
  'reconnecting'
])

function ucsInitial(deviceId: string | null): CameraStreamState {
  return {
    stream: null,
    phase: deviceId === null ? 'no_pick' : 'opening',
    link: null,
    fps: null,
    width: null,
    height: null,
    behindMs: null,
    lastFrameAt: null,
    recording: false,
    encoderFailed: false,
    heardRecordOn: false
  }
}

function ucsTimer(fn: () => void, ms: number): () => void {
  const id = setTimeout(fn, ms)
  return () => clearTimeout(id)
}

/** The app's camera, socket, encoder and frame reads. */
export function browserCameraDeps(): CameraDeps {
  const thumbnails = browserThumbnailDeps()
  return {
    openSource: (deviceId) =>
      openCamera(navigator.mediaDevices as unknown as MediaDevicesLike, deviceId),
    makeSender: (sessionId, projectId, stills) =>
      new MediaSender(
        {
          open: (url) => new WebSocket(url),
          token: () => useAuthStore.getState().accessToken,
          setTimer: ucsTimer
        },
        mediaSocketUrl(apiBaseUrl, sessionId),
        projectId,
        stills ?? null
      ),
    stills: { ...browserStillDeps(), monotonicMs: () => performance.now() },
    encoder: {
      makeEncoder: (init) =>
        new VideoEncoder(init as unknown as VideoEncoderInit) as unknown as ReturnType<
          CameraEncoderDeps['makeEncoder']
        >
    },
    thumbnail: (frame) => frameThumbnail(frame, thumbnails),
    luma: centreLuma,
    now: () => Date.now()
  }
}

/** A frame's own clock mapped to wall time, never going back on one stream. */
class UcsWallClock {
  private anchor: { frameUs: number; wallUs: number } | null = null
  private lastSentUs = 0

  /** The frame's sent time, or null when the wall clock stepped back past `UCS_STEP_BACK_US`:
   * the stream's times cannot go on from there (they would run ahead of the server's clock). */
  stamp(frameUs: number, nowMs: number): number | null {
    const nowUs = Math.round(nowMs * 1000)
    const anchor = this.anchor
    let mapped = anchor === null ? null : anchor.wallUs + (frameUs - anchor.frameUs)
    if (mapped === null || Math.abs(mapped - nowUs) > UCS_REANCHOR_US) {
      this.anchor = { frameUs, wallUs: nowUs }
      mapped = nowUs
    }
    if (this.lastSentUs - mapped > UCS_STEP_BACK_US) return null
    this.lastSentUs = Math.max(mapped, this.lastSentUs + 1)
    return this.lastSentUs
  }

  newStream(): void {
    this.lastSentUs = 0
  }
}

/** When the next tap is due, on the frame's own clock. */
class UcsTapClock {
  private nextUs: number | null = null

  due(frameUs: number): boolean {
    const next = this.nextUs
    if (next !== null && frameUs < next) return false
    this.nextUs =
      next === null || frameUs >= next + UCS_TAP_US ? frameUs + UCS_TAP_US : next + UCS_TAP_US
    return true
  }
}

interface UcsRunInput {
  projectId: string
  partId: string
  deviceId: string
}

type UcsEmit = (patch: Partial<CameraStreamState>) => void

/** One opening of one camera for one part; `stop` ends all of it. A session's sender is
 * attached and detached on it, before or after the camera opened, never reopening it. */
class UcsCameraRun {
  private stopped = false
  private source: CameraSource | null = null
  private size: CameraSettings | null = null
  private sessionId: string | null = null
  private sender: MediaSenderLike | null = null
  private unsubscribe: (() => void) | null = null
  private encoder: CameraEncoder | null = null
  private encoderFailed = false
  private streamId: string | null = null
  /** The current stream's socket has said `record on`. */
  private heardRecordOn = false
  private readonly wall = new UcsWallClock()
  private readonly taps = new UcsTapClock()
  private frameTimes: readonly number[] = []
  /** The first frame since the capture or its stream started: the rate is measured a second on. */
  private rateFromUs: number | null = null
  private tapping = false
  /** A frame reached the capture: its end then reads `ended`, not `failed`. */
  private delivered = false
  private previousThumb: Uint8ClampedArray | null = null
  private seq = 0
  /** The camera's last stills (P7), in memory only; null without still deps. */
  private readonly stills: StillKeeper | null

  constructor(
    private readonly deps: CameraDeps,
    private readonly input: UcsRunInput,
    private readonly names: () => Readonly<Record<Measure, string>>,
    private readonly emit: UcsEmit
  ) {
    this.stills = deps.stills === undefined ? null : new StillKeeper(deps.stills)
  }

  async run(): Promise<void> {
    let source: CameraSource
    try {
      source = await this.deps.openSource(this.input.deviceId)
    } catch {
      if (!this.stopped) this.emit({ phase: 'failed' })
      return
    }
    if (this.stopped) {
      source.stop()
      return
    }
    this.begin(source)
    await this.loop(source)
  }

  /** On purpose (`stopped`) unless the capture itself ended: the sender says which. */
  stop(reason: MediaCloseReason = 'stopped'): void {
    if (this.stopped) return
    this.stopped = true
    this.source?.track.removeEventListener('ended', this.ended)
    this.detachSession(reason)
    this.stills?.stop()
    this.source?.stop()
  }

  /** The person's session carrying the part: its sender opens on the open camera (now, or
   * once it opens); another session's sender is closed first. */
  attachSession(sessionId: string): void {
    if (this.stopped || sessionId === this.sessionId) return
    this.detachSession()
    this.sessionId = sessionId
    if (this.size !== null) this.openSender(this.size, sessionId)
  }

  /** No session: the sender closes and the camera plays on, unsent. */
  detachSession(reason: MediaCloseReason = 'stopped'): void {
    this.sessionId = null
    this.stills?.clear()
    const sender = this.sender
    if (sender === null) return
    this.dropEncoder()
    this.unsubscribe?.()
    this.unsubscribe = null
    this.sender = null
    this.streamId = null
    this.heardRecordOn = false
    sender.close(reason)
    this.emit({ link: null, recording: false, heardRecordOn: false })
  }

  /** The capture ended by itself: its socket closes as a capture that ended (4000). */
  private readonly ended = (): void => {
    if (this.stopped) return
    this.emit({ phase: this.delivered ? 'ended' : 'failed', stream: null })
    this.stop('capture_ended')
  }

  private begin(source: CameraSource): void {
    this.source = source
    const size = source.settings()
    this.size = size
    source.track.addEventListener('ended', this.ended)
    this.emit({ phase: 'live', stream: source.stream, width: size.width, height: size.height })
    if (this.sessionId !== null) this.openSender(size, this.sessionId)
  }

  private openSender(size: CameraSettings, sessionId: string): void {
    const { projectId, partId } = this.input
    const { stills } = this
    const sender =
      stills === null
        ? this.deps.makeSender(sessionId, projectId)
        : this.deps.makeSender(sessionId, projectId, stills)
    this.sender = sender
    this.unsubscribe = sender.onState((state) => this.senderMoved(state))
    const open: MediaStreamOpen = {
      partId,
      width: Math.round(size.width),
      height: Math.round(size.height),
      fps: size.fps
    }
    sender.start(open)
    this.senderMoved(sender.state)
  }

  private senderMoved(state: MediaSenderState): void {
    if (state.streamId !== null && state.streamId !== this.streamId) {
      this.streamId = state.streamId
      this.wall.newStream()
      this.rateFromUs = null
      this.heardRecordOn = false
      this.dropEncoder()
      this.stills?.clear()
    }
    if (!state.recording) this.dropEncoder()
    // A still from before a reconnect is never sent on the new socket.
    if (UCS_STILLS_GONE.has(state.phase)) this.stills?.clear()
    this.heardRecordOn ||= state.recording
    const { heardRecordOn } = this
    this.emit({ link: state.phase, recording: state.recording, heardRecordOn })
  }

  /** However the frames end (the reader is done, or it throws), the camera has ended. */
  private async loop(source: CameraSource): Promise<void> {
    try {
      for await (const frame of source.frames()) this.take(frame)
    } catch {
      // The reader failed: the camera has ended, as below.
    }
    this.ended()
  }

  private take(frame: VideoFrameLike): void {
    if (this.stopped) {
      frame.close()
      return
    }
    this.delivered = true
    const nowMs = this.deps.now()
    const sentUs = this.wall.stamp(frame.timestamp, nowMs)
    if (sentUs === null) {
      this.steppedBack()
      frame.close()
      return
    }
    this.rateFromUs ??= frame.timestamp
    this.count(frame.timestamp)
    this.currentEncoder()?.encode(frame, sentUs)
    if (!this.tapping && this.taps.due(frame.timestamp)) {
      void this.tap(frame, sentUs, nowMs)
      return
    }
    frame.close()
  }

  /** The wall clock stepped back: a new stream (its times start again from now, its video
   * from a key unit) rather than times ahead of the server's clock. */
  private steppedBack(): void {
    this.wall.newStream()
    this.dropEncoder()
    this.stills?.clear()
    this.sender?.renew()
  }

  private count(frameUs: number): void {
    const since = frameUs - UCS_SECOND_US
    this.frameTimes = [...this.frameTimes.filter((at) => at > since), frameUs].slice(
      -UCS_FRAME_TIMES_MAX
    )
  }

  private currentEncoder(): CameraEncoder | null {
    const size = this.size
    if (this.encoder !== null) return this.encoder
    if (this.encoderFailed || size === null || this.sender?.state.recording !== true) return null
    // Null while it is being made: a failure then is this encoder's. After, only the current
    // encoder's failure counts (a retired one's never touches its successor).
    let made: CameraEncoder | null = null
    made = createCameraEncoder(
      this.deps.encoder,
      size,
      (unit: MediaUnit) => {
        if (this.encoder === made) this.sender?.sendUnit(unit)
      },
      () => {
        if (made === null || this.encoder === made) this.encoderStopped()
      }
    )
    this.encoder = this.encoderFailed ? null : made
    return this.encoder
  }

  private encoderStopped(): void {
    this.encoderFailed = true
    this.encoder = null
    this.emit({ encoderFailed: true })
  }

  private dropEncoder(): void {
    const encoder = this.encoder
    this.encoder = null
    if (encoder !== null) void encoder.close()
  }

  private async tap(frame: VideoFrameLike, sentUs: number, nowMs: number): Promise<void> {
    this.tapping = true
    let read: [Uint8ClampedArray, Uint8Array | null, void] | null
    try {
      read = await Promise.all([
        this.deps.thumbnail(frame),
        this.deps.luma(frame),
        this.keepStill(frame, sentUs)
      ])
    } catch {
      read = null
    } finally {
      frame.close()
      this.tapping = false
    }
    if (read === null || this.stopped) return
    const [thumb, luma] = read
    this.measure(frame.timestamp, thumb, luma ?? rgbaLuma(thumb), sentUs, nowMs)
  }

  /** While the stream is open, the tap's frame feeds the stills (1 Hz, or a waiting `next`). */
  private async keepStill(frame: VideoFrameLike, sentUs: number): Promise<void> {
    if (this.sender?.state.phase === 'open') await this.stills?.feed(frame, sentUs)
  }

  private measure(
    frameUs: number,
    thumb: Uint8ClampedArray,
    luma: Uint8Array,
    sentUs: number,
    nowMs: number
  ): void {
    const fps = framesInLastSecond(this.frameTimes, frameUs)
    const rated = this.rateFromUs !== null && frameUs - this.rateFromUs >= UCS_SECOND_US
    const values = measureValues({
      fps: rated ? fps : null,
      brightness: meanLuma(thumb),
      change: lumaChange(this.previousThumb, thumb),
      signature: frameSignature(luma)
    })
    this.previousThumb = thumb
    this.send(values, sentUs)
    const behindMs = Math.max(0, Math.round(nowMs - sentUs / 1000))
    this.emit({ fps, behindMs, lastFrameAt: nowMs })
  }

  private send(values: MeasureValues, sentUs: number): void {
    const sender = this.sender
    const deviceId = sender?.state.deviceId ?? null
    if (sender === null || sender.state.phase !== 'open' || deviceId === null) return
    sender.sendPackets([measurePacket(deviceId, sentUs, this.seq, values, this.names())])
    this.seq += 1
  }
}

/** The camera part's live stream, as the camera window reads it. `sessionId` is the
 * person's own `local_media` session carrying the part (`cameraSessionsOf`), else null:
 * the camera then plays and nothing is sent. */
export function useCameraStream(input: CameraStreamInput): CameraStreamState {
  const { projectId, sessionId, deviceId } = input
  const partId = input.part.entity_id
  const { channels } = input.part
  const namesRef = useRef(measureNames(channels))
  const depsRef = useRef(input.deps)
  const sessionRef = useRef(sessionId)
  const stopReasonRef = useRef(input.stopReason)
  const { stopReason, deps: inputDeps } = input
  // The latest of each, for the run below: written after the commit (never during render), and
  // before the run's own effect, which reads them in the same commit.
  useEffect(() => {
    namesRef.current = measureNames(channels)
    depsRef.current = inputDeps
    sessionRef.current = sessionId
    stopReasonRef.current = stopReason
  }, [channels, inputDeps, sessionId, stopReason])
  const runRef = useRef<UcsCameraRun | null>(null)
  // The camera and its frame loop are keyed on project, part and device; the session is not
  // what opens the camera: its sender attaches and detaches on the run (entry 20).
  const runKey = JSON.stringify([projectId, partId, deviceId])
  const [held, setHeld] = useState<{ key: string; value: CameraStreamState } | null>(null)
  // A new run starts fresh (review r4, 1): a run key that changed drops the old run's state, so
  // d, none, d reads `opening`, never the last run's `failed`, `ended` or dead `live`. An old
  // run's late emit cannot land: its cleanup made it inactive before the new run's effect ran.
  if (held !== null && held.key !== runKey) setHeld(null)
  useEffect(() => {
    if (deviceId === null) return
    let active = true
    const emit: UcsEmit = (patch) => {
      if (!active) return
      setHeld((previous) => {
        const base = previous?.key === runKey ? previous.value : ucsInitial(deviceId)
        return { key: runKey, value: { ...base, ...patch } }
      })
    }
    const deps = depsRef.current ?? browserCameraDeps()
    const run = new UcsCameraRun(
      deps,
      { projectId, partId, deviceId },
      () => namesRef.current,
      emit
    )
    if (sessionRef.current !== null) run.attachSession(sessionRef.current)
    runRef.current = run
    void run.run()
    // Asked when the capture stops, not when it opened: a fault release is known only then.
    const stopReason = (): MediaCloseReason => stopReasonRef.current?.() ?? 'stopped'
    return () => {
      active = false
      runRef.current = null
      run.stop(stopReason())
    }
  }, [runKey, projectId, partId, deviceId])
  useEffect(() => {
    const run = runRef.current
    if (run === null) return
    if (sessionId === null) run.detachSession()
    else run.attachSession(sessionId)
  }, [sessionId])
  return held?.key === runKey ? held.value : ucsInitial(deviceId)
}
