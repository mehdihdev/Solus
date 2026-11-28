// SOLUSDEV-330 P8-15: the Digital twin window (live-bench.md §6 "Digital twin"): its frame, title
// and meta, the focus chips, the legend of the states present, the body lines, the footer, the F
// tags in the bench's tag scope, and a scene-model root drawn through the existing scene panel
// with `MappingReview`. The canvas is the viewer's (P8-14); here its renderer cannot draw.
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import {
  getEntityHardwareConfig,
  putEntityHardwareConfig,
  type EntityHardwareConfig
} from '../../../lib/api/hardware'
import { getSyncMarks, type SyncMarks, type SyncPolicy } from '../../graph/sync/syncApi'
import type { BenchPart, PartView } from '../benchScreen.types'
import { benchSampleRing } from '../data/benchSampleRing'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import { listSceneModels } from '../scene/sceneApi'
import type { SceneModel } from '../scene/types'
import type { Twin, TwinBinding, TwinBody } from './twin.types'
import { TWIN_COPY } from './twinCopy.constants'
import { TwinWindow, type TwinWindowProps } from './TwinWindow'

vi.mock('../scene/SceneViewer', () => ({ SceneViewer: () => <div>scene canvas</div> }))
vi.mock('../scene/sceneApi', () => ({ listSceneModels: vi.fn(), importSceneModel: vi.fn() }))
vi.mock('../scene/MappingReview', () => ({
  MappingReview: ({ model }: { model: SceneModel }) => (
    <p>
      mapping review of {model.name}: {model.bindings.map((b) => b.joint).join(', ')}
    </p>
  )
}))
vi.mock('../../../lib/api/resources', async (original) => ({
  ...(await original<typeof import('../../../lib/api/resources')>()),
  listEntities: vi.fn(async () => [])
}))
vi.mock('../../../lib/api/hardware', async (original) => ({
  ...(await original<typeof import('../../../lib/api/hardware')>()),
  getEntityHardwareConfig: vi.fn(),
  putEntityHardwareConfig: vi.fn()
}))
// The sync marks feed the `Source changed` badge (P8-34); each case says what is marked.
vi.mock('../../graph/sync/syncApi', () => ({ getSyncMarks: vi.fn() }))

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const [ARM, ROBOT, ARM_GROUP, BASE_GROUP, JOINT] = [1, 2, 3, 4, 5].map(uuid)
const [ELBOW, GRIPPER, BASE] = [11, 12, 13].map((n) => uuid(100 + n))
const ELBOW_PART = uuid(21)
const FINDING_ID = uuid(31)
const IDENTITY = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
const DAY_MS = 86_400_000

function body(id: string, name: string, extra: Partial<TwinBody> = {}): TwinBody {
  return {
    cadNodeId: id,
    name,
    rootId: ARM,
    groupId: ARM_GROUP,
    parentBody: null,
    jointId: null,
    matrix: IDENTITY,
    bboxMinM: [0, 0, 0],
    bboxMaxM: [0.1, 0.1, 0.1],
    mesh: null,
    reason: null,
    linkedPartId: null,
    ...extra
  }
}
const BINDING: TwinBinding = {
  partId: ELBOW_PART,
  cadNodeId: ELBOW,
  jointId: JOINT,
  channel: 'elbow.position',
  zero: 0,
  direction: 1,
  zeroState: 'not_confirmed',
  lower: null,
  upper: null,
  status: 'bound',
  reason: null
}
const TWIN: Twin = {
  roots: [{ id: ARM, name: 'Arm assembly', kind: 'cad', robotId: null, sceneModelId: null }],
  bodies: [
    body(BASE, 'base', { groupId: BASE_GROUP, reason: 'too_large' }),
    body(ELBOW, 'elbow', { parentBody: BASE, jointId: JOINT, linkedPartId: ELBOW_PART }),
    body(GRIPPER, 'gripper', { parentBody: ELBOW, reason: 'no_stored_geometry' })
  ],
  joints: [
    {
      id: JOINT,
      kind: 'revolute',
      parentBody: BASE,
      childBody: ELBOW,
      axis: [0, 0, 1],
      originM: [0, 0, 0.1],
      fromMateOrder: true
    }
  ],
  groups: [
    { id: ARM_GROUP, name: 'Arm' },
    { id: BASE_GROUP, name: 'Base' }
  ],
  bindings: [BINDING],
  links: [],
  syncedAt: new Date(Date.now() - 3 * DAY_MS - 60_000).toISOString(),
  cut: 0,
  pinned: false
}

const ELBOW_VIEW = {
  entity_id: ELBOW_PART,
  name: 'elbow',
  device_keys: ['usb/elbow'],
  channels: [
    {
      name: 'elbow.position',
      unit: 'deg',
      display: 'angle',
      range: null,
      role: null,
      declared: true,
      live: true
    }
  ]
} as unknown as PartView
const PARTS: BenchPart[] = [
  { partId: ELBOW_PART, itemId: ARM, addedAt: 1, kind: 'actuator', view: ELBOW_VIEW }
]
const FINDING = { id: FINDING_ID, subjects: [ELBOW_PART], robot_id: null }
/** The marks read: one unit of the given policy, holding these entities. */
const marksOf = (ids: string[], policy: SyncPolicy = 'tell_me'): SyncMarks => ({
  units: [
    { source_id: uuid(41), unit_key: 'doc1', at: '2026-11-20T10:00:00Z', via: 'webhook', policy }
  ],
  entity_ids: ids,
  more: false
})
const cannotDraw = (): never => {
  throw new Error('No GPU')
}

/** The window, once the viewer has said it cannot draw (a microtask after its mount). */
async function windowOf(extra: Partial<TwinWindowProps> = {}): Promise<HTMLElement> {
  render(
    <TwinWindow
      projectId="p1"
      twin={TWIN}
      meshes={new Map()}
      parts={PARTS}
      findings={[]}
      span={3}
      makeRenderer={cannotDraw}
      {...extra}
    />
  )
  await act(async () => undefined)
  return screen.getByRole('region', {
    name: TWIN_COPY.title(extra.twin?.roots.map((r) => r.name) ?? ['Arm assembly'])
  })
}

beforeEach(() => {
  localStorage.clear()
  benchSampleRing.reset()
  const points = [{ timestamp: new Date().toISOString(), value: 30 }]
  const device = {
    device_id: 'usb/elbow',
    resolved_entity_id: ELBOW_PART,
    signals: [{ signal: 'elbow.position', points, unit: 'deg' }]
  }
  benchSampleRing.ingest('scope', [device], Date.now())
  act(() => {
    useBenchFindingFocusStore.getState().resetScope()
    useBenchFindingFocusStore.getState().setFindings([{ id: FINDING_ID, at: 1 }])
  })
  vi.mocked(listSceneModels).mockResolvedValue([])
  vi.mocked(getSyncMarks).mockClear().mockResolvedValue(marksOf([]))
})

describe('TwinWindow: frame, title, meta and footer', () => {
  it('titles the window with its roots and says when the workspace synced', async () => {
    const frame = await windowOf()
    expect(frame).toHaveAttribute('data-kind', 'twin')
    expect(frame).toHaveAttribute('data-span', '3')
    expect(within(frame).getByText('Digital twin · Arm assembly')).toBeInTheDocument()
    expect(within(frame).getByText('workspace · synced 3 days ago')).toBeInTheDocument()
    expect(within(frame).getByText(TWIN_COPY.footer)).toBeInTheDocument()
  })

  it('reads `workspace` with no sync time, and takes the footer it is given', async () => {
    const frame = await windowOf({
      twin: { ...TWIN, syncedAt: null },
      footer: TWIN_COPY.footerReplay
    })
    expect(within(frame).getByText(TWIN_COPY.metaUnknown)).toBeInTheDocument()
    expect(within(frame).getByText(TWIN_COPY.footerReplay)).toBeInTheDocument()
    expect(within(frame).queryByText(TWIN_COPY.footer)).toBeNull()
  })

  it('says when the viewer cannot draw on this computer', async () => {
    const frame = await windowOf()
    expect(await within(frame).findByText(TWIN_COPY.unavailable)).toBeInTheDocument()
  })

  it('draws a name as text', async () => {
    const name = '<img src=x onerror=alert(1)>'
    const roots = [{ ...TWIN.roots[0], name }]
    const frame = await windowOf({ twin: { ...TWIN, roots } })
    expect(within(frame).getByText(`Digital twin · ${name}`)).toBeInTheDocument()
    expect(frame.querySelector('img')).toBeNull()
  })
})

describe('TwinWindow: focus chips', () => {
  it('draws the root and each group with two groups, and presses the one chosen', async () => {
    const frame = await windowOf()
    const chips = within(frame).getAllByRole('button', { pressed: false })
    expect(chips.map((chip) => chip.textContent)).toEqual(['Arm', 'Base'])
    expect(within(frame).getByRole('button', { name: 'Arm assembly', pressed: true }))
    fireEvent.click(within(frame).getByRole('button', { name: 'Arm' }))
    expect(within(frame).getByRole('button', { name: 'Arm', pressed: true })).toBeInTheDocument()
  })

  it('names a robot root `Whole robot`', async () => {
    const roots = [{ ...TWIN.roots[0], kind: 'auto' as const, robotId: ROBOT }]
    await windowOf({ twin: { ...TWIN, roots } })
    expect(screen.getByRole('button', { name: TWIN_COPY.wholeRobot })).toBeInTheDocument()
  })

  it('draws no chip with one group', async () => {
    const frame = await windowOf({ twin: { ...TWIN, groups: [TWIN.groups[0]] } })
    expect(within(frame).queryByRole('button', { name: 'Arm' })).toBeNull()
  })
})

describe('TwinWindow: states, legend and lines', () => {
  it('lists only the states present in the legend', async () => {
    const frame = await windowOf()
    const legend = frame.querySelector('.bench-twin__legend') as HTMLElement
    const keys = [...legend.querySelectorAll('li')].map((li) => li.getAttribute('data-state'))
    expect(keys).toEqual(['live', 'design'])
    expect(within(legend).getByText(TWIN_COPY.legend.live)).toBeInTheDocument()
    expect(within(legend).queryByText(TWIN_COPY.legend.finding)).toBeNull()
    expect(within(legend).queryByText(TWIN_COPY.legend.expected)).toBeNull()
  })

  it('says a body is design only, with its outline box reason', async () => {
    const frame = await windowOf()
    const reason = TWIN_COPY.reason.no_stored_geometry
    expect(within(frame).getByText(`gripper: design only · ${reason}`)).toBeInTheDocument()
    expect(
      within(frame).getByText(`base: design only · ${TWIN_COPY.reason.too_large}`)
    ).toBeInTheDocument()
  })

  it('says a live body’s last data and its binding words', async () => {
    const frame = await windowOf()
    const line = within(frame).getByText(/^elbow: last data \d+ s ago/)
    expect(line).toHaveTextContent(TWIN_COPY.binding.fromMateOrder)
    expect(line).toHaveTextContent(TWIN_COPY.binding.zeroNotConfirmed)
    expect(line).toHaveTextContent(TWIN_COPY.binding.noLimits)
  })

  it('measures a body’s age on the `now` it is given, else on the window’s own clock', async () => {
    const replay = await windowOf({ now: Date.now() + 20 * 60_000 })
    expect(within(replay).getByText(/^elbow: last data 20 min ago/)).toBeInTheDocument()
    expect(within(replay).getByText('workspace · synced 3 days ago')).toBeInTheDocument()
    cleanup()
    const live = await windowOf()
    expect(within(live).getByText(/^elbow: last data \d+ s ago/)).toBeInTheDocument()
  })

  it('says why a body binds nothing, a broken link and a busy queue', async () => {
    const bindings = [{ ...BINDING, status: 'not_moved' as const, reason: 'two_joints' as const }]
    const links = [
      { state: 'broken' as const, cadNodeId: uuid(9), name: 'wrist', reason: null, brokenAt: null }
    ]
    const frame = await windowOf({ twin: { ...TWIN, bindings, links }, teamBusy: true })
    expect(within(frame).getByText(/two joints move this body/)).toBeInTheDocument()
    expect(within(frame).getByText(TWIN_COPY.linkBroken('wrist'))).toBeInTheDocument()
    expect(within(frame).getByText(TWIN_COPY.teamBusy)).toBeInTheDocument()
  })
})

describe('TwinWindow: finding tags', () => {
  it('marks the body, tags it in the bench’s scope, and a click jumps', async () => {
    const onJump = vi.fn()
    const frame = await windowOf({ findings: [FINDING], onJump })
    expect(frame).toHaveClass('bench-window--finding')
    const header = frame.querySelector('.bench-window__header') as HTMLElement
    fireEvent.click(within(header).getByRole('button', { name: 'Finding F1' }))
    expect(onJump).toHaveBeenCalledWith(FINDING_ID)
    const keys = [...frame.querySelectorAll('.bench-twin__legend li')].map((li) =>
      li.getAttribute('data-state')
    )
    expect(keys).toContain('finding')
  })

  it('lights every tag of the finding while one is hovered', async () => {
    const frame = await windowOf({ findings: [FINDING] })
    const tags = within(frame).getAllByRole('button', { name: 'Finding F1', hidden: true })
    expect(tags).toHaveLength(2)
    fireEvent.mouseEnter(tags[0])
    for (const tag of tags) expect(tag).toHaveAttribute('data-hot')
    fireEvent.mouseLeave(tags[0])
    for (const tag of tags) expect(tag).not.toHaveAttribute('data-hot')
  })
})

describe('TwinWindow: a scene-model root', () => {
  const model = {
    id: uuid(41),
    robot_id: ROBOT,
    name: 'Rover model',
    version: 1,
    artifact_id: uuid(42),
    source_entity_id: null,
    source_revision: null,
    source_current: true,
    model: { links: [], joints: [{ name: 'shoulder', type: 'revolute' }], warnings: [] },
    bindings: [{ joint: 'shoulder', device_id: 'usb/shoulder', signal: 'shoulder.position' }]
  } as unknown as SceneModel
  const roots = [
    {
      id: ROBOT,
      name: 'Rover',
      kind: 'scene_model' as const,
      robotId: ROBOT,
      sceneModelId: model.id
    }
  ]
  const twin = { ...TWIN, roots, bodies: [], joints: [], groups: [], bindings: [] }
  const REVIEW = 'mapping review of Rover model: shoulder'

  it('draws the scene panel with MappingReview and its stored bindings', async () => {
    vi.mocked(listSceneModels).mockResolvedValue([model])
    await windowOf({ twin })
    expect(await screen.findByText(REVIEW)).toBeInTheDocument()
    expect(screen.queryByText(TWIN_COPY.legend.design)).toBeNull()
  })

  it('mounts no live scene panel in a window given `now` (a replay’s)', async () => {
    vi.mocked(listSceneModels).mockClear().mockResolvedValue([model])
    await windowOf({ twin, now: Date.now() })
    await act(async () => undefined)
    expect(screen.queryByText(REVIEW)).toBeNull()
    expect(listSceneModels).not.toHaveBeenCalled()
  })
})

describe('TwinWindow: the joint zero (P8-21)', () => {
  const config = {
    schema_version: 2,
    entity_id: ELBOW_PART,
    component: { lifecycle: 'planned', telemetry: [], calibration: null },
    provenance: {}
  } as EntityHardwareConfig
  const read = { entry_id: 'e1', entity_id: ELBOW_PART, version: 3, config }

  it('mounts the form on a bound body; after a write the twin reads again and the label goes', async () => {
    vi.mocked(getEntityHardwareConfig).mockResolvedValue(read)
    vi.mocked(putEntityHardwareConfig).mockResolvedValue(read)
    const set: Twin = { ...TWIN, bindings: [{ ...BINDING, zero: 5, zeroState: 'set' }] }
    const props = {
      projectId: 'p1',
      meshes: new Map(),
      parts: PARTS,
      findings: [],
      span: 3 as const
    }
    const onZeroChanged = vi.fn(() =>
      view.rerender(<TwinWindow {...props} twin={set} makeRenderer={cannotDraw} />)
    )
    const view = render(
      <TwinWindow {...props} twin={TWIN} onZeroChanged={onZeroChanged} makeRenderer={cannotDraw} />
    )
    expect(screen.getByText(/^elbow: last data/)).toHaveTextContent(
      TWIN_COPY.binding.zeroNotConfirmed
    )
    fireEvent.click(screen.getByRole('button', { name: TWIN_COPY.zero.title }))
    await act(async () => undefined)
    fireEvent.change(screen.getByLabelText(TWIN_COPY.zero.title), { target: { value: '5' } })
    fireEvent.click(screen.getByRole('button', { name: TWIN_COPY.zero.save }))
    await act(async () => undefined)
    expect(putEntityHardwareConfig).toHaveBeenCalledWith('p1', ELBOW_PART, expect.anything(), 3)
    expect(onZeroChanged).toHaveBeenCalledTimes(1)
    expect(screen.getByText(/^elbow: last data/)).not.toHaveTextContent(
      TWIN_COPY.binding.zeroNotConfirmed
    )
  })

  it('mounts no form on a body that binds nothing', async () => {
    const bindings = [{ ...BINDING, status: 'not_moved' as const, reason: 'two_joints' as const }]
    await windowOf({ twin: { ...TWIN, bindings } })
    expect(screen.queryByRole('button', { name: TWIN_COPY.zero.title })).toBeNull()
  })

  it('mounts no form in a window given `now`: a recorded session is read-only', async () => {
    await windowOf({ now: Date.now() })
    expect(screen.queryByRole('button', { name: TWIN_COPY.zero.title })).toBeNull()
    expect(screen.queryByText(TWIN_COPY.zero.line)).toBeNull()
  })
})

describe('TwinWindow: the source-changed badge (P8-34)', () => {
  it('shows `Source changed · sync in Workspace` with a --warn outline for a marked body', async () => {
    vi.mocked(getSyncMarks).mockResolvedValue(marksOf([GRIPPER]))
    const frame = await windowOf()

    const badge = await within(frame).findByText(TWIN_COPY.sourceChanged)
    expect(badge.closest('header')).not.toBeNull()
    expect(badge.classList.contains('bench-twin__changed')).toBe(true)
    expect(badge.getAttribute('style')).toBeNull()
    expect(getSyncMarks).toHaveBeenCalledWith('p1')
  })

  it('shows no badge when no body is marked', async () => {
    vi.mocked(getSyncMarks).mockResolvedValue(marksOf([uuid(999)]))
    await windowOf()

    await act(async () => undefined)
    expect(screen.queryByText(TWIN_COPY.sourceChanged)).toBeNull()
  })

  it('shows no badge for a `nothing` unit', async () => {
    vi.mocked(getSyncMarks).mockResolvedValue(marksOf([GRIPPER], 'nothing'))
    await windowOf()

    await act(async () => undefined)
    expect(screen.queryByText(TWIN_COPY.sourceChanged)).toBeNull()
  })

  it('reads no marks and shows no badge in a window given `now` (a recording is about the past)', async () => {
    vi.mocked(getSyncMarks).mockResolvedValue(marksOf([GRIPPER]))
    await windowOf({ now: Date.now() })

    await act(async () => undefined)
    expect(screen.queryByText(TWIN_COPY.sourceChanged)).toBeNull()
    expect(getSyncMarks).not.toHaveBeenCalled()
  })
})
