// SOLUSDEV-330 P10-24 (spec 1.19 camera footer): a camera part on a robot computer. The window
// draws the robot's live video on a canvas through the injected decoder (never this computer's
// camera prompt), its footer reads `{fps} fps · {w} x {h} · {encoder} on {computer}`, a computer
// with no encoder reads numbers only, and the socket and the decoder close when the window
// unmounts. A camera part with no robot stream keeps P5's window and opens no socket.
import { act, cleanup, fireEvent, render, screen, type RenderResult } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import { BenchRealtimeContext, type BenchRealtimeData } from '../BenchRealtime'
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchPart, PartView, SessionLink } from '../benchScreen.types'
import type { PartCheck, UnmetNeed } from '../data/benchChecksApi'
import type { BenchLinkRow } from '../data/benchLinkRows'
import { useBenchSessionListStore } from '../data/benchSessionListStore'
import type { WebSocketLike } from '../media/mediaSender'
import type {
  LiveChunk,
  LiveDecoderConfig,
  LiveDecoderInit,
  LiveDecoderLike,
  LiveFrameLike
} from '../robotlink/liveVideo'
import { RobotSocketSlots } from '../robotlink/robotStreamSocket'
import type { RobotHookDeps } from '../robotlink/useRobotStream'
import { CameraWindow, type CameraWindowProps } from './CameraWindow'
import type { MeasureLimitClient } from './MeasureLimitForm'

const PROJECT = '00000000-0000-4000-8000-000000000001'
const PART = '00000000-0000-4000-8000-000000000051'
const SESSION = '00000000-0000-4000-8000-0000000000a1'
const STREAM = '00000000-0000-4000-8000-0000000000b1'
const BRAIN = '00000000-0000-4000-8000-0000000000c1'
const NOW = 2_000_000

class CwrFakeSocket implements WebSocketLike {
  binaryType = 'blob'
  bufferedAmount = 0
  onopen: ((event: Event) => void) | null = null
  onmessage: ((event: MessageEvent) => void) | null = null
  onclose: ((event: CloseEvent) => void) | null = null
  onerror: ((event: Event) => void) | null = null
  closes = 0
  constructor(readonly url: string) {}
  send = (): void => undefined
  close(): void {
    this.closes += 1
  }
}

class CwrFakeDecoder implements LiveDecoderLike {
  status = 'unconfigured'
  readonly configs: LiveDecoderConfig[] = []
  constructor(readonly init: LiveDecoderInit) {}
  state = (): string => this.status
  queueSize = (): number => 0
  configure(config: LiveDecoderConfig): void {
    this.configs.push(config)
    this.status = 'configured'
  }
  decode(chunk: LiveChunk): void {
    expect(chunk.data).toBeDefined()
  }
  reset = (): void => undefined
  close(): void {
    this.status = 'closed'
  }
}

interface CwrRig {
  deps: RobotHookDeps
  sockets: CwrFakeSocket[]
  decoders: CwrFakeDecoder[]
  drawn: number[]
}

function rig(): CwrRig {
  const sockets: CwrFakeSocket[] = []
  const decoders: CwrFakeDecoder[] = []
  const drawn: number[] = []
  const deps: RobotHookDeps = {
    socket: {
      open: (url) => {
        const socket = new CwrFakeSocket(url)
        sockets.push(socket)
        return socket
      },
      token: () => 'tok',
      baseUrl: 'http://localhost:8000/api/v1',
      setTimer: () => () => undefined,
      now: () => NOW,
      slots: new RobotSocketSlots()
    },
    video: {
      makeDecoder: (init) => {
        const decoder = new CwrFakeDecoder(init)
        decoders.push(decoder)
        return decoder
      },
      isConfigSupported: () => Promise.resolve(true),
      now: () => NOW
    },
    drawContext: (canvas) => ({
      canvas,
      drawImage: (_frame, _x, _y, width) => drawn.push(width)
    })
  }
  return { deps, sockets, decoders, drawn }
}

const row = (over: Record<string, unknown> = {}): Record<string, unknown> => ({
  stream_id: STREAM,
  part_id: PART,
  device_id: 'ros:/camera/image_raw',
  kind: 'video',
  codec: 'avc1.64001f',
  width: 640,
  height: 480,
  fps: 30,
  clock: { basis: 'wall', stamped_by: 'device' },
  producer: 'robot-computer',
  brain_id: BRAIN,
  encoder: 'x264',
  status: 'live',
  started_at: '2026-11-23T10:00:00Z',
  ended_at: null,
  end_reason: null,
  units: 0,
  bytes: 0,
  ...over
})

function keep(rows: unknown[], provider = 'hardware'): void {
  const session = { id: SESSION, provider, status: 'active', streams: rows } as BenchSession
  act(() =>
    useBenchSessionListStore.setState({
      kept: {
        scope: { generation: 0, projectId: PROJECT, email: null },
        sessions: [session],
        readAt: 0
      }
    })
  )
}

const computerLink = (over: Partial<SessionLink> = {}): SessionLink => ({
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
const LINKS: BenchLinkRow[] = [{ sessionId: SESSION, mine: true, link: computerLink() }]

const view: PartView = {
  entity_id: PART,
  name: 'front_cam',
  model: null,
  root_id: PART,
  robot_id: null,
  robot_name: null,
  robot_in_graph: null,
  in_graph: true,
  plain: false,
  device_keys: ['ros:/camera/image_raw'],
  channels: [],
  limits: [],
  bands: [],
  status: { kind: 'connected', at: null, session_id: SESSION },
  subassembly: null,
  cad_node_id: null,
  truncated: false
}
const part: BenchPart = { partId: PART, itemId: PART, addedAt: 1, view, kind: 'camera' }
const realtime = { project: PROJECT, ready: true, devices: [] } as unknown as BenchRealtimeData

const wrap = (node: ReactNode): ReactNode => (
  <BenchRealtimeContext.Provider value={realtime}>{node}</BenchRealtimeContext.Provider>
)

function renderWindow(deps: RobotHookDeps, over: Partial<CameraWindowProps> = {}): RenderResult {
  const props: CameraWindowProps = {
    part,
    span: 2,
    check: undefined,
    link: null,
    findings: [],
    pick: undefined,
    onPick: vi.fn(),
    mountedAt: 0,
    projectId: PROJECT,
    links: LINKS,
    deps: { robot: deps, listCameras: () => Promise.resolve([]) },
    ...over
  }
  return render(wrap(<CameraWindow {...props} />))
}

const settle = (): Promise<void> =>
  act(async () => {
    for (let turn = 0; turn < 5; turn += 1) await Promise.resolve()
  })
const footer = (): string | null =>
  document.querySelector('.bench-window__footer')?.textContent ?? null
const frame = (closed: { n: number }): LiveFrameLike => ({
  displayWidth: 1280,
  displayHeight: 720,
  close: () => void (closed.n += 1)
})

beforeEach(() => {
  vi.spyOn(Date, 'now').mockImplementation(() => NOW)
  useBenchSessionListStore.setState({ kept: null })
})

afterEach(() => {
  cleanup()
  useBenchSessionListStore.setState({ kept: null })
  vi.restoreAllMocks()
})

describe('CameraWindow: a robot computer camera', () => {
  it('draws the robot video on a canvas, not this computer camera prompt', async () => {
    const r = rig()
    keep([row()])
    const { container } = renderWindow(r.deps)
    await settle()
    expect(container.querySelector('canvas.bench-camera__video')).not.toBeNull()
    expect(screen.queryByText(BENCH_COPY.camera.pickTitle)).toBeNull()
    expect(r.sockets).toHaveLength(1)
    expect(r.decoders[0].configs[0].codec).toBe('avc1.64001f')
    const closed = { n: 0 }
    act(() => r.decoders[0].init.output(frame(closed)))
    expect(r.drawn).toEqual([1280])
    expect(closed.n).toBe(1)
  })

  it('reads the footer: rate, size, encoder and computer', async () => {
    const r = rig()
    keep([row()])
    renderWindow(r.deps)
    await settle()
    expect(footer()).toBe(BENCH_COPY.window.noData)
    act(() => r.decoders[0].init.output(frame({ n: 0 })))
    expect(footer()).toBe('30 fps · 1280 x 720 · x264 (software) on rover-pi')
  })
})

// P10 on-screen record, defect 3: the robot's picture played while the measure row under it
// read `no data yet` (no measure of a robot camera had reached the ring).
describe('CameraWindow: a robot computer camera, its measures', () => {
  it('never reads `no data yet` under a picture that plays', async () => {
    const r = rig()
    keep([row()])
    const measure = (name: string): PartView['channels'][number] => ({
      name,
      unit: null,
      display: 'plot',
      range: null,
      role: null,
      declared: true,
      live: false
    })
    const measured: BenchPart = {
      ...part,
      view: { ...view, channels: [measure('frame_rate'), measure('brightness')] }
    }
    const { container } = renderWindow(r.deps, { part: measured })
    await settle()
    act(() => r.decoders[0].init.output(frame({ n: 0 })))
    expect(footer()).toBe('30 fps · 1280 x 720 · x264 (software) on rover-pi')
    const body = container.querySelector('.bench-camera')?.textContent ?? ''
    expect(body).not.toContain(BENCH_COPY.window.noData)
  })

  it('reads numbers only for a computer with no encoder', async () => {
    const r = rig()
    keep([row({ encoder: null })])
    renderWindow(r.deps)
    await settle()
    expect(footer()).toBe('No video encoder on rover-pi; numbers only')
    const facts = {
      late: 0,
      rejected: 0,
      fallback_reason: null,
      error: null,
      encoders: [],
      via_brain_id: null
    }
    cleanup()
    keep([])
    renderWindow(r.deps, { link: computerLink({ facts }) })
    expect(footer()).toBe('No video encoder on rover-pi; numbers only')
  })

  it('closes the socket and the decoder when the window unmounts', async () => {
    const r = rig()
    keep([row()])
    const { unmount } = renderWindow(r.deps)
    await settle()
    unmount()
    expect(r.sockets[0].closes).toBe(1)
    expect(r.decoders[0].status).toBe('closed')
  })

  it('opens no socket for a camera on this computer', async () => {
    const r = rig()
    keep([row()], 'local_media')
    const { container } = renderWindow(r.deps)
    await settle()
    expect(r.sockets).toHaveLength(0)
    expect(container.querySelector('canvas')).toBeNull()
  })
})

// SOLUSDEV-330 P5C-05 (amendment C4): a camera part behind a robot computer has the same measure
// limits as one on this computer, so its window shows the same Set limits form.
describe('CameraWindow: a robot computer camera, Set limits', () => {
  const unmet: UnmetNeed = {
    rule_id: 'sensor_out_of_range',
    kind: 'fact',
    name: 'brightness.limit',
    set_in: null,
    text: 'brightness.limit is not set'
  }
  const check: PartCheck = {
    part_id: PART,
    root_id: PART,
    channels: [],
    references: [],
    unmet: [unmet],
    dropped: { off_unit: [], future: [] },
    rules_skipped: 0,
    truncated: false
  }
  const { camera } = BENCH_COPY
  const config = { component: { limits: { values: {} } }, provenance: {} }

  function robotLimits(client: MeasureLimitClient): RenderResult {
    const r = rig()
    keep([row()])
    const props = { check, deps: { robot: r.deps, hardware: client } }
    return renderWindow(r.deps, props)
  }

  function saveBrightness(): void {
    fireEvent.click(screen.getByRole('button', { name: camera.setLimits }))
    const field = screen.getByLabelText(camera.limitLabels.brightness_min_pct)
    fireEvent.change(field, { target: { value: '20' } })
    fireEvent.click(screen.getByRole('button', { name: camera.save }))
  }

  it("shows the form, and saving calls the same client with the part's id", async () => {
    const client = {
      get: vi.fn(() => Promise.resolve({ config, version: 3 })),
      put: vi.fn(() => Promise.resolve({ config, version: 4 }))
    } as unknown as MeasureLimitClient
    const { container } = robotLimits(client)
    await settle()
    expect(container.querySelector('canvas.bench-camera__video')).not.toBeNull()
    saveBrightness()
    await settle()
    expect(client.get).toHaveBeenCalledWith(PROJECT, PART)
    expect(client.put).toHaveBeenCalledWith(PROJECT, PART, expect.anything(), 3)
    expect(screen.getByRole('status')).toHaveTextContent(camera.saved)
  })

  it('a refusal shows the same words as the local view', async () => {
    const client = {
      get: vi.fn(() => Promise.reject(new Error('down'))),
      put: vi.fn()
    } as unknown as MeasureLimitClient
    robotLimits(client)
    await settle()
    saveBrightness()
    await settle()
    expect(screen.getByRole('status')).toHaveTextContent(camera.refused)
    expect(client.put).not.toHaveBeenCalled()
  })
})
