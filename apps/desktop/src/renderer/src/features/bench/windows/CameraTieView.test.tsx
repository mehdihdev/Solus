// SOLUSDEV-330 P5C-05 (spec 1.7; live-bench.md §6, "The part's own camera"): the camera window
// says which camera is the part's own, by its tie. Entries are published into the stream store
// directly (no camera opens; this machine has none); the twins pick runs through the real host
// with a stand-in stream hook and fixed ties, so the pick lands under P5's key.
import { act, fireEvent, render, screen, within, type RenderResult } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { BenchRealtimeContext, type BenchRealtimeData } from '../BenchRealtime'
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchPart, PartView, PartViewChannel } from '../benchScreen.types'
import { BenchRingContext, benchSampleRing } from '../data/benchSampleRing'
import { pickKey, useCameraPickStore, type CameraPick } from '../media/cameraPicks'
import type { LocalCamera } from '../media/cameraSource'
import { CameraStreamHost } from '../media/CameraStreamHost'
import { useCameraStreamStore, type CameraStreamEntry } from '../media/cameraStreamStore'
import type { CameraTie } from '../media/cameraTie'
import type { CameraStreamInput, CameraStreamState } from '../media/useCameraStream'
import type { CameraTies } from '../media/useCameraTies'
import { CamerasGroupWindow } from './CamerasGroupWindow'
import { CameraWindow, type CameraWindowProps } from './CameraWindow'

const PROJECT = 'p1'
const EMAIL = 'a@example.test'
const PA = '00000000-0000-4000-8000-0000000000e1'
const PB = '00000000-0000-4000-8000-0000000000e2'
const PORT = '3-2.1'
const L1 = 'Desk Cam (046d:0825)'
const L2 = 'Twin (1234:5678)'
const NOW = 1_000_000
const { camera } = BENCH_COPY

const ctvChannel = (name: string, display: string): PartViewChannel => ({
  name,
  unit: name === 'frame_rate' ? 'Hz' : null,
  display: display as PartViewChannel['display'],
  range: null,
  role: null,
  declared: true,
  live: false
})
const ctvPart = (id: string, name: string, key = 'uvc:SN-A'): BenchPart => ({
  partId: id,
  itemId: id,
  addedAt: 1,
  kind: 'camera',
  view: {
    entity_id: id,
    name,
    model: null,
    root_id: id,
    robot_id: null,
    robot_name: null,
    robot_in_graph: null,
    in_graph: true,
    plain: false,
    device_keys: [key],
    channels: [ctvChannel('frame', 'video'), ctvChannel('frame_rate', 'plot')],
    limits: [],
    bands: [],
    status: { kind: 'connected', at: null, session_id: null },
    subassembly: null,
    cad_node_id: null,
    truncated: false
  } satisfies PartView
})

const NO_PICK: CameraStreamState = {
  stream: null,
  phase: 'no_pick',
  link: null,
  fps: null,
  width: null,
  height: null,
  behindMs: null,
  lastFrameAt: null,
  recording: false,
  encoderFailed: false
}
const ctvLive = (label: string): CameraStreamState => ({
  ...NO_PICK,
  stream: { getVideoTracks: () => [{ label }] } as unknown as MediaStream,
  phase: 'live',
  fps: 15,
  lastFrameAt: NOW
})

const CAMERAS: LocalCamera[] = [
  { deviceId: 'd1', label: L2 },
  { deviceId: 'd2', label: L2 },
  { deviceId: 'd3', label: L1 }
]

const realtime = { project: PROJECT, ready: true, devices: [] } as unknown as BenchRealtimeData
const ctvWrap = (node: ReactNode): ReactNode => (
  <BenchRealtimeContext.Provider value={realtime}>{node}</BenchRealtimeContext.Provider>
)

/** The window's props with the camera list a test reads back. */
type CtvProps = CameraWindowProps & { deps: { listCameras: () => Promise<LocalCamera[]> } }

const ctvProps = (part: BenchPart, list = vi.fn(() => Promise.resolve(CAMERAS))): CtvProps =>
  ({
    part,
    span: 2,
    check: undefined,
    link: null,
    findings: [],
    pick: undefined,
    onPick: vi.fn(),
    mountedAt: 0,
    projectId: PROJECT,
    deps: { listCameras: list }
  }) satisfies CameraWindowProps

interface CtvEntry {
  tie: CameraTie
  pick?: CameraPick | null
  taken?: readonly string[]
  stream?: CameraStreamState
}

/** Publishes the part's entry with spy actions; a pick plays a live stream. */
interface CtvActions {
  choose: ReturnType<typeof vi.fn>
  forget: ReturnType<typeof vi.fn>
  again: ReturnType<typeof vi.fn>
}

function ctvPublish(partId: string, given: CtvEntry): CtvActions {
  const actions = { choose: vi.fn(), forget: vi.fn(), again: vi.fn() }
  const pick = given.pick ?? null
  const entry: CameraStreamEntry = {
    stream: given.stream ?? (pick === null ? NO_PICK : ctvLive(pick.label)),
    pick,
    tie: given.tie,
    taken: given.taken ?? [],
    ...actions
  }
  act(() => useCameraStreamStore.getState().publish(partId, entry))
  return actions
}

interface CtvView extends RenderResult {
  list: () => Promise<LocalCamera[]>
}

function ctvRender(part = ctvPart(PA, 'desk_cam'), list?: () => Promise<LocalCamera[]>): CtvView {
  const props = ctvProps(part, list ? vi.fn(list) : undefined)
  const view = render(ctvWrap(<CameraWindow {...props} />))
  return { ...view, list: props.deps.listCameras }
}

const settle = (): Promise<void> =>
  act(async () => {
    for (let turn = 0; turn < 5; turn += 1) await Promise.resolve()
  })
const options = (): string[] =>
  within(screen.getByRole('combobox', { name: camera.pickTitle }))
    .getAllByRole('option')
    .map((o) => o.textContent ?? '')

beforeEach(() => {
  vi.spyOn(Date, 'now').mockImplementation(() => NOW)
  localStorage.clear()
  useCameraPickStore.setState({ picks: {} })
  useCameraStreamStore.setState({ entries: {} })
  benchSampleRing.reset()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('CameraTieView: by tie', () => {
  it('looking: only its line; no select, no video, no Change', async () => {
    ctvPublish(PA, { tie: { kind: 'looking' } })
    ctvRender()
    await settle()
    expect(screen.getByText(camera.looking)).toBeInTheDocument()
    expect(screen.queryByRole('combobox')).toBeNull()
    expect(document.querySelector('video')).toBeNull()
    expect(screen.queryByRole('button', { name: camera.change })).toBeNull()
    expect(screen.queryByText(camera.pickTitle)).toBeNull()
  })

  it('here: the video, the label, tiedBySerial and no Change', async () => {
    ctvPublish(PA, {
      tie: { kind: 'here', deviceId: 'd3', label: L1, port: '1-2' },
      stream: ctvLive(L1)
    })
    ctvRender()
    await settle()
    expect(document.querySelector('video.bench-camera__video')).not.toBeNull()
    expect(screen.getByText(L1)).toHaveClass('bench-camera__label')
    expect(screen.getByText(camera.tiedBySerial('1-2'))).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: camera.change })).toBeNull()
    expect(screen.queryByRole('combobox', { name: camera.pickTitle })).toBeNull()
  })

  it('atPort without the pick: its line and Use this camera, no video; the button confirms', async () => {
    const tie: CameraTie = { kind: 'atPort', deviceId: 'd3', label: L1, port: PORT }
    const actions = ctvPublish(PA, { tie })
    ctvRender()
    await settle()
    expect(screen.getByText(camera.atPort(L1, PORT))).toBeInTheDocument()
    expect(document.querySelector('video')).toBeNull()
    expect(screen.queryByRole('combobox')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: camera.pickButton }))
    expect(actions.choose).toHaveBeenCalledTimes(1)
    expect(actions.choose).toHaveBeenCalledWith({ deviceId: 'd3', label: L1 })
  })

  it('atPort with the pick: the video, tiedByPort and Change, which forgets', async () => {
    const tie: CameraTie = { kind: 'atPort', deviceId: 'd3', label: L1, port: PORT }
    const actions = ctvPublish(PA, { tie, pick: { deviceId: 'd3', label: L1 } })
    ctvRender()
    await settle()
    expect(document.querySelector('video')).not.toBeNull()
    expect(screen.getByText(camera.tiedByPort(PORT))).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: camera.change }))
    expect(actions.forget).toHaveBeenCalledTimes(1)
  })

  it('atPort with a pick of another device asks again', async () => {
    const tie: CameraTie = { kind: 'atPort', deviceId: 'd3', label: L1, port: PORT }
    ctvPublish(PA, { tie, pick: { deviceId: 'old', label: L1 } })
    ctvRender()
    await settle()
    expect(screen.getByText(camera.atPort(L1, PORT))).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: camera.change })).toBeNull()
  })

  it.each([
    ['with a port', PORT, camera.absentAtPort(PORT)],
    ['without a port', null, camera.absent]
  ])('absent %s: its line and Look again, which asks again', async (_name, port, line) => {
    const actions = ctvPublish(PA, { tie: { kind: 'absent', port } })
    ctvRender()
    await settle()
    expect(screen.getByText(line)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: camera.lookAgain }))
    expect(actions.again).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('combobox')).toBeNull()
    expect(screen.queryByRole('button', { name: camera.pickButton })).toBeNull()
    expect(document.querySelector('video')).toBeNull()
  })
})

describe('CameraTieView: the person picks', () => {
  it('twins without a pick: its line, then only the options, numbered; a taken one left out', async () => {
    ctvPublish(PA, { tie: { kind: 'twins', port: PORT, options: ['d1', 'd2'] } })
    const first = ctvRender()
    await settle()
    expect(screen.getByText(camera.twins(PORT))).toBeInTheDocument()
    expect(options()).toEqual([camera.numbered(L2, 1), camera.numbered(L2, 2)])
    expect(document.querySelector('video')).toBeNull()
    first.unmount()
    ctvPublish(PA, { tie: { kind: 'twins', port: PORT, options: ['d1', 'd2'] }, taken: ['d1'] })
    ctvRender()
    await settle()
    expect(options()).toEqual([L2])
  })

  it('shared: its line and the prompt of its options; picked, P5 picked line and Change', async () => {
    ctvPublish(PA, { tie: { kind: 'shared', options: ['d3'] } })
    const first = ctvRender()
    await settle()
    expect(screen.getByText(camera.shared)).toBeInTheDocument()
    expect(options()).toEqual([L1])
    first.unmount()
    ctvPublish(PA, {
      tie: { kind: 'shared', options: ['d3'] },
      pick: { deviceId: 'd3', label: L1 }
    })
    ctvRender()
    await settle()
    expect(screen.getByText(camera.picked(L1))).toBeInTheDocument()
    expect(screen.queryByText(camera.shared)).toBeNull()
    expect(screen.getByRole('button', { name: camera.change })).toBeInTheDocument()
  })

  it.each([
    ['cannotTell', camera.cannotTell],
    ['unknown', camera.noPorts]
  ] as const)(
    '%s: its line above the prompt; picked, the P5 body unchanged',
    async (kind, line) => {
      ctvPublish(PA, { tie: { kind } })
      const first = ctvRender()
      await settle()
      const note = screen.getByText(line)
      const title = screen.getByText(camera.pickTitle)
      expect(note.compareDocumentPosition(title) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
      expect(options()).toEqual([camera.numbered(L2, 1), camera.numbered(L2, 2), L1])
      first.unmount()
      ctvPublish(PA, { tie: { kind }, pick: { deviceId: 'd3', label: L1 } })
      ctvRender()
      await settle()
      expect(screen.queryByText(line)).toBeNull()
      expect(screen.getByText(camera.picked(L1))).toBeInTheDocument()
      expect(screen.getByRole('button', { name: camera.change })).toBeInTheDocument()
    }
  )
})

describe('CameraTieView: untied, as P5', () => {
  it('untied: the P5 prompt with a taken device left out; a taken pick asks again', async () => {
    ctvPublish(PA, { tie: { kind: 'untied' }, taken: ['d3'] })
    const first = ctvRender()
    await settle()
    expect(screen.getByText(camera.pickTitle)).toBeInTheDocument()
    expect(options()).toEqual([camera.numbered(L2, 1), camera.numbered(L2, 2)])
    first.unmount()
    ctvPublish(PA, { tie: { kind: 'untied' }, taken: ['d3'], pick: { deviceId: 'd3', label: L1 } })
    ctvRender()
    await settle()
    expect(screen.queryByText(camera.picked(L1))).toBeNull()
    expect(screen.getByText(camera.pickTitle)).toBeInTheDocument()
  })

  it('an entry with no tie reads as untied, P5 exactly', async () => {
    act(() =>
      useCameraStreamStore.getState().publish(PA, {
        stream: NO_PICK,
        pick: null,
        choose: vi.fn(),
        forget: vi.fn()
      })
    )
    ctvRender()
    await settle()
    expect(options()).toEqual([camera.numbered(L2, 1), camera.numbered(L2, 2), L1])
  })

  it('an empty list reads noCamera', async () => {
    ctvPublish(PA, { tie: { kind: 'cannotTell' } })
    ctvRender(undefined, () => Promise.resolve([]))
    await settle()
    expect(screen.getByText(camera.noCamera)).toBeInTheDocument()
  })
})

describe('CameraTieView: picking a twin through the host', () => {
  it('stores the pick under P5 key, then shows pickedTwin with Change', async () => {
    const part = ctvPart(PA, 'desk_cam')
    const tie: CameraTie = { kind: 'twins', port: PORT, options: ['d1', 'd2'] }
    const useTies = (): CameraTies => ({ ties: new Map([[PA, tie]]), again: () => undefined })
    const useStream = (input: CameraStreamInput): CameraStreamState =>
      input.deviceId === null ? NO_PICK : ctvLive(L2)
    const props = ctvProps(part)
    render(
      ctvWrap(
        <>
          <CameraStreamHost
            projectId={PROJECT}
            parts={[part]}
            cameraSessions={new Map()}
            email={EMAIL}
            useStream={useStream}
            useTies={useTies}
          />
          <CameraWindow {...props} />
        </>
      )
    )
    await settle()
    const select = screen.getByRole('combobox', { name: camera.pickTitle })
    fireEvent.change(select, { target: { value: 'd2' } })
    fireEvent.click(screen.getByRole('button', { name: camera.pickButton }))
    await settle()
    expect(useCameraPickStore.getState().picks[pickKey(EMAIL, PROJECT, PA)]).toEqual({
      deviceId: 'd2',
      label: L2
    })
    expect(screen.getByText(camera.pickedTwin(L2, PORT))).toBeInTheDocument()
    expect(screen.getByRole('button', { name: camera.change })).toBeInTheDocument()
  })
})

describe('CameraTieView: replay, no runner, tiles, hostile text', () => {
  it('under Replay none of the tie lines show', async () => {
    ctvPublish(PA, { tie: { kind: 'absent', port: PORT } })
    const props = ctvProps(ctvPart(PA, 'desk_cam'))
    const ring = { ring: benchSampleRing, driven: 'recording' as const }
    render(
      ctvWrap(
        <BenchRingContext.Provider value={ring}>
          <CameraWindow {...props} />
        </BenchRingContext.Provider>
      )
    )
    await settle()
    expect(screen.queryByText(camera.absentAtPort(PORT))).toBeNull()
    expect(screen.queryByRole('button', { name: camera.lookAgain })).toBeNull()
  })

  it('with no runner for the part it draws no camera body', async () => {
    const { list } = ctvRender()
    await settle()
    expect(screen.queryByText(camera.pickTitle)).toBeNull()
    expect(screen.queryByText(camera.looking)).toBeNull()
    expect(list).not.toHaveBeenCalled()
  })

  it('the Cameras window shows each tile its own line', async () => {
    ctvPublish(PA, { tie: { kind: 'absent', port: null } })
    ctvPublish(PB, {
      tie: { kind: 'here', deviceId: 'd3', label: L1, port: '1-2' },
      stream: ctvLive(L1)
    })
    const cameras = [ctvProps(ctvPart(PA, 'left_cam')), ctvProps(ctvPart(PB, 'right_cam'))]
    render(ctvWrap(<CamerasGroupWindow cameras={cameras} span={2} mountedAt={0} />))
    await settle()
    const left = document.querySelector(`[data-bench-tile="${PA}"]`) as HTMLElement
    const right = document.querySelector(`[data-bench-tile="${PB}"]`) as HTMLElement
    expect(within(left).getByText(camera.absent)).toBeInTheDocument()
    expect(within(left).queryByText(camera.tiedBySerial('1-2'))).toBeNull()
    expect(within(right).getByText(camera.tiedBySerial('1-2'))).toBeInTheDocument()
    expect(within(right).queryByText(camera.absent)).toBeNull()
  })

  it('a hostile label and port show as characters', async () => {
    const label = '<b>x</b>'
    const port = '<b>1</b>'
    ctvPublish(PA, { tie: { kind: 'atPort', deviceId: 'd3', label, port } })
    const { container } = ctvRender()
    await settle()
    expect(screen.getByText(camera.atPort(label, port))).toBeInTheDocument()
    expect(container.querySelector('b')).toBeNull()
  })
})
