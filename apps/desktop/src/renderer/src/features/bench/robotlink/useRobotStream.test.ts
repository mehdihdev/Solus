// SOLUSDEV-330 P10-24 (spec 1.10, 1.13 R5, 1.19): a window's robot computer stream. The live
// stream row of the part comes from the bench's kept session list (a robot session, never a
// `local_media` one); the hook opens its socket and, for video, a live decoder of the row's own
// codec, and closes both on every end path: unmount, the session's end, a codec change, an
// error. The footer and the no-encoder line are the fixed copy of 1.19.
import { act, cleanup, renderHook, type RenderHookResult } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import { BENCH_COPY } from '../benchCopy.constants'
import type { SessionLink, SessionStream } from '../benchScreen.types'
import type { BenchLinkRow } from '../data/benchLinkRows'
import { useAuthStore } from '../../../store/authStore'
import { useBenchSessionListStore } from '../data/benchSessionListStore'
import type { WebSocketLike } from '../media/mediaSender'
import type { LidarScan } from '../windows/lidarScan'
import type {
  LiveChunk,
  LiveDecoderConfig,
  LiveDecoderInit,
  LiveDecoderLike,
  LiveVideoStats
} from './liveVideo'
import { ROBOT_RECONNECT_MS, RobotSocketSlots, robotStreamOf } from './robotStreamSocket'
import {
  robotCameraFooter,
  robotComputerName,
  robotNoEncoderLine,
  useRobotStream,
  type RobotHookDeps,
  type RobotStreamInput,
  type RobotStreamView
} from './useRobotStream'

const PROJECT = '00000000-0000-4000-8000-000000000001'
const PART = '00000000-0000-4000-8000-000000000051'
const OTHER_PART = '00000000-0000-4000-8000-000000000052'
const SESSION = '00000000-0000-4000-8000-0000000000a1'
const STREAM = '00000000-0000-4000-8000-0000000000b1'
const BRAIN = '00000000-0000-4000-8000-0000000000c1'

const row = (over: Record<string, unknown> = {}): Record<string, unknown> => ({
  stream_id: STREAM,
  part_id: PART,
  device_id: 'ros:/camera/image_raw',
  kind: 'video',
  codec: 'avc1.42E01F',
  width: 640,
  height: 480,
  fps: 30,
  clock: { basis: 'wall', stamped_by: 'device' },
  producer: 'robot-computer',
  brain_id: BRAIN,
  encoder: 'x264',
  encoder_cpu_pct: 12.5,
  status: 'live',
  started_at: '2026-11-23T10:00:00Z',
  ended_at: null,
  end_reason: null,
  units: 0,
  bytes: 0,
  ...over
})
const session = (rows: unknown[], over: Record<string, unknown> = {}): BenchSession =>
  ({ id: SESSION, provider: 'hardware', status: 'active', streams: rows, ...over }) as BenchSession

function keep(sessions: BenchSession[]): void {
  act(() =>
    useBenchSessionListStore.setState({
      kept: { scope: { generation: 0, projectId: PROJECT, email: null }, sessions, readAt: 0 }
    })
  )
}

class UrsFakeSocket implements WebSocketLike {
  binaryType = 'blob'
  bufferedAmount = 0
  onopen: ((event: Event) => void) | null = null
  onmessage: ((event: MessageEvent) => void) | null = null
  onclose: ((event: CloseEvent) => void) | null = null
  onerror: ((event: Event) => void) | null = null
  readonly sent: (string | ArrayBuffer)[] = []
  closes = 0
  constructor(readonly url: string) {}
  send(data: string | ArrayBuffer): void {
    this.sent.push(data)
  }
  close(): void {
    this.closes += 1
  }
}

class UrsFakeDecoder implements LiveDecoderLike {
  status = 'unconfigured'
  readonly configs: LiveDecoderConfig[] = []
  readonly chunks: LiveChunk[] = []
  constructor(readonly init: LiveDecoderInit) {}
  state(): string {
    return this.status
  }
  queueSize(): number {
    return 0
  }
  configure(config: LiveDecoderConfig): void {
    this.configs.push(config)
    this.status = 'configured'
  }
  decode(chunk: LiveChunk): void {
    this.chunks.push(chunk)
  }
  reset(): void {
    this.status = 'unconfigured'
  }
  close(): void {
    this.status = 'closed'
  }
}

interface UrsTimer {
  fn: () => void
  ms: number
  cancelled: boolean
}

interface UrsRig {
  deps: RobotHookDeps
  sockets: UrsFakeSocket[]
  decoders: UrsFakeDecoder[]
  slots: RobotSocketSlots
  fire: () => void
  pending: () => UrsTimer[]
}

function rig(supported = true): UrsRig {
  const sockets: UrsFakeSocket[] = []
  const decoders: UrsFakeDecoder[] = []
  const timers: UrsTimer[] = []
  const slots = new RobotSocketSlots()
  const deps: RobotHookDeps = {
    socket: {
      open: (url) => {
        const socket = new UrsFakeSocket(url)
        sockets.push(socket)
        return socket
      },
      token: () => useAuthStore.getState().accessToken,
      baseUrl: 'http://localhost:8000/api/v1',
      setTimer: (fn, ms) => {
        const timer = { fn, ms, cancelled: false }
        timers.push(timer)
        return () => void (timer.cancelled = true)
      },
      now: () => 9,
      slots
    },
    video: {
      makeDecoder: (init) => {
        const decoder = new UrsFakeDecoder(init)
        decoders.push(decoder)
        return decoder
      },
      isConfigSupported: () => Promise.resolve(supported),
      now: () => 9
    },
    drawContext: () => null
  }
  /** Runs the timers due now (none past what is pending). */
  const fire = (): void =>
    act(() => {
      const due = timers.filter((t) => !t.cancelled)
      timers.length = 0
      for (const t of due) t.fn()
    })
  const pending = (): UrsTimer[] => timers.filter((t) => !t.cancelled)
  return { deps, sockets, decoders, slots, fire, pending }
}

/** The server closes the socket with `code`, after it opened. */
const serverCloses = (socket: UrsFakeSocket, code: number): void =>
  act(() => socket.onclose?.({ code } as CloseEvent))
const opened = (socket: UrsFakeSocket): void => act(() => socket.onopen?.(new Event('open')))
const helloToken = (socket: UrsFakeSocket): unknown =>
  (JSON.parse(String(socket.sent[0])) as { token: unknown }).token
function signIn(token: string | null): void {
  act(() => useAuthStore.setState({ accessToken: token }))
}

/** Lets the codec check settle. */
const settle = (): Promise<void> =>
  act(async () => {
    for (let turn = 0; turn < 5; turn += 1) await Promise.resolve()
  })

function mount({
  deps,
  ...input
}: Partial<RobotStreamInput> & { deps: RobotHookDeps }): RenderHookResult<
  RobotStreamView | null,
  RobotStreamInput
> {
  return renderHook((props: RobotStreamInput) => useRobotStream(props, deps), {
    initialProps: { projectId: PROJECT, partId: PART, want: 'video', ...input }
  })
}

beforeEach(() => {
  useBenchSessionListStore.setState({ kept: null })
  useAuthStore.setState({ accessToken: 'tok' })
})
afterEach(() => {
  cleanup()
  useBenchSessionListStore.setState({ kept: null })
  useAuthStore.setState({ accessToken: null })
})

describe('robotStreamOf', () => {
  it('finds the live robot stream of the part', () => {
    const found = robotStreamOf([session([row()])], PART, 'video')
    expect(found?.sessionId).toBe(SESSION)
    expect(found?.stream.codec).toBe('avc1.42E01F')
  })

  it.each([
    ['a camera session of this computer', [session([row()], { provider: 'local_media' })]],
    ['an ended session', [session([row()], { status: 'ended' })]],
    [
      'an ended stream',
      [
        session([
          row({ status: 'ended', ended_at: '2026-11-23T10:01:00Z', end_reason: 'session_ended' })
        ])
      ]
    ],
    ['another part', [session([row({ part_id: OTHER_PART })])]],
    ['another kind', [session([row({ kind: 'scan', codec: 'scan' })])]],
    ['a malformed list', [session([row({ codec: 'vp9' })])]]
  ])('finds nothing in %s', (_name, sessions) => {
    expect(robotStreamOf(sessions, PART, 'video')).toBeNull()
  })

  it('finds scans and points for a lidar', () => {
    const sessions = [session([row({ kind: 'points', codec: 'points' })])]
    expect(robotStreamOf(sessions, PART, 'lidar')?.stream.kind).toBe('points')
  })
})

const stream = (facts: Partial<NonNullable<SessionStream['facts']>> = {}): SessionStream => ({
  ...(row() as unknown as SessionStream),
  facts: { stamped_by: 'device', brain_id: BRAIN, encoder: 'x264', encoder_cpu_pct: 3, ...facts }
})
const stats = (over: Partial<LiveVideoStats>): LiveVideoStats => ({
  phase: 'playing',
  width: null,
  height: null,
  fps: null,
  lastFrameAt: null,
  ...over
})

describe('robotCameraFooter', () => {
  it('reads the rate, the size, the encoder and the computer', () => {
    expect(robotCameraFooter(stream(), {}, 'rover-pi')).toBe(
      '30 fps · 640 x 480 · x264 (software) on rover-pi'
    )
    expect(robotCameraFooter(stream({ encoder: 'hardware' }), {}, 'rover-pi')).toBe(
      '30 fps · 640 x 480 · hardware H.264 on rover-pi'
    )
  })

  it('prefers what the decoder measured', () => {
    const measured = stats({ fps: 24, width: 1280, height: 720 })
    expect(robotCameraFooter(stream({ encoder: 'vp8' }), measured, 'jet')).toBe(
      '24 fps · 1280 x 720 · VP8 (software) on jet'
    )
  })

  it('says there is no encoder when the row names none', () => {
    expect(robotCameraFooter(stream({ encoder: null }), {}, 'rover-pi')).toBe(
      'No video encoder on rover-pi; numbers only'
    )
  })

  it('keeps the bench footer while a figure is unknown', () => {
    const unknown = { ...stream(), fps: null }
    expect(robotCameraFooter(unknown, {}, 'rover-pi')).toBe(
      BENCH_COPY.camera.footer(null, 640, 480, null)
    )
  })
})

const link = (over: Partial<SessionLink> = {}): SessionLink => ({
  source: 'ssh:fp',
  device_ref: 'ssh:fp',
  label: 'rover-pi',
  carrier: 'udp',
  status: 'connected',
  rate_hz: 50,
  packets: 10,
  dropped: 0,
  lost_pct: 0,
  last_at: null,
  resolved: true,
  brain_id: BRAIN,
  delay_ms: null,
  resets: 0,
  wraps: 0,
  clock: null,
  ...over
})
const linkRow = (l: SessionLink): BenchLinkRow => ({ sessionId: SESSION, link: l }) as BenchLinkRow

describe('robotComputerName and robotNoEncoderLine', () => {
  it('names the computer from its own link row, else the part link', () => {
    const rows = [linkRow(link({ brain_id: null, label: 'arm' })), linkRow(link())]
    expect(robotComputerName(rows, BRAIN, null)).toBe('rover-pi')
    expect(robotComputerName([], null, link({ label: null, device_ref: 'ssh:ab' }))).toBe('ssh:ab')
    expect(robotComputerName([], null, null)).toBe('')
  })

  it('says numbers only for a robot computer link that names no encoder', () => {
    const facts = {
      late: 0,
      rejected: 0,
      fallback_reason: null,
      error: null,
      encoders: [],
      via_brain_id: null
    }
    expect(robotNoEncoderLine(link({ facts }), null, 'rover-pi')).toBe(
      'No video encoder on rover-pi; numbers only'
    )
    const withX264 = link({ facts: { ...facts, encoders: ['x264'] } })
    expect(robotNoEncoderLine(withX264, null, 'x')).toBeNull()
    expect(robotNoEncoderLine(link(), null, 'x')).toBeNull()
    expect(robotNoEncoderLine(null, null, 'x')).toBeNull()
  })

  it('says numbers only for a robot video row that names no encoder', () => {
    expect(robotNoEncoderLine(null, stream({ encoder: null }), 'jet')).toBe(
      'No video encoder on jet; numbers only'
    )
    expect(robotNoEncoderLine(null, stream(), 'jet')).toBeNull()
  })
})

describe('useRobotStream', () => {
  it('opens nothing with no robot stream, or with no project', async () => {
    const r = rig()
    keep([session([row()], { provider: 'local_media' })])
    const { result } = mount({ deps: r.deps })
    expect(result.current).toBeNull()
    keep([session([row()])])
    const none = mount({ deps: r.deps, projectId: null })
    await settle()
    expect(none.result.current).toBeNull()
    expect(r.sockets).toHaveLength(1)
  })

  it('opens the stream socket and a decoder of the row own codec', async () => {
    const r = rig()
    keep([session([row({ codec: 'avc1.64001f' })])])
    const { result, unmount } = mount({ deps: r.deps })
    await settle()
    expect(result.current?.stream.stream_id).toBe(STREAM)
    expect(r.sockets).toHaveLength(1)
    expect(r.sockets[0].url).toContain(`/sessions/${SESSION}/streams/${STREAM}`)
    expect(r.decoders[0].configs[0].codec).toBe('avc1.64001f')
    unmount()
    expect(r.sockets[0].closes).toBe(1)
    expect(r.decoders[0].status).toBe('closed')
  })

  it('closes the decoder and the socket on a codec change, and opens new ones', async () => {
    const r = rig()
    keep([session([row()])])
    mount({ deps: r.deps })
    await settle()
    keep([session([row({ codec: 'vp8', encoder: 'vp8' })])])
    await settle()
    expect(r.sockets[0].closes).toBe(1)
    expect(r.decoders[0].status).toBe('closed')
    expect(r.sockets).toHaveLength(2)
    expect(r.decoders[1].configs[0].codec).toBe('vp8')
  })

  it('closes both when the session ends', async () => {
    const r = rig()
    keep([session([row()])])
    const { result } = mount({ deps: r.deps })
    await settle()
    keep([session([row()], { status: 'ended' })])
    expect(result.current).toBeNull()
    expect(r.sockets[0].closes).toBe(1)
    expect(r.decoders[0].status).toBe('closed')
  })

  it('closes the socket when the codec cannot be decoded here', async () => {
    const r = rig(false)
    keep([session([row()])])
    const { result } = mount({ deps: r.deps })
    await settle()
    expect(r.sockets[0].closes).toBe(1)
    expect(result.current?.video?.phase).toBe('unsupported')
  })

  it('hands a lidar stream scans to its scan source', async () => {
    const r = rig()
    keep([session([row({ kind: 'scan', codec: 'scan', encoder: null, brain_id: null })])])
    const { result, unmount } = mount({ deps: r.deps, want: 'lidar' })
    const heard: LidarScan[] = []
    const stop = result.current?.scans.subscribe((scan) => heard.push(scan))
    const frame = new ArrayBuffer(1 + 12 + 4)
    const view = new DataView(frame)
    view.setUint8(0, 1)
    view.setUint32(9, 1, true)
    view.setFloat32(13, 2, true)
    act(() => r.sockets[0].onopen?.(new Event('open')))
    act(() => r.sockets[0].onmessage?.({ data: frame } as MessageEvent))
    expect(heard).toHaveLength(1)
    expect(r.decoders).toHaveLength(0)
    stop?.()
    unmount()
    expect(r.sockets[0].closes).toBe(1)
  })
})

// L2 verifier: the hook stays mounted while its stream is gone; when the same stream comes back,
// the new opening starts from nothing (no phase or video figures of the last one).
describe('useRobotStream: a stream that comes back', () => {
  it('shows nothing of the last opening when the same stream comes back', async () => {
    const r = rig()
    keep([session([row()])])
    const { result } = mount({ deps: r.deps })
    await settle()
    opened(r.sockets[0])
    expect(result.current?.phase).toBe('open')
    expect(result.current?.video).not.toBeNull()
    keep([])
    expect(result.current).toBeNull()
    keep([session([row()])])
    expect(r.sockets).toHaveLength(2)
    expect(result.current?.phase).toBe('connecting')
    expect(result.current?.video).toBeNull()
    await settle()
    expect(r.decoders[1].configs).toHaveLength(1)
    expect(result.current?.video).not.toBeNull()
  })
})

// P10 review round 1: the server closes R5 with 4401 when the token it was given expires. That
// stays final for the socket; the window opens a new socket (and decoder) once, after the
// reconnect wait, with a token other than the one that expired. A policy close stays closed.
async function live(
  token: string
): Promise<{ r: UrsRig; hook: RenderHookResult<RobotStreamView | null, RobotStreamInput> }> {
  const r = rig()
  signIn(token)
  keep([session([row()])])
  const hook = mount({ deps: r.deps })
  await settle()
  opened(r.sockets[0])
  return { r, hook }
}

describe('useRobotStream: an expired token', () => {
  it('reopens once with the refreshed token after the server closes for an expired one', async () => {
    const { r, hook } = await live('tok-1')
    expect(helloToken(r.sockets[0])).toBe('tok-1')
    serverCloses(r.sockets[0], 4401)
    expect(hook.result.current?.phase).toBe('closed')
    expect(r.pending()).toHaveLength(0)
    signIn('tok-2')
    expect(r.sockets).toHaveLength(1)
    expect(r.pending().map((t) => t.ms)).toEqual([ROBOT_RECONNECT_MS])
    r.fire()
    await settle()
    expect(r.sockets).toHaveLength(2)
    expect(r.decoders[0].status).toBe('closed')
    expect(r.decoders).toHaveLength(2)
    opened(r.sockets[1])
    expect(helloToken(r.sockets[1])).toBe('tok-2')
    expect(hook.result.current?.phase).toBe('open')
    expect(r.slots.count(SESSION)).toBe(1)
  })

  it('reopens after the wait when the token was refreshed before the server closed', async () => {
    const { r } = await live('tok-1')
    signIn('tok-2')
    expect(r.sockets).toHaveLength(1)
    serverCloses(r.sockets[0], 4401)
    expect(r.pending()).toHaveLength(1)
    r.fire()
    opened(r.sockets[1])
    expect(helloToken(r.sockets[1])).toBe('tok-2')
  })

  it.each([4403, 4404, 1000])(
    'stays closed after close code %i, through a refresh',
    async (code) => {
      const { r } = await live('tok-1')
      serverCloses(r.sockets[0], code)
      signIn('tok-2')
      expect(r.pending()).toHaveLength(0)
      expect(r.sockets).toHaveLength(1)
      expect(r.slots.count(SESSION)).toBe(0)
    }
  )
})

describe('useRobotStream: an expired token, bounded and released', () => {
  it('opens no extra socket on a re-render, nor again for the same token, nor signed out', async () => {
    const { r, hook } = await live('tok-1')
    serverCloses(r.sockets[0], 4401)
    signIn('tok-2')
    r.fire()
    hook.rerender({ projectId: PROJECT, partId: PART, want: 'video' })
    expect(r.sockets).toHaveLength(2)
    opened(r.sockets[1])
    serverCloses(r.sockets[1], 4401)
    expect(r.pending()).toHaveLength(0)
    signIn(null)
    expect(r.pending()).toHaveLength(0)
    expect(r.sockets).toHaveLength(2)
    expect(r.slots.count(SESSION)).toBe(0)
  })

  it('cancels a waiting reopen on unmount and when the stream changes', async () => {
    const first = await live('tok-1')
    serverCloses(first.r.sockets[0], 4401)
    signIn('tok-2')
    first.hook.unmount()
    expect(first.r.pending()).toHaveLength(0)
    const second = await live('tok-3')
    serverCloses(second.r.sockets[0], 4401)
    signIn('tok-4')
    keep([session([row({ codec: 'vp8', encoder: 'vp8' })])])
    await settle()
    expect(second.r.sockets).toHaveLength(2)
    second.r.fire()
    expect(second.r.sockets).toHaveLength(2)
  })
})
