// SOLUSDEV-330 P5-12: the Cameras window (spec 1.14 W2; ruling 6): two or more camera parts make
// one window of kind `cameras`, titled `Cameras · N`, with the camera bodies two to a row, each
// with its own name, finding tags and pick. Each tile's capture is the camera host's (ruling D1.1).
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { act, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Finding } from '../../../lib/api/findings'
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchPart, PartView, PartViewChannel } from '../benchScreen.types'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import { pickKey, useCameraPickStore } from '../media/cameraPicks'
import { CameraStreamHost } from '../media/CameraStreamHost'
import { useCameraStreamStore } from '../media/cameraStreamStore'
import type { CameraStreamInput, CameraStreamState } from '../media/useCameraStream'
import type { CameraWindowProps } from './CameraWindow'
import { CamerasGroupWindow } from './CamerasGroupWindow'

const PROJECT = 'p1'
const EMAIL = 'a@example.test'
const NOW = 1_000_000
const { camera } = BENCH_COPY
const ids = ['a', 'b', 'c', 'd'].map((n) => `00000000-0000-4000-8000-0000000000${n}1`)

const CHANNELS: PartViewChannel[] = [
  {
    name: 'frame',
    unit: null,
    display: 'video',
    range: null,
    role: null,
    declared: true,
    live: false
  }
]
const view = (id: string, name: string): PartView => ({
  entity_id: id,
  name,
  model: null,
  root_id: id,
  robot_id: null,
  robot_name: null,
  robot_in_graph: null,
  in_graph: true,
  plain: false,
  device_keys: [`usb:${name}`],
  channels: CHANNELS,
  limits: [],
  bands: [],
  status: { kind: 'connected', at: null, session_id: null },
  subassembly: null,
  cad_node_id: null,
  truncated: false
})
const part = (id: string, name: string): BenchPart => ({
  partId: id,
  itemId: id,
  addedAt: 1,
  view: view(id, name),
  kind: 'camera'
})
const finding = (id: string, subject: string): Finding => ({
  id,
  rule_id: 'sensor_frozen',
  severity: 'warning',
  source: 'observer',
  status: 'open',
  headline: 'shows the same picture',
  explanation: '',
  detail: null,
  subjects: [subject],
  evidence: { quantity: 'frame_signature' },
  count: 1,
  first_seen: '2026-11-18T10:00:00Z',
  last_seen: '2026-11-18T10:00:00Z',
  matrix_cell: null,
  domain: null,
  dismissed_until: null,
  created_at: '2026-11-18T10:00:00Z',
  updated_at: '2026-11-18T10:00:00Z'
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
const useStream = vi.fn((input: CameraStreamInput) =>
  input.deviceId === null
    ? NO_PICK
    : { ...NO_PICK, phase: 'live' as const, fps: 15, width: 640, height: 360, lastFrameAt: NOW }
)

function cameraProps(n: number): CameraWindowProps[] {
  return ids.slice(0, n).map((id, i) => ({
    part: part(id, `cam_${i + 1}`),
    span: 2,
    check: undefined,
    link: null,
    findings: i === 0 ? [finding('fa', id)] : [],
    pick: undefined,
    onPick: vi.fn(),
    mountedAt: 0,
    projectId: PROJECT,
    deps: { listCameras: () => Promise.resolve([]) }
  }))
}

/** The Cameras window beside the camera host that runs each tile's capture (ruling D1.1). */
function renderGroup(n: number, span: 2 | 4 = 4): void {
  const cameras = cameraProps(n)
  render(
    <>
      <CameraStreamHost
        projectId={PROJECT}
        parts={cameras.map((c) => c.part)}
        cameraSessions={new Map()}
        email={EMAIL}
        useStream={useStream}
      />
      <CamerasGroupWindow cameras={cameras} span={span} mountedAt={0} />
    </>
  )
}

const tiles = (): HTMLElement[] => [...document.querySelectorAll<HTMLElement>('[data-bench-tile]')]

beforeEach(() => {
  vi.spyOn(Date, 'now').mockImplementation(() => NOW)
  localStorage.clear()
  useCameraPickStore.setState({ picks: {} })
  useCameraStreamStore.setState({ entries: {} })
  act(() => {
    useBenchFindingFocusStore.getState().resetScope()
    useBenchFindingFocusStore.getState().setFindings([{ id: 'fa', at: 1 }])
  })
})

afterEach(() => {
  vi.restoreAllMocks()
  useStream.mockClear()
})

describe('CamerasGroupWindow', () => {
  it('makes two cameras one window titled Cameras · 2 with two bodies', () => {
    renderGroup(2)
    const region = screen.getByRole('region', { name: camera.group(2) })
    expect(region).toHaveAttribute('data-kind', 'cameras')
    expect(region).toHaveAttribute('data-span', '4')
    expect(within(region).getByText('cameras')).toHaveClass('bench-window__kind')
    expect(tiles()).toHaveLength(2)
    expect(region).toHaveAttribute('data-bench-part', `${ids[0]} ${ids[1]}`)
  })

  it('gives each body its own name, tag and pick', () => {
    act(() =>
      useCameraPickStore
        .getState()
        .setPick(pickKey(EMAIL, PROJECT, ids[1]), { deviceId: 'cam-b', label: 'Second camera' })
    )
    renderGroup(2)
    const [first, second] = tiles()
    expect(within(first).getByText('cam_1')).toBeInTheDocument()
    expect(within(first).getByRole('button', { name: 'Finding F1' })).toBeInTheDocument()
    expect(within(first).getByText(camera.pickTitle)).toBeInTheDocument()
    expect(within(second).getByText('cam_2')).toBeInTheDocument()
    expect(within(second).queryByRole('button', { name: 'Finding F1' })).toBeNull()
    expect(within(second).getByText(camera.picked('Second camera'))).toBeInTheDocument()
    expect(useStream).toHaveBeenCalledWith(expect.objectContaining({ deviceId: 'cam-b' }))
    expect(screen.getByRole('region', { name: camera.group(2) })).toHaveClass(
      'bench-window--finding'
    )
  })

  it('lays four cameras out two to a row', () => {
    renderGroup(4)
    expect(screen.getByRole('region', { name: camera.group(4) })).toBeInTheDocument()
    const grid = document.querySelector('.bench-camera-tiles')
    expect(grid?.querySelectorAll('[data-bench-tile]')).toHaveLength(4)
    const sheet = fs.readFileSync(
      path.join(path.dirname(fileURLToPath(import.meta.url)), 'benchWindows.css'),
      'utf8'
    )
    expect(sheet).toMatch(
      /\.bench-camera-tiles\s*\{[^}]*grid-template-columns:\s*repeat\(2,\s*minmax\(0,\s*1fr\)\)/
    )
  })
})
