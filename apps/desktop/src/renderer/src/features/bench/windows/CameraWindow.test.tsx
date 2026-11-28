// SOLUSDEV-330 P5-12: a camera part's window (spec 1.14 W1). With no pick it asks for a camera on
// this computer; picked, it plays the camera's track with its label, the measures as a value and
// a signal select, the camera's footer and the frame's freshness from the stream's last frame.
// The stream's own states read their lines; the Set limits form shows only while the part's
// check lists an unmet `sensor_out_of_range` measure limit. The capture is the camera host's
// (ruling D1.1): each window renders beside a host whose stream hook is a stand-in, and the
// session is the person's own, handed to the host: null sends nothing.
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
  type RenderResult
} from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../../lib/api/client'
import type { Finding } from '../../../lib/api/findings'
import type { BenchSession } from '../../../lib/api/resources'
import { BenchRealtimeContext, type BenchRealtimeData } from '../BenchRealtime'
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchPart, PartView, PartViewChannel } from '../benchScreen.types'
import type { PartCheck, UnmetNeed } from '../data/benchChecksApi'
import { BenchRingContext, benchSampleRing } from '../data/benchSampleRing'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import { useLookStatusStore } from '../looks/lookStatusStore'
import { pickKey, useCameraPickStore } from '../media/cameraPicks'
import type { LocalCamera } from '../media/cameraSource'
import { CameraStreamHost } from '../media/CameraStreamHost'
import { useCameraStreamStore } from '../media/cameraStreamStore'
import { fetchRecordedFrames } from '../media/recordedFrames'
import { RecordedScanProvider } from '../media/RecordedScanContext'
import { createRecordedVideo, type RecordedVideo } from '../media/recordedVideo'
import { RecordedVideoProvider } from '../media/RecordedVideoContext'
import type { RecordedVideoValue } from '../media/recordedVideoPlayback'
import type { RecordingChannel } from '../recordings/recordingApi'
import {
  useCameraStream,
  type CameraStreamInput,
  type CameraStreamState
} from '../media/useCameraStream'
import type { SensorReference } from '../runs/runsApi'
import { CameraBody, CameraWindow, type CameraWindowProps } from './CameraWindow'

vi.mock('../media/recordedFrames', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../media/recordedFrames')>()),
  fetchRecordedFrames: vi.fn()
}))
vi.mock('../media/recordedVideo', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../media/recordedVideo')>()),
  createRecordedVideo: vi.fn()
}))

const PART = '00000000-0000-4000-8000-000000000051'
const PROJECT = 'p1'
const EMAIL = 'a@example.test'
const SESSION = '00000000-0000-4000-8000-0000000000a1'
const DEVICE = 'usb:BENCH-FIXTURE-CAMERA-0001'
const NOW = 1_000_000
const { camera } = BENCH_COPY

const channel = (name: string, unit: string | null, display = 'plot'): PartViewChannel => ({
  name,
  unit,
  display: display as PartViewChannel['display'],
  range: null,
  role: null,
  declared: true,
  live: false
})
const CHANNELS = [
  channel('frame', null, 'video'),
  channel('frame_rate', 'Hz'),
  channel('brightness', '%'),
  channel('frame_signature', 'id'),
  channel('scene_change', '%')
]
const view = (name = 'bench_cam'): PartView => ({
  entity_id: PART,
  name,
  model: null,
  root_id: PART,
  robot_id: null,
  robot_name: null,
  robot_in_graph: null,
  in_graph: true,
  plain: false,
  device_keys: [DEVICE],
  channels: CHANNELS,
  limits: [],
  bands: [],
  status: { kind: 'connected', at: null, session_id: null },
  subassembly: null,
  cad_node_id: null,
  truncated: false
})
const part = (name?: string): BenchPart => ({
  partId: PART,
  itemId: PART,
  addedAt: 1,
  view: view(name),
  kind: 'camera'
})
const need = (name: string): UnmetNeed => ({
  rule_id: 'sensor_out_of_range',
  kind: 'fact',
  name,
  set_in: null,
  text: `${name} is not set`
})
const check = (unmet: UnmetNeed[]): PartCheck => ({
  part_id: PART,
  root_id: PART,
  channels: [],
  references: [],
  unmet,
  dropped: { off_unit: [], future: [] },
  rules_skipped: 0,
  truncated: false
})
const FINDING: Finding = {
  id: 'fa',
  rule_id: 'sensor_out_of_range',
  severity: 'warning',
  source: 'observer',
  status: 'open',
  headline: 'bench_cam picture is dark',
  explanation: '',
  detail: null,
  subjects: [PART],
  evidence: { quantity: 'brightness' },
  count: 1,
  first_seen: '2026-11-18T10:00:00Z',
  last_seen: '2026-11-18T10:00:00Z',
  matrix_cell: null,
  domain: null,
  dismissed_until: null,
  created_at: '2026-11-18T10:00:00Z',
  updated_at: '2026-11-18T10:00:00Z'
}
const realtime: BenchRealtimeData = {
  project: PROJECT,
  ready: true,
  blocked: false,
  clock: 0,
  devices: [],
  receivedAt: 0,
  focused: null,
  events: [],
  eventsFailed: false
}

const fakeStream = (label: string): MediaStream =>
  ({ getVideoTracks: () => [{ label }] }) as unknown as MediaStream

const LIVE: CameraStreamState = {
  stream: fakeStream('USB camera'),
  phase: 'live',
  link: 'open',
  fps: 15,
  width: 640,
  height: 360,
  behindMs: 200,
  lastFrameAt: NOW,
  recording: false,
  encoderFailed: false
}
const NO_PICK: CameraStreamState = {
  ...LIVE,
  stream: null,
  phase: 'no_pick',
  link: null,
  fps: null,
  width: null,
  height: null,
  behindMs: null,
  lastFrameAt: null
}

/** A stand-in for `useCameraStream`: `live` once a camera is picked. */
function streamHook(
  live: Partial<CameraStreamState> = {}
): ReturnType<typeof vi.fn<(input: CameraStreamInput) => CameraStreamState>> {
  return vi.fn((input: CameraStreamInput) =>
    input.deviceId === null ? NO_PICK : { ...LIVE, ...live }
  )
}

const CAMERAS: LocalCamera[] = [
  { deviceId: 'cam-a', label: 'USB camera' },
  { deviceId: 'cam-b', label: 'Second camera' }
]
const key = pickKey(EMAIL, PROJECT, PART)
const pickCamera = (deviceId = 'cam-a', label = 'USB camera'): void => {
  act(() => useCameraPickStore.getState().setPick(key, { deviceId, label }))
}

const wrap = (node: ReactNode): ReactNode => (
  <BenchRealtimeContext.Provider value={realtime}>{node}</BenchRealtimeContext.Provider>
)

/** The window's props, and the host's: its stream hook, the person and their session. */
interface WindowOptions extends Partial<CameraWindowProps> {
  useStream?: typeof useCameraStream
  email?: string | null
  sessionId?: string | null
}

/** The camera window beside the camera host that runs its capture (ruling D1.1). */
interface CwtView extends RenderResult {
  useStream: (input: CameraStreamInput) => CameraStreamState
  listCameras: () => Promise<LocalCamera[]>
}

function renderWindow(options: WindowOptions = {}): CwtView {
  const { useStream = streamHook(), email = EMAIL, sessionId = SESSION, ...props } = options
  const listCameras = props.deps?.listCameras ?? vi.fn(() => Promise.resolve(CAMERAS))
  const all: CameraWindowProps = {
    part: part(),
    span: 2,
    check: undefined,
    link: null,
    findings: [],
    pick: undefined,
    onPick: vi.fn(),
    mountedAt: 0,
    projectId: PROJECT,
    ...props,
    deps: { ...props.deps, listCameras }
  }
  const sessions = new Map(sessionId === null ? [] : [[PART, sessionId]])
  const view = render(
    wrap(
      <>
        <CameraStreamHost
          projectId={PROJECT}
          parts={[all.part]}
          cameraSessions={sessions}
          email={email}
          useStream={useStream}
        />
        <CameraWindow {...all} />
      </>
    )
  )
  return { ...view, useStream, listCameras }
}

const footer = (): Element | null => document.querySelector('.bench-window__footer')

beforeEach(() => {
  vi.spyOn(Date, 'now').mockImplementation(() => NOW)
  localStorage.clear()
  useCameraPickStore.setState({ picks: {} })
  useCameraStreamStore.setState({ entries: {} })
  benchSampleRing.reset()
  act(() => {
    useBenchFindingFocusStore.getState().resetScope()
    useBenchFindingFocusStore.getState().setFindings([{ id: 'fa', at: 1 }])
  })
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('CameraWindow: the pick prompt', () => {
  it('is one camera window of span 2 that asks for a camera and lists the cameras', async () => {
    const { useStream } = renderWindow()
    const region = screen.getByRole('region', { name: 'bench_cam' })
    expect(region).toHaveAttribute('data-kind', 'camera')
    expect(region).toHaveAttribute('data-span', '2')
    expect(within(region).getByText('camera')).toHaveClass('bench-window__kind')
    expect(screen.getByText(camera.pickTitle)).toBeInTheDocument()
    const select = await screen.findByRole('combobox', { name: camera.pickTitle })
    expect(
      within(select)
        .getAllByRole('option')
        .map((o) => o.textContent)
    ).toEqual(['USB camera', 'Second camera'])
    expect(screen.getByRole('button', { name: camera.pickButton })).toBeInTheDocument()
    expect(useStream).toHaveBeenLastCalledWith(expect.objectContaining({ deviceId: null }))
    expect(document.querySelector('video')).toBeNull()
  })

  it('reads noCamera when this computer lists none, or the list is refused', async () => {
    renderWindow({ deps: { listCameras: () => Promise.resolve([]) } })
    expect(await screen.findByText(camera.noCamera)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: camera.pickButton })).toBeNull()
  })

  it('reads noCamera when the list is refused', async () => {
    renderWindow({ deps: { listCameras: () => Promise.reject(new Error('denied')) } })
    expect(await screen.findByText(camera.noCamera)).toBeInTheDocument()
  })

  it("stores the pick under the email's key and shows the picked line", async () => {
    const { useStream } = renderWindow()
    const select = await screen.findByRole('combobox', { name: camera.pickTitle })
    fireEvent.change(select, { target: { value: 'cam-b' } })
    fireEvent.click(screen.getByRole('button', { name: camera.pickButton }))
    expect(useCameraPickStore.getState().picks[key]).toEqual({
      deviceId: 'cam-b',
      label: 'Second camera'
    })
    expect(screen.getByText(camera.picked('Second camera'))).toBeInTheDocument()
    expect(useStream).toHaveBeenLastCalledWith(
      expect.objectContaining({ deviceId: 'cam-b', sessionId: SESSION, projectId: PROJECT })
    )
  })

  it('shows the prompt again after Change camera and forgets the pick', async () => {
    pickCamera()
    renderWindow()
    fireEvent.click(screen.getByRole('button', { name: camera.change }))
    expect(useCameraPickStore.getState().picks[key]).toBeUndefined()
    expect(await screen.findByRole('combobox', { name: camera.pickTitle })).toBeInTheDocument()
  })

  it("reads another person's pick as none", async () => {
    act(() =>
      useCameraPickStore
        .getState()
        .setPick(pickKey('b@example.test', PROJECT, PART), { deviceId: 'cam-a', label: 'x' })
    )
    renderWindow()
    expect(await screen.findByRole('combobox', { name: camera.pickTitle })).toBeInTheDocument()
  })
})

describe('CameraWindow: live', () => {
  it('plays the stream in a muted video with the track label', () => {
    pickCamera()
    renderWindow()
    const video = document.querySelector('video')
    expect(video).not.toBeNull()
    expect(video?.muted).toBe(true)
    expect(video?.srcObject).toBe(LIVE.stream)
    expect(screen.getByText('USB camera', { selector: '.bench-camera__label' })).toBeInTheDocument()
    expect(screen.getByText(camera.picked('USB camera'))).toBeInTheDocument()
  })

  it('reads the camera footer', () => {
    pickCamera()
    renderWindow()
    expect(footer()).toHaveTextContent(/^15 fps · 640 x 360 · 0.2 s behind$/)
  })

  it('reads last data 4 s ago when the frames stopped 4 s ago', () => {
    pickCamera()
    renderWindow({ useStream: streamHook({ lastFrameAt: NOW - 4000 }) })
    expect(footer()).toHaveTextContent('last data 4 s ago')
  })

  it('lists the measures in a signal select and leaves the picture channel out', () => {
    pickCamera()
    renderWindow()
    const select = screen.getByRole('combobox', { name: 'Signal for bench_cam' })
    expect(
      within(select)
        .getAllByRole('option')
        .map((o) => o.textContent)
    ).toEqual(['Frame rate', 'Brightness', 'Frame signature', 'Scene change'])
    expect(document.querySelector('.bench-window__value')).toHaveTextContent('no data yet')
    expect(document.querySelector('.bench-plot')).toBeNull()
  })

  it('reads the opening line, and the failed line', () => {
    pickCamera()
    const { unmount } = renderWindow({
      useStream: streamHook({ phase: 'opening', stream: null })
    })
    expect(screen.getByText(camera.opening)).toBeInTheDocument()
    unmount()
    renderWindow({ useStream: streamHook({ phase: 'failed', stream: null }) })
    expect(screen.getByText(camera.failed)).toBeInTheDocument()
    expect(screen.queryByText(camera.ended)).toBeNull()
  })

  it("reads the encoder's line while the measures go on", () => {
    pickCamera()
    renderWindow({ useStream: streamHook({ encoderFailed: true }) })
    expect(screen.getByText(camera.encoderFailed)).toBeInTheDocument()
  })

  it('reads the reconnecting and the link failed lines, the video still playing', () => {
    pickCamera()
    const { unmount } = renderWindow({ useStream: streamHook({ link: 'reconnecting' }) })
    expect(screen.getByText(camera.reconnecting)).toBeInTheDocument()
    unmount()
    renderWindow({ useStream: streamHook({ link: 'failed' }) })
    expect(screen.getByText(camera.linkFailed)).toBeInTheDocument()
    expect(document.querySelector('video')?.srcObject).toBe(LIVE.stream)
  })

  it('passes no session to the hook while the person has none', () => {
    pickCamera()
    const { useStream } = renderWindow({ sessionId: null })
    expect(useStream).toHaveBeenLastCalledWith(
      expect.objectContaining({ sessionId: null, deviceId: 'cam-a' })
    )
    expect(document.querySelector('video')).not.toBeNull()
  })
})

// SOLUSDEV-330 P7-17: the "SOL is watching" chip (live-bench.md §6, C5: wrist_cam), from the
// look status store the bench feeds from its 5 s session read: no timer, no fetch of its own.
const LOOKS = {
  used: 3,
  cap: 40,
  cadence_s: 5,
  test_running: true,
  in_flight: PART,
  watching: null,
  watching_until: null,
  last_at: null,
  note: null
}

const feedLooks = (looks: Record<string, unknown>): void => {
  const session = {
    id: SESSION,
    provider: 'local_media',
    status: 'active',
    subject: { kind: 'part', root_id: PART, name: 'bench_cam', part_ids: [PART] },
    looks,
    model_calls: { look: 3, narrator: 2 }
  } as unknown as BenchSession
  act(() => useLookStatusStore.getState().setFrom([session]))
}

/** The Cameras window's tile: the camera body beside the host, live. */
const renderLiveTile = (): void => {
  render(
    wrap(
      <>
        <CameraStreamHost
          projectId={PROJECT}
          parts={[part()]}
          cameraSessions={new Map([[PART, SESSION]])}
          email={EMAIL}
          useStream={streamHook()}
        />
        <CameraBody {...replayProps()} />
      </>
    )
  )
}

describe('CameraWindow: the SOL is watching chip', () => {
  afterEach(() => {
    act(() => useLookStatusStore.getState().setFrom(null))
  })

  it('reads SOL is watching, with the tooltip, while a look reads the camera', () => {
    pickCamera()
    feedLooks(LOOKS)
    renderWindow()
    const chip = screen.getByText(BENCH_COPY.look.watching)
    expect(chip).toHaveAttribute('title', 'SOL looked 3 of 40 times · 5 model calls')
    expect(chip.closest('.bench-camera__area')).not.toBeNull()
  })

  it("shows in the camera body, so in the Cameras window's tiles, during a watch", () => {
    pickCamera()
    const until = new Date(NOW + 22_000).toISOString()
    feedLooks({ ...LOOKS, in_flight: null, watching: PART, watching_until: until })
    renderLiveTile()
    expect(screen.getByText('Watching · 0:22')).toBeInTheDocument()
  })

  it('shows no chip while no look reads the camera', () => {
    pickCamera()
    feedLooks({ ...LOOKS, in_flight: null })
    renderWindow()
    expect(screen.queryByText(/SOL is watching|Watching ·/)).toBeNull()
  })

  it('starts no timer and no fetch for the chip', () => {
    pickCamera()
    const timers = vi.spyOn(globalThis, 'setInterval')
    const requests = vi.spyOn(api, 'request')
    const fetches = vi.spyOn(globalThis, 'fetch').mockRejectedValue(new Error('no network'))
    const first = renderWindow()
    const before = { timers: timers.mock.calls.length, requests: requests.mock.calls.length }
    first.unmount()
    feedLooks(LOOKS)
    renderWindow()
    expect(screen.getByText(BENCH_COPY.look.watching)).toBeInTheDocument()
    expect(timers.mock.calls.length - before.timers).toBe(before.timers)
    expect(requests.mock.calls.length - before.requests).toBe(before.requests)
    expect(fetches).not.toHaveBeenCalled()
  })
})

// Ruling D4.3: a camera that stopped mid-stream sends the person to the cable, not another app.
describe('CameraWindow: a camera that stopped', () => {
  it('reads the stopped line for a capture that ended, never the could-not-open line', () => {
    pickCamera()
    renderWindow({ useStream: streamHook({ phase: 'ended', stream: null }) })
    expect(screen.getByText(camera.ended)).toBeInTheDocument()
    expect(camera.ended).toBe(
      'The camera stopped. Check that it is still connected, then take it off the bench and add it again.'
    )
    expect(screen.queryByText(camera.failed)).toBeNull()
  })

  // Round 3, ruling C3.2 (third live pass): an ended capture keeps no live figures for 3 s.
  it.each(['ended', 'failed'] as const)(
    'a capture %s shows the frame footer at once, never the live figures',
    (phase) => {
      pickCamera()
      renderWindow({ useStream: streamHook({ phase, stream: null, lastFrameAt: NOW - 1000 }) })
      expect(footer()).toHaveTextContent(/^last data 1 s ago$/)
      expect(footer()).not.toHaveTextContent('fps')
    }
  )

  it('a capture that ended with no frame reads no data yet', () => {
    pickCamera()
    renderWindow({ useStream: streamHook({ phase: 'failed', stream: null, lastFrameAt: null }) })
    expect(footer()).toHaveTextContent(/^no data yet$/)
  })
})

describe('CameraWindow: no capture', () => {
  it('draws no prompt and no video with no capture of its part (no host runs it)', () => {
    pickCamera()
    render(wrap(<CameraWindow {...replayProps()} />))
    expect(screen.queryByText(camera.pickTitle)).toBeNull()
    expect(screen.queryByRole('button', { name: camera.change })).toBeNull()
    expect(document.querySelector('video')).toBeNull()
    expect(screen.getByRole('region', { name: 'bench_cam' })).toBeInTheDocument()
  })
})

describe('CameraWindow: the measure pick', () => {
  it('shows the stored measure pick once a camera is picked, and sends a new one', () => {
    pickCamera()
    const onPick = vi.fn()
    renderWindow({ pick: 'brightness', onPick })
    const select = screen.getByRole('combobox', { name: 'Signal for bench_cam' })
    expect(select).toHaveValue('brightness')
    fireEvent.change(select, { target: { value: 'scene_change' } })
    expect(onPick).toHaveBeenCalledWith(PART, 'scene_change')
  })
})

describe('CameraWindow: Set limits', () => {
  it('shows the button only for an unmet sensor_out_of_range measure limit', () => {
    pickCamera()
    const { unmount } = renderWindow({ check: check([need('brightness.limit')]) })
    expect(screen.getByRole('button', { name: camera.setLimits })).toBeInTheDocument()
    unmount()
    const second = renderWindow({ check: check([need('position.limit')]) })
    expect(screen.queryByRole('button', { name: camera.setLimits })).toBeNull()
    second.unmount()
    renderWindow({ check: check([]) })
    expect(screen.queryByRole('button', { name: camera.setLimits })).toBeNull()
  })

  it("opens the missing keys' fields", () => {
    pickCamera()
    renderWindow({ check: check([need('frame_rate.limit')]) })
    fireEvent.click(screen.getByRole('button', { name: camera.setLimits }))
    expect(screen.getByLabelText(camera.limitLabels.frame_rate_min_hz)).toBeInTheDocument()
    expect(screen.queryByLabelText(camera.limitLabels.brightness_min_pct)).toBeNull()
  })
})

// SOLUSDEV-330 P5-16 RV1: under Replay the window draws the run's video on a canvas: the segment
// covering the playhead, read 2 s ahead of it, decoded forward, reset on a seek. No camera opens
// and nothing is sent, whatever pick the person stored; no pick prompt and no Change button.
const STARTED = '2026-11-19T14:05:00.000Z'
const T0 = Date.parse(STARTED)
const SEGMENT_ROW: SensorReference = {
  artifact_id: 'v1',
  timestamp: STARTED,
  kind: 'camera',
  device_id: DEVICE,
  segment: {
    from_at: STARTED,
    to_at: new Date(T0 + 60_000).toISOString(),
    codec: 'avc1.42E01F',
    producer: 'solus-desktop'
  }
}
const fetchFrames = vi.mocked(fetchRecordedFrames)
const makeVideo = vi.mocked(createRecordedVideo)

function fakeVideo(): RecordedVideo & Record<keyof RecordedVideo, ReturnType<typeof vi.fn>> {
  return { feed: vi.fn(), show: vi.fn(), reset: vi.fn(), close: vi.fn() }
}

function replayValue(playheadMs: number): RecordedVideoValue {
  return {
    projectId: PROJECT,
    runId: 'run-1',
    startedAt: STARTED,
    sensors: [SEGMENT_ROW],
    playheadMs
  }
}

const replayRing = { ring: benchSampleRing, driven: 'recording' as const }

function replayTree(playheadMs: number, props: CameraWindowProps): ReactNode {
  return wrap(
    <BenchRingContext.Provider value={replayRing}>
      <RecordedVideoProvider value={replayValue(playheadMs)}>
        <CameraWindow {...props} />
      </RecordedVideoProvider>
    </BenchRingContext.Provider>
  )
}

function replayProps(): CameraWindowProps {
  return {
    part: part(),
    span: 2,
    check: undefined,
    link: null,
    findings: [],
    pick: undefined,
    onPick: vi.fn(),
    mountedAt: 0,
    projectId: PROJECT,
    deps: { listCameras: vi.fn(() => Promise.resolve(CAMERAS)) }
  }
}

const converted = (channels: RecordingChannel[]): ReactNode => (
  <RecordedScanProvider value={{ ...replayValue(5000), channels }}>
    {replayTree(5000, replayProps())}
  </RecordedScanProvider>
)
const topicOf = (deviceId: string): RecordingChannel =>
  ({ deviceId, topic: '/camera/image_raw' }) as RecordingChannel
const flushReads = (): Promise<void> => act(async () => {})
/** A frames body with no unit (1.5). */
const emptyBody = (): ArrayBuffer => new Uint8Array([0x53, 0x56, 0x55, 0x31, 0, 0, 0, 0]).buffer

describe('CameraWindow: Replay', () => {
  let video: ReturnType<typeof fakeVideo>
  beforeEach(() => {
    video = fakeVideo()
    makeVideo.mockReset().mockReturnValue(video)
    fetchFrames.mockReset().mockImplementation(async () => emptyBody())
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
  })

  it('draws on a canvas, reads recorded video and reads the frames 2 s ahead', async () => {
    pickCamera()
    render(replayTree(5000, replayProps()))
    await flushReads()

    expect(document.querySelector('video')).toBeNull()
    expect(document.querySelector('canvas')).not.toBeNull()
    expect(screen.getByText(camera.recordedVideo)).toBeInTheDocument()
    expect(fetchFrames).toHaveBeenCalledTimes(1)
    expect(fetchFrames.mock.calls[0].slice(0, 4)).toEqual([
      PROJECT,
      'run-1',
      'v1',
      { fromMs: 5000, toMs: 7000 }
    ])
    expect(fetchFrames.mock.calls[0][4]?.signal).toBeInstanceOf(AbortSignal)
    expect(video.feed).toHaveBeenCalledWith([])
    expect(video.show).toHaveBeenLastCalledWith((T0 + 5000) * 1000)
    expect(footer()).toHaveTextContent(BENCH_COPY.session.drivenByRecording)
  })

  it('reads the next 2 s near the end of the last read, and resets on a seek', async () => {
    const props = replayProps()
    const { rerender } = render(replayTree(5000, props))
    await flushReads()
    rerender(replayTree(5500, props))
    await flushReads()
    expect(fetchFrames).toHaveBeenCalledTimes(1)
    rerender(replayTree(6100, props))
    await flushReads()
    expect(fetchFrames.mock.calls[1][3]).toEqual({ fromMs: 7000, toMs: 9000 })
    expect(video.reset).not.toHaveBeenCalled()

    rerender(replayTree(1000, props))
    await flushReads()
    expect(video.reset).toHaveBeenCalledTimes(1)
    expect(fetchFrames.mock.calls[2][3]).toEqual({ fromMs: 1000, toMs: 3000 })
  })

  // Entry 6: a jump back inside what was already read is a seek too.
  it('resets and reads from the playhead on a jump back inside the read range', async () => {
    const props = replayProps()
    const { rerender } = render(replayTree(5000, props))
    await flushReads()
    for (const at of [5500, 6100, 7100, 8100]) {
      rerender(replayTree(at, props))
      await flushReads()
    }
    expect(video.reset).not.toHaveBeenCalled()

    rerender(replayTree(6000, props))
    await flushReads()
    expect(video.reset).toHaveBeenCalledTimes(1)
    expect(fetchFrames.mock.calls.at(-1)?.[3]).toEqual({ fromMs: 6000, toMs: 8000 })
    expect(video.show).toHaveBeenLastCalledWith((T0 + 6000) * 1000)
  })

  it('reads videoUnavailable when a read fails', async () => {
    fetchFrames.mockRejectedValue(new Error('refused'))
    render(replayTree(5000, replayProps()))
    await flushReads()
    expect(screen.getByText(camera.videoUnavailable)).toBeInTheDocument()
  })
})

describe('CameraWindow: a converted recording (P6-24: its topic; JPEG pictures, never H.264)', () => {
  beforeEach(() => {
    makeVideo.mockReset().mockReturnValue(fakeVideo())
    fetchFrames.mockReset().mockImplementation(async () => emptyBody())
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
  })

  it('reads recorded video · from its topic, and the plain label for an unnamed device', async () => {
    const { unmount } = render(converted([topicOf(DEVICE)]))
    await flushReads()
    expect(screen.getByText('recorded video · from /camera/image_raw')).toBeInTheDocument()
    unmount()
    render(converted([topicOf('other')]))
    await flushReads()
    expect(screen.getByText(camera.recordedVideo)).toBeInTheDocument()
  })

  it('plays a JPEG camera’s pictures on the canvas through createImageBitmap', async () => {
    const real =
      await vi.importActual<typeof import('../media/recordedVideo')>('../media/recordedVideo')
    const [drawImage, h264] = [vi.fn(), vi.fn()]
    const noop = Object.fromEntries(
      ['configure', 'flush', 'reset', 'close'].map((k) => [k, vi.fn()])
    )
    const decoder = { ...noop, state: 'configured', decode: h264 } as never
    const picture = { codedWidth: 640, codedHeight: 360, close: vi.fn() }
    const frameOfBitmap = (_bitmap: unknown, timestamp: number): never =>
      ({ ...picture, timestamp }) as never
    const createImageBitmap = vi.fn(async (picture: Blob) => ({ close: vi.fn(), picture }))
    const deps = { makeDecoder: () => decoder, createImageBitmap, frameOfBitmap }
    makeVideo.mockImplementation((_, draw, failed) => real.createRecordedVideo(deps, draw, failed))
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(function () {
      return { drawImage, clearRect: vi.fn() }
    } as unknown as HTMLCanvasElement['getContext'])
    const jpeg = new Uint8Array(26)
    jpeg.set([0x53, 0x56, 0x55, 0x31, 0, 1, 0, 0, 0, 0, 0, 14, 1])
    new DataView(jpeg.buffer).setBigInt64(13, BigInt((T0 + 5000) * 1000))
    jpeg.set([0xff, 0xd8, 0xff, 0xe0, 7], 21)
    fetchFrames.mockReset().mockResolvedValue(jpeg.buffer)

    render(converted([topicOf(DEVICE)]))
    await flushReads()
    await flushReads()
    expect(createImageBitmap.mock.calls.map(([picture]) => picture.type)).toEqual(['image/jpeg'])
    expect(drawImage.mock.calls[0][0]).toMatchObject({ timestamp: (T0 + 5000) * 1000 })
    expect(h264).not.toHaveBeenCalled()
  })
})

describe('CameraWindow: Replay opens no camera', () => {
  beforeEach(() => {
    makeVideo.mockReset().mockReturnValue(fakeVideo())
    fetchFrames.mockReset().mockImplementation(async () => emptyBody())
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
  })

  // Ruling D1.1: under Replay the host keeps the live capture running; the window draws the
  // recorded video and shows nothing of the live capture.
  it('shows no pick prompt, no Change camera and no live video while the host captures on', async () => {
    pickCamera()
    const useStream = streamHook()
    render(
      <>
        <CameraStreamHost
          projectId={PROJECT}
          parts={[part()]}
          cameraSessions={new Map([[PART, SESSION]])}
          email={EMAIL}
          useStream={useStream}
        />
        {replayTree(0, replayProps())}
      </>
    )
    await flushReads()
    expect(useStream).toHaveBeenLastCalledWith(
      expect.objectContaining({ deviceId: 'cam-a', sessionId: SESSION })
    )
    expect(document.querySelector('video')).toBeNull()
    expect(screen.queryByText(camera.pickTitle)).toBeNull()
    expect(screen.queryByRole('button', { name: camera.change })).toBeNull()
  })

  it('never calls getUserMedia with a stored pick', async () => {
    const getUserMedia = vi.fn()
    const enumerateDevices = vi.fn(async () => [])
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia, enumerateDevices }
    })
    pickCamera()
    render(replayTree(0, replayProps()))
    await flushReads()
    expect(getUserMedia).not.toHaveBeenCalled()
    expect(enumerateDevices).not.toHaveBeenCalled()
    expect(screen.queryByText(camera.picked('USB camera'))).toBeNull()
  })
})

// Entry 22: a Cameras tile's footer follows the frame's own rules, the same function.
describe('CameraBody: the tile footer', () => {
  beforeEach(() => {
    makeVideo.mockReset().mockReturnValue(fakeVideo())
    fetchFrames.mockReset().mockImplementation(async () => emptyBody())
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
  })

  const tileFooter = (): Element | null => document.querySelector('.bench-camera__footer')

  function renderTile(useStream: typeof useCameraStream): void {
    const props = replayProps()
    render(
      wrap(
        <>
          <CameraStreamHost
            projectId={PROJECT}
            parts={[props.part]}
            cameraSessions={new Map([[PART, SESSION]])}
            email={EMAIL}
            useStream={useStream}
          />
          <CameraBody {...props} />
        </>
      )
    )
  }

  it('reads no data yet while a picked camera has sent no frame, as a lone window does', () => {
    pickCamera()
    renderTile(streamHook({ lastFrameAt: null, phase: 'opening', stream: null }))
    expect(tileFooter()).toHaveTextContent(/^no data yet$/)
  })

  it('reads last data 4 s ago when the frames stopped 4 s ago', () => {
    pickCamera()
    renderTile(streamHook({ lastFrameAt: NOW - 4000 }))
    expect(tileFooter()).toHaveTextContent(/^last data 4 s ago$/)
  })

  it('reads last data at once when the capture ended, as a lone window does', () => {
    pickCamera()
    renderTile(streamHook({ phase: 'ended', stream: null, lastFrameAt: NOW - 1000 }))
    expect(tileFooter()).toHaveTextContent(/^last data 1 s ago$/)
  })

  it('reads the camera footer while frames come', () => {
    pickCamera()
    renderTile(streamHook())
    expect(tileFooter()).toHaveTextContent(/^15 fps · 640 x 360 · 0.2 s behind$/)
  })

  it('reads driven by the recording under Replay', async () => {
    pickCamera()
    render(
      wrap(
        <BenchRingContext.Provider value={replayRing}>
          <RecordedVideoProvider value={replayValue(5000)}>
            <CameraBody {...replayProps()} />
          </RecordedVideoProvider>
        </BenchRingContext.Provider>
      )
    )
    await flushReads()
    expect(tileFooter()).toHaveTextContent(BENCH_COPY.session.drivenByRecording)
  })
})

describe('CameraWindow: findings and text', () => {
  it('rings the frame for a finding on the part', () => {
    pickCamera()
    renderWindow({ findings: [FINDING] })
    expect(screen.getByRole('region', { name: 'bench_cam' })).toHaveClass('bench-window--finding')
  })

  it('renders the camera label and the part name as text', async () => {
    pickCamera('cam-a', '<b>cam</b>')
    renderWindow({
      part: part('<b>arm</b>'),
      useStream: streamHook({ stream: fakeStream('<b>track</b>') })
    })
    expect(screen.getByText('<b>track</b>')).toBeInTheDocument()
    expect(screen.getByText(camera.picked('<b>cam</b>'))).toBeInTheDocument()
    expect(screen.getByRole('region', { name: '<b>arm</b>' })).toBeInTheDocument()
    await waitFor(() => expect(document.querySelector('b')).toBeNull())
  })
})
