// SOLUSDEV-330 P10-24 (spec 1.19): a lidar part on a robot computer. With no scan source of its
// own, the window opens the robot stream of the part (a scan or points row of a robot session)
// and draws its live scans through the `ScanSource` P5 built; the socket closes on unmount. A
// window handed a source, or a part with no robot stream, opens no socket.
import { act, cleanup, render, screen, type RenderResult } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import { BenchRealtimeContext, type BenchRealtimeData } from '../BenchRealtime'
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchPart, PartView } from '../benchScreen.types'
import { useBenchSessionListStore } from '../data/benchSessionListStore'
import type { WebSocketLike } from '../media/mediaSender'
import { RobotSocketSlots } from '../robotlink/robotStreamSocket'
import type { RobotHookDeps } from '../robotlink/useRobotStream'
import type { ScanSource } from './lidarScan'
import { LidarWindow, type LidarWindowProps } from './LidarWindow'

const PROJECT = '00000000-0000-4000-8000-000000000001'
const PART = '00000000-0000-4000-8000-000000000031'
const SESSION = '00000000-0000-4000-8000-0000000000a1'
const STREAM = '00000000-0000-4000-8000-0000000000b2'

class LwrFakeSocket implements WebSocketLike {
  binaryType = 'blob'
  bufferedAmount = 0
  onopen: ((event: Event) => void) | null = null
  onmessage: ((event: MessageEvent) => void) | null = null
  onclose: ((event: CloseEvent) => void) | null = null
  onerror: ((event: Event) => void) | null = null
  readonly sent: string[] = []
  closes = 0
  constructor(readonly url: string) {}
  send(data: string): void {
    this.sent.push(data)
  }
  close(): void {
    this.closes += 1
  }
}

interface LwrRig {
  deps: RobotHookDeps
  sockets: LwrFakeSocket[]
}

function rig(): LwrRig {
  const sockets: LwrFakeSocket[] = []
  const deps: RobotHookDeps = {
    socket: {
      open: (url) => {
        const socket = new LwrFakeSocket(url)
        sockets.push(socket)
        return socket
      },
      token: () => 'tok',
      baseUrl: 'http://localhost:8000/api/v1',
      setTimer: () => () => undefined,
      now: () => 7,
      slots: new RobotSocketSlots()
    },
    video: {
      makeDecoder: () => {
        throw new Error('a lidar makes no decoder')
      },
      isConfigSupported: () => Promise.resolve(false),
      now: () => 7
    },
    drawContext: () => null
  }
  return { deps, sockets }
}

function keep(kind: 'scan' | 'points' | 'video', provider = 'hardware'): void {
  const row = {
    stream_id: STREAM,
    part_id: PART,
    device_id: 'ros:/scan',
    kind,
    codec: kind === 'video' ? 'vp8' : kind,
    width: null,
    height: null,
    fps: null,
    status: 'live',
    started_at: '2026-11-23T10:00:00Z',
    ended_at: null,
    end_reason: null,
    units: 0,
    bytes: 0
  }
  const session = { id: SESSION, provider, status: 'active', streams: [row] } as BenchSession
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

/** A polar scan frame: kind 1, angle min, step, count, ranges. */
function polarFrame(count: number): ArrayBuffer {
  const frame = new ArrayBuffer(1 + 12 + 4 * count)
  const view = new DataView(frame)
  view.setUint8(0, 1)
  view.setFloat32(5, 0.1, true)
  view.setUint32(9, count, true)
  for (let i = 0; i < count; i += 1) view.setFloat32(13 + 4 * i, 1 + i, true)
  return frame
}

const view: PartView = {
  entity_id: PART,
  name: 'top lidar',
  model: null,
  root_id: PART,
  robot_id: null,
  robot_name: null,
  robot_in_graph: null,
  in_graph: true,
  plain: false,
  device_keys: ['ros:/scan'],
  channels: [],
  limits: [],
  bands: [],
  status: { kind: 'connected', at: null, session_id: SESSION },
  subassembly: null,
  cad_node_id: null,
  truncated: false
}
const part: BenchPart = { partId: PART, itemId: PART, addedAt: 1, view, kind: 'lidar' }
const realtime = { project: PROJECT, ready: true, devices: [] } as unknown as BenchRealtimeData

function renderWindow(over: Partial<LidarWindowProps>): RenderResult {
  const props: LidarWindowProps = {
    part,
    span: 2,
    check: undefined,
    link: null,
    findings: [],
    pick: undefined,
    onPick: () => undefined,
    mountedAt: 0,
    ...over
  }
  return render(
    <BenchRealtimeContext.Provider value={realtime}>
      <LidarWindow {...props} />
    </BenchRealtimeContext.Provider>
  )
}

const scanImage = (): HTMLElement | null =>
  screen.queryByRole('img', { name: BENCH_COPY.window.kinds.lidar })

beforeEach(() => useBenchSessionListStore.setState({ kept: null }))
afterEach(() => {
  cleanup()
  useBenchSessionListStore.setState({ kept: null })
})

describe('LidarWindow: a robot computer lidar', () => {
  it('draws the live scans of the robot stream through its scan source', () => {
    const r = rig()
    keep('scan')
    const { unmount } = renderWindow({ robot: r.deps })
    expect(screen.getByText(BENCH_COPY.lidar.noScan)).toBeInTheDocument()
    expect(r.sockets).toHaveLength(1)
    expect(r.sockets[0].url).toContain(`/streams/${STREAM}`)
    act(() => r.sockets[0].onopen?.(new Event('open')))
    act(() => r.sockets[0].onmessage?.({ data: polarFrame(8) } as MessageEvent))
    expect(scanImage()).not.toBeNull()
    expect(screen.queryByText(BENCH_COPY.lidar.noScan)).toBeNull()
    unmount()
    expect(r.sockets[0].closes).toBe(1)
  })

  it('opens no socket when the window has a source of its own', () => {
    const r = rig()
    keep('scan')
    const source: ScanSource = { subscribe: () => () => undefined }
    renderWindow({ robot: r.deps, source })
    expect(r.sockets).toHaveLength(0)
  })

  it('opens no socket for a part with no robot scan stream', () => {
    const r = rig()
    keep('video')
    renderWindow({ robot: r.deps })
    keep('scan', 'local_media')
    expect(r.sockets).toHaveLength(0)
  })
})
