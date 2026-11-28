// SOLUSDEV-330 P8-14: the twin's canvas (live-bench.md §6 "Digital twin"). three.js is mocked as in
// SceneViewer's tests (no GPU here; the renderer is injected for the drawing cases): it mounts,
// draws one object per body, releases every geometry on unmount, paints the states from CSS
// variables, shows the ghost only for a commanded joint, and under reduced motion a focus change
// jumps the camera instead of moving it.
import type { ReactElement } from 'react'
import { act, render, screen, type RenderResult } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  Color,
  type BufferGeometry,
  type Material,
  type Mesh,
  type Object3D,
  type PerspectiveCamera,
  type Scene,
  type Vector3
} from 'three'
import type { Twin, TwinBinding, TwinBody, TwinJoint } from './twin.types'
import { TwinViewer, type TwinRenderer } from './TwinViewer'
import { twinBodyStates, type TwinPartData, type TwinStates } from './twinStates'

vi.mock('three', async (original) => {
  const actual = await original<typeof import('three')>()
  return {
    ...actual,
    WebGLRenderer: vi.fn(() => {
      throw new Error('No GPU')
    })
  }
})

interface FakeRenderer extends TwinRenderer {
  render: ReturnType<typeof vi.fn>
  dispose: ReturnType<typeof vi.fn>
}

function fakeRenderer(): FakeRenderer {
  return {
    domElement: document.createElement('canvas'),
    setPixelRatio: vi.fn(),
    setSize: vi.fn(),
    render: vi.fn(),
    dispose: vi.fn(),
    forceContextLoss: vi.fn()
  }
}

/** One maker per renderer, as a window passes one stable maker: a new one would rebuild the view. */
const makers = new WeakMap<FakeRenderer, () => TwinRenderer>()
function makerOf(renderer: FakeRenderer): () => TwinRenderer {
  const known = makers.get(renderer)
  if (known) return known
  const make = (): TwinRenderer => renderer
  makers.set(renderer, make)
  return make
}

let frames: FrameRequestCallback[] = []
let reduced = false

function nextFrame(): void {
  const due = frames
  frames = []
  act(() => due.forEach((callback) => callback(0)))
}

beforeEach(() => {
  frames = []
  reduced = false
  vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => frames.push(callback))
  vi.stubGlobal('cancelAnimationFrame', () => {
    frames = []
  })
  vi.stubGlobal(
    'ResizeObserver',
    class {
      readonly observe = (): void => undefined
      readonly disconnect = (): void => undefined
    }
  )
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: reduced && query.includes('reduce'),
    addEventListener: () => {},
    removeEventListener: () => {}
  }))
})

afterEach(() => {
  vi.unstubAllGlobals()
  document.documentElement.style.removeProperty('--sw')
})

const at = (x: number): number[] => [1, 0, 0, x, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]

const body = (id: string, patch: Partial<TwinBody> = {}): TwinBody => ({
  cadNodeId: id,
  name: id,
  rootId: 'root',
  groupId: 'g1',
  parentBody: null,
  jointId: null,
  matrix: at(0),
  bboxMinM: [-0.05, -0.05, -0.05],
  bboxMaxM: [0.05, 0.05, 0.05],
  mesh: null,
  reason: 'preparing',
  linkedPartId: null,
  ...patch
})

const JOINT: TwinJoint = {
  id: 'j1',
  kind: 'revolute',
  parentBody: 'base',
  childBody: 'arm',
  axis: [0, 0, 1],
  originM: [0.1, 0, 0],
  fromMateOrder: true
}

const BINDING: TwinBinding = {
  partId: 'p1',
  cadNodeId: 'arm',
  jointId: 'j1',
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
  roots: [{ id: 'root', name: 'Arm assembly', kind: 'cad', robotId: null, sceneModelId: null }],
  bodies: [
    body('base'),
    body('arm', { parentBody: 'base', jointId: 'j1', matrix: at(0.2), linkedPartId: 'p1' }),
    body('far', { groupId: 'g2', matrix: at(5) })
  ],
  joints: [JOINT],
  groups: [
    { id: 'g1', name: 'Arm' },
    { id: 'g2', name: 'Base' }
  ],
  bindings: [BINDING],
  links: [],
  syncedAt: null,
  cut: 0,
  pinned: false
}

const PARTS = new Map<string, TwinPartData>([
  [
    'p1',
    {
      points: new Map([
        ['elbow.position', { t: 1000, v: 0, unit: 'deg' }],
        ['elbow.commanded_position', { t: 1000, v: 90, unit: 'deg' }]
      ])
    }
  ]
])

const statesOf = (parts: ReadonlyMap<string, TwinPartData>): TwinStates =>
  twinBodyStates({ twin: TWIN, parts, findings: [], now: 2000 })

const NO_MESHES = new Map()

const ANCHORS = [{ cadNodeId: 'arm', node: <button type="button">F1</button> }]

const viewerOf = (renderer: FakeRenderer, focus: string | null, parts = PARTS): ReactElement => (
  <TwinViewer
    twin={TWIN}
    meshes={NO_MESHES}
    states={statesOf(parts)}
    parts={parts}
    focus={focus}
    anchors={ANCHORS}
    makeRenderer={makerOf(renderer)}
  />
)

const mount = (renderer: FakeRenderer, focus: string | null = null, parts = PARTS): RenderResult =>
  render(viewerOf(renderer, focus, parts))

/** Mounts with no focus, draws a frame, then focuses `g2` and answers the camera after 1 and 2 frames. */
function refocused(renderer: FakeRenderer): { before: Vector3; first: Vector3; second: Vector3 } {
  const view = mount(renderer)
  nextFrame()
  const before = lastCall(renderer)[1].position.clone()
  view.rerender(viewerOf(renderer, 'g2'))
  nextFrame()
  const first = lastCall(renderer)[1].position.clone()
  nextFrame()
  return { before, first, second: lastCall(renderer)[1].position.clone() }
}

const lastCall = (renderer: FakeRenderer): [Scene, PerspectiveCamera] =>
  renderer.render.mock.calls[renderer.render.mock.calls.length - 1] as [Scene, PerspectiveCamera]

const named = (scene: Scene, prefix: string): Object3D[] => {
  const found: Object3D[] = []
  scene.traverse((object) => {
    if (object.name.startsWith(prefix)) found.push(object)
  })
  return found
}

describe('TwinViewer', () => {
  it('reports a computer that cannot draw', async () => {
    const onUnavailable = vi.fn()
    render(
      <TwinViewer
        twin={TWIN}
        meshes={NO_MESHES}
        states={statesOf(PARTS)}
        parts={PARTS}
        focus={null}
        onUnavailable={onUnavailable}
      />
    )
    await act(async () => {})
    expect(onUnavailable).toHaveBeenCalledTimes(1)
  })

  it('mounts its canvas and draws one object per body, and its anchors as text', () => {
    const renderer = fakeRenderer()
    const { container } = mount(renderer)
    expect(container.contains(renderer.domElement)).toBe(true)
    nextFrame()
    const [scene] = lastCall(renderer)
    expect(
      named(scene, 'twin-body:')
        .map((o) => o.name)
        .sort()
    ).toEqual(['twin-body:arm', 'twin-body:base', 'twin-body:far'])
    expect(screen.getByRole('button', { name: 'F1' })).toBeInTheDocument()
  })

  it('paints a live body in the --sw colour, read from the page', () => {
    document.documentElement.style.setProperty('--sw', '#123456')
    const renderer = fakeRenderer()
    mount(renderer)
    nextFrame()
    const [scene] = lastCall(renderer)
    const [arm] = named(scene, 'twin-body:arm')
    const outline = arm.children.find((child) => 'material' in child) as Mesh | undefined
    const material = outline?.material as (Material & { color: Color }) | undefined
    expect(material?.color.getHexString()).toBe(new Color('#123456').getHexString())
  })
})

describe('TwinViewer ghost and disposal', () => {
  it('shows the ghost only for the commanded joint subtree', () => {
    const renderer = fakeRenderer()
    mount(renderer)
    nextFrame()
    const [scene] = lastCall(renderer)
    const shown = named(scene, 'twin-ghost:')
      .filter((o) => o.visible)
      .map((o) => o.name)
    expect(shown).toEqual(['twin-ghost:arm'])
  })

  it('shows no ghost without a commanded point', () => {
    const renderer = fakeRenderer()
    const parts = new Map<string, TwinPartData>([
      ['p1', { points: new Map([['elbow.position', { t: 1000, v: 0, unit: 'deg' }]]) }]
    ])
    mount(renderer, null, parts)
    nextFrame()
    const [scene] = lastCall(renderer)
    expect(named(scene, 'twin-ghost:').filter((o) => o.visible)).toHaveLength(0)
  })

  it('releases every geometry and the renderer on unmount', () => {
    const renderer = fakeRenderer()
    const { unmount } = mount(renderer)
    nextFrame()
    const [scene] = lastCall(renderer)
    const geometries: BufferGeometry[] = []
    scene.traverse((object) => {
      const geometry = (object as { geometry?: BufferGeometry }).geometry
      if (geometry) geometries.push(geometry)
    })
    expect(geometries.length).toBeGreaterThanOrEqual(TWIN.bodies.length)
    const spies = geometries.map((geometry) => vi.spyOn(geometry, 'dispose'))
    unmount()
    spies.forEach((spy) => expect(spy).toHaveBeenCalled())
    expect(renderer.dispose).toHaveBeenCalledTimes(1)
    expect(renderer.domElement.isConnected).toBe(false)
  })
})

describe('TwinViewer focus', () => {
  it('jumps the camera on a focus change under reduced motion, and then moves nothing', () => {
    reduced = true
    const renderer = fakeRenderer()
    const { before, first, second } = refocused(renderer)
    expect(first.distanceTo(before)).toBeGreaterThan(1)
    expect(second.distanceTo(first)).toBeLessThan(1e-9)
    expect(renderer.dispose).not.toHaveBeenCalled()
  })

  it('moves the camera over several frames on a focus change without reduced motion', () => {
    const renderer = fakeRenderer()
    const { before, first, second } = refocused(renderer)
    expect(first.distanceTo(before)).toBeGreaterThan(1e-6)
    expect(second.distanceTo(first)).toBeGreaterThan(1e-6)
    expect(renderer.dispose).not.toHaveBeenCalled()
  })
})
