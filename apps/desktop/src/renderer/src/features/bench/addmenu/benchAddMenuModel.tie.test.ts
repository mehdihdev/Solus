// SOLUSDEV-330 P5C-05 (spec 1.8; live-bench.md §7, "A camera part's own camera in the menu"): a
// camera part's row reads whether its own camera answers its binding, and the menu counts the
// cameras not tied to a part this person can see. The model draws what it was sent: it derives
// no binding the server did not give and names no camera.
import { describe, expect, it } from 'vitest'
import { BENCH_COPY } from '../benchCopy.constants'
import type { PartView } from '../benchScreen.types'
import type { CamerasHereAnswer } from '../media/cameraTie'
import {
  buildAddMenu,
  CT_VIEWS_CAP,
  type AddMenuHardwareRow,
  type AddMenuInput,
  type AddMenuModel
} from './benchAddMenuModel'
import type { CameraPresence } from './useBenchAddSources'

const NOW = Date.parse('2026-11-23T12:00:00Z')
const { menu } = BENCH_COPY
const BAMT_VIDEO = [
  {
    name: 'frame',
    unit: null,
    display: 'video',
    range: null,
    role: null,
    declared: true,
    live: true
  }
] as PartView['channels']

const bamtCam = (id: string, key: string | null): PartView => ({
  entity_id: id,
  name: id,
  model: null,
  root_id: id,
  robot_id: null,
  robot_name: null,
  robot_in_graph: null,
  in_graph: true,
  plain: false,
  device_keys: key === null ? [] : [key],
  channels: BAMT_VIDEO,
  limits: [],
  bands: [],
  status: { kind: 'not_connected', at: null, session_id: null },
  subassembly: null,
  cad_node_id: null,
  truncated: false
})

const bamtAnswer = (claims: number[][], unclaimed = 0): CamerasHereAnswer => ({
  ok: true,
  cameras: claims.map((c, i) => ({
    label: `Cam ${i}`,
    port: `1-${i + 1}`,
    claims: c,
    sameLabel: 1
  })),
  unclaimed
})

const bamtPresence = (
  answer: CamerasHereAnswer | null,
  bindings: readonly string[]
): CameraPresence => ({ any: true, answer, bindings })

const bamtBuild = (extra: Partial<AddMenuInput>): AddMenuModel =>
  buildAddMenu({ views: [], items: [], runs: [], now: NOW, ...extra })

function bamtRow(
  views: PartView[],
  cameraHere: AddMenuInput['cameraHere'],
  id: string
): AddMenuHardwareRow | undefined {
  const rows = bamtBuild({ views, cameraHere }).groups.flatMap((g) => g.rows)
  return rows.find((r): r is AddMenuHardwareRow => r.type === 'hardware' && r.key === id)
}

describe('buildAddMenu: a camera part row reads its own camera', () => {
  const serial = bamtCam('serial_cam', 'uvc:SN-A')
  const ported = bamtCam('port_cam', 'uvc:port-3-2.1')
  const views = [serial, ported]

  it('reads partCameraHere with Add when a camera answers its serial', () => {
    const row = bamtRow(
      views,
      bamtPresence(bamtAnswer([[0]]), ['SN-A', 'port-3-2.1']),
      'serial_cam'
    )
    expect(row).toMatchObject({ status: menu.partCameraHere, connected: true })
    expect(row?.add).toEqual({ id: 'serial_cam', kind: 'part' })
  })

  it('reads partCameraAtPort with Add when a camera is in its port', () => {
    const row = bamtRow(views, bamtPresence(bamtAnswer([[1]]), ['SN-A', 'port-3-2.1']), 'port_cam')
    expect(row).toMatchObject({ status: menu.partCameraAtPort, connected: true })
    expect(row?.add).toEqual({ id: 'port_cam', kind: 'part' })
  })

  it('reads partCameraAbsent with no Add when no camera answers it', () => {
    const presence = bamtPresence(bamtAnswer([[1]]), ['SN-A', 'port-3-2.1'])
    const row = bamtRow(views, presence, 'serial_cam')
    expect(row).toMatchObject({ status: menu.partCameraAbsent, connected: false, add: null })
  })

  it("reads P5's words when the answer is not ok, the binding was not asked, or no uvc key", () => {
    const refused: CamerasHereAnswer = { ok: false, reason: 'unsupported' }
    expect(bamtRow(views, bamtPresence(refused, ['SN-A']), 'serial_cam')).toMatchObject({
      status: menu.cameraHere,
      connected: true
    })
    const notAsked = bamtPresence(bamtAnswer([[0]]), ['port-3-2.1'])
    expect(bamtRow(views, notAsked, 'serial_cam')?.status).toBe(menu.cameraHere)
    const plainCam = bamtCam('fixture_cam', 'usb:BENCH-FIXTURE-CAMERA-0001')
    const row = bamtRow([plainCam], bamtPresence(bamtAnswer([], 1), []), 'fixture_cam')
    expect(row?.status).toBe(menu.cameraHere)
    const none = bamtRow([bamtCam('bare', null)], bamtPresence(null, []), 'bare')
    expect(none?.status).toBe(menu.cameraHere)
  })

  it('reads a boolean cameraHere as P5 did', () => {
    expect(bamtRow(views, true, 'serial_cam')).toMatchObject({ status: menu.cameraHere })
    expect(bamtRow(views, false, 'serial_cam')).toMatchObject({
      status: menu.noCameraHere,
      add: null
    })
    expect(bamtBuild({ views, cameraHere: true }).untied).toBeNull()
  })
})

describe('buildAddMenu: the cameras not tied to a part you can see', () => {
  const serial = bamtCam('serial_cam', 'uvc:SN-A')
  const ported = bamtCam('port_cam', 'uvc:port-3-2.1')
  const untied = (views: PartView[], presence: CameraPresence): string | null =>
    bamtBuild({ views, cameraHere: presence, viewsRead: true }).untied

  it('counts two unclaimed cameras', () => {
    expect(untied([serial], bamtPresence(bamtAnswer([[0]], 2), ['SN-A']))).toBe(
      menu.camerasUntied(2)
    )
  })

  it('leaves out a camera a moved port-bound part may be', () => {
    const presence = bamtPresence(bamtAnswer([], 2), ['SN-A', 'port-3-2.1'])
    expect(untied([serial, ported], presence)).toBe(menu.camerasUntied(1))
    const one = bamtPresence(bamtAnswer([], 1), ['port-3-2.1'])
    expect(untied([ported], one)).toBeNull()
  })

  it('is null when every camera is claimed, or the answer is not ok', () => {
    expect(untied([serial], bamtPresence(bamtAnswer([[0]], 0), ['SN-A']))).toBeNull()
    const refused: CamerasHereAnswer = { ok: false, reason: 'unreadable' }
    expect(untied([serial], bamtPresence(refused, ['SN-A']))).toBeNull()
    expect(untied([serial], bamtPresence(null, []))).toBeNull()
  })

  it('is null when more than 32 ok bindings were visible', () => {
    const views = Array.from({ length: 33 }, (_, i) => bamtCam(`cam_${i}`, `uvc:SN-${i}`))
    const asked = views.slice(0, 32).map((v) => v.device_keys[0].slice(4))
    expect(untied(views, bamtPresence(bamtAnswer([], 3), asked))).toBeNull()
    expect(untied(views.slice(0, 32), bamtPresence(bamtAnswer([], 3), asked))).toBe(
      menu.camerasUntied(3)
    )
  })

  it('is null when the part list may have been cut', () => {
    const views = Array.from({ length: CT_VIEWS_CAP }, (_, i) => bamtCam(`p_${i}`, null))
    expect(CT_VIEWS_CAP).toBe(256)
    expect(untied(views, bamtPresence(bamtAnswer([], 2), []))).toBeNull()
    expect(untied(views.slice(1), bamtPresence(bamtAnswer([], 2), []))).toBe(menu.camerasUntied(2))
  })
})
