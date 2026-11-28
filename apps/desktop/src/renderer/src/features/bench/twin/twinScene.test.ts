// SOLUSDEV-330 P8-14: the twin as a three.js group (live-bench.md §6 "Digital twin"): outline boxes
// for bodies with no ready mesh, nothing for a body with no size, pivots at each joint's origin
// with the child subtree re-based, the unit table, the zero and the direction (amendment A2).
import { Box3, Color, LineSegments, Mesh, Vector3 } from 'three'
import { describe, expect, it } from 'vitest'
import { TWIN_COPY } from './twinCopy.constants'
import type { Twin, TwinBinding, TwinBody, TwinJoint, TwinMeshJson } from './twin.types'
import {
  applyTwinJoints,
  buildTwinScene,
  disposeTwinScene,
  inTwinFocus,
  paintTwinMaterial,
  twinFraming,
  twinJointValue,
  twinJointValues
} from './twinScene'
import { movingBodies, type TwinPartData, type TwinPoint } from './twinStates'

const ROOT = 'root-1'
const MESH = 'mesh-1'
/** Row-major, translation in metres. */
const at = (x: number, y = 0, z = 0): number[] => [1, 0, 0, x, 0, 1, 0, y, 0, 0, 1, z, 0, 0, 0, 1]

const body = (id: string, patch: Partial<TwinBody> = {}): TwinBody => ({
  cadNodeId: id,
  name: id,
  rootId: ROOT,
  groupId: null,
  parentBody: null,
  jointId: null,
  matrix: at(0),
  bboxMinM: [-0.01, -0.02, -0.03],
  bboxMaxM: [0.01, 0.02, 0.03],
  mesh: null,
  reason: 'preparing',
  linkedPartId: null,
  ...patch
})

const joint = (patch: Partial<TwinJoint> = {}): TwinJoint => ({
  id: 'j1',
  kind: 'revolute',
  parentBody: 'base',
  childBody: 'arm',
  axis: [0, 0, 1],
  originM: [0.1, 0, 0],
  fromMateOrder: true,
  ...patch
})

const binding = (patch: Partial<TwinBinding> = {}): TwinBinding => ({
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
  reason: null,
  ...patch
})

const twinOf = (
  bodies: TwinBody[],
  joints: TwinJoint[] = [],
  bindings: TwinBinding[] = []
): Twin => ({
  roots: [{ id: ROOT, name: 'Arm assembly', kind: 'cad', robotId: null, sceneModelId: null }],
  bodies,
  joints,
  groups: [],
  bindings,
  links: [],
  syncedAt: null,
  cut: 0,
  pinned: false
})

/** base at the origin; arm at x = 0.2 on a revolute joint about z at x = 0.1; tip fixed to arm. */
const arm = (): Twin =>
  twinOf(
    [
      body('base'),
      body('arm', { parentBody: 'base', jointId: 'j1', matrix: at(0.2) }),
      body('tip', { parentBody: 'arm', matrix: at(0.3) })
    ],
    [joint()]
  )

const point = (v: number, unit: string | null): TwinPoint => ({ t: 0, v, unit })

const worldOf = (built: ReturnType<typeof buildTwinScene>, id: string): Vector3 => {
  built.root.updateMatrixWorld(true)
  const object = built.bodies.get(id)?.object
  if (!object) throw new Error(`no body ${id}`)
  return object.getWorldPosition(new Vector3())
}

const close = (actual: Vector3, expected: [number, number, number]): void => {
  expect(actual.x).toBeCloseTo(expected[0], 6)
  expect(actual.y).toBeCloseTo(expected[1], 6)
  expect(actual.z).toBeCloseTo(expected[2], 6)
}

describe('buildTwinScene', () => {
  it('draws a body with no ready mesh as an outline box of its bbox, with its reason', () => {
    const built = buildTwinScene(twinOf([body('base', { matrix: at(1, 2, 3) })]), new Map())
    const drawn = built.bodies.get('base')
    expect(drawn).toMatchObject({ drawn: 'box', reason: 'preparing' })
    const outline = drawn?.object.children.find((child) => child instanceof LineSegments)
    expect(outline).toBeInstanceOf(LineSegments)
    built.root.updateMatrixWorld(true)
    const box = new Box3().setFromObject(drawn!.object)
    expect(box.min.toArray().map((n) => Number(n.toFixed(6)))).toEqual([0.99, 1.98, 2.97])
    expect(box.max.toArray().map((n) => Number(n.toFixed(6)))).toEqual([1.01, 2.02, 3.03])
  })

  it('draws a ready mesh from its piece, and a box while the piece is not yet fetched', () => {
    const ready = body('base', {
      reason: null,
      mesh: { meshId: MESH, key: 'k/base', status: 'ready', triangles: 1 }
    })
    const meshes = new Map<string, TwinMeshJson>([
      [MESH, { 'k/base': { vertices: [0, 0, 0, 1, 0, 0, 0, 1, 0] } }]
    ])
    const built = buildTwinScene(twinOf([ready]), meshes)
    expect(built.bodies.get('base')?.drawn).toBe('mesh')
    expect(built.bodies.get('base')?.object.children.some((c) => c instanceof Mesh)).toBe(true)
    expect(buildTwinScene(twinOf([ready]), new Map()).bodies.get('base')?.drawn).toBe('box')
  })

  it('draws nothing for a no_size body, and keeps its place in the tree', () => {
    const built = buildTwinScene(
      twinOf([
        body('base', { reason: 'no_size', bboxMinM: null, bboxMaxM: null }),
        body('arm', { parentBody: 'base', matrix: at(0.2) })
      ]),
      new Map()
    )
    expect(built.bodies.get('base')).toMatchObject({ drawn: 'none', reason: 'no_size' })
    const children = built.bodies.get('base')?.object.children ?? []
    expect(children.some((c) => c instanceof Mesh || c instanceof LineSegments)).toBe(false)
    expect(built.bodies.get('base')?.materials).toHaveLength(0)
    close(worldOf(built, 'arm'), [0.2, 0, 0])
  })

  it('rotates the child subtree about the pivot: the child moves, the parent does not', () => {
    const built = buildTwinScene(arm(), new Map())
    close(worldOf(built, 'arm'), [0.2, 0, 0])
    applyTwinJoints(built, new Map([['j1', Math.PI / 2]]))
    close(worldOf(built, 'base'), [0, 0, 0])
    close(worldOf(built, 'arm'), [0.1, 0.1, 0])
    close(worldOf(built, 'tip'), [0.1, 0.2, 0])
    applyTwinJoints(built, new Map())
    close(worldOf(built, 'arm'), [0.2, 0, 0])
  })

  it('slides the child subtree along a prismatic axis', () => {
    const twin = twinOf(
      [body('base'), body('arm', { parentBody: 'base', jointId: 'j1', matrix: at(0.2) })],
      [joint({ kind: 'prismatic', axis: [0, 1, 0] })]
    )
    const built = buildTwinScene(twin, new Map())
    applyTwinJoints(built, new Map([['j1', 0.05]]))
    close(worldOf(built, 'arm'), [0.2, 0.05, 0])
  })
})

describe('buildTwinScene anchors, ghosts and disposal', () => {
  it('anchors a jointed body at its joint origin', () => {
    const built = buildTwinScene(arm(), new Map())
    built.root.updateMatrixWorld(true)
    close(built.bodies.get('arm')!.anchor.getWorldPosition(new Vector3()), [0.1, 0, 0])
  })

  it('makes ghost materials translucent', () => {
    const built = buildTwinScene(arm(), new Map(), { ghost: true })
    const materials = built.bodies.get('arm')?.materials ?? []
    expect(materials.length).toBeGreaterThan(0)
    expect(materials.every((m) => m.transparent && m.opacity < 1)).toBe(true)
  })

  it('releases every geometry and material on dispose', () => {
    const built = buildTwinScene(arm(), new Map())
    disposeTwinScene(built)
    expect(built.root.children).toHaveLength(0)
  })
})

describe('movingBodies', () => {
  it('names the joint child and everything under it', () => {
    expect([...movingBodies(arm(), 'j1')].sort()).toEqual(['arm', 'tip'])
    expect(movingBodies(arm(), 'nothing').size).toBe(0)
  })

  it('stops a chain at a cycle', () => {
    const looped = twinOf(
      [body('a', { parentBody: 'b' }), body('b', { parentBody: 'a', jointId: 'j1' })],
      [joint({ parentBody: 'a', childBody: 'b' })]
    )
    expect([...movingBodies(looped, 'j1')].sort()).toEqual(['a', 'b'])
  })
})

describe('focus and paint', () => {
  const grouped = (): Twin =>
    twinOf([body('base', { groupId: 'g1' }), body('far', { groupId: 'g2', matrix: at(5) })])

  it('keeps a body in focus by its group or its root, and every body with no focus', () => {
    const [base] = grouped().bodies
    expect([null, 'g1', ROOT].map((f) => inTwinFocus(base, f))).toEqual([true, true, true])
    expect(inTwinFocus(base, 'g2')).toBe(false)
  })

  it('frames the focus group, and the whole twin for a focus with no body', () => {
    const twin = grouped()
    const built = buildTwinScene(twin, new Map())
    expect(twinFraming(built, twin, 'g2')?.target.x).toBeCloseTo(5, 6)
    expect(twinFraming(built, twin, 'none')?.target.x).toBeCloseTo(2.5, 6)
    expect(twinFraming(buildTwinScene(twinOf([]), new Map()), twinOf([]), null)).toBeNull()
  })

  it('paints a colour and an opacity, and marks a change of transparency', () => {
    const built = buildTwinScene(grouped(), new Map())
    const [material] = built.bodies.get('base')!.materials
    const version = material.version
    paintTwinMaterial(material, new Color('#00ff00'), 0.5)
    expect(material.color.getHexString()).toBe('00ff00')
    expect(material).toMatchObject({ transparent: true, opacity: 0.5 })
    expect(material.version).toBeGreaterThan(version)
    paintTwinMaterial(material, null, 1)
    expect(material).toMatchObject({ transparent: false, opacity: 1 })
    expect(material.color.getHexString()).toBe('00ff00')
  })
})

describe('twinJointValue', () => {
  it('places deg and rad on a revolute joint', () => {
    expect(twinJointValue('revolute', binding(), point(90, 'deg'))).toEqual({
      value: expect.closeTo(Math.PI / 2, 9) as number
    })
    expect(twinJointValue('revolute', binding(), point(1, 'rad'))).toEqual({ value: 1 })
  })

  it('places nothing for % and tick, and says notAPosition', () => {
    expect(twinJointValue('revolute', binding(), point(50, '%'))).toEqual({
      value: null,
      label: TWIN_COPY.binding.notAPosition('%')
    })
    expect(twinJointValue('prismatic', binding(), point(3, 'tick'))).toEqual({
      value: null,
      label: TWIN_COPY.binding.notAPosition('tick')
    })
  })

  it('adds the zero in the twin unit, after the direction', () => {
    const zeroed = binding({ zero: 10, zeroState: 'set' })
    const value = twinJointValue('revolute', zeroed, point(20, 'deg')).value ?? NaN
    expect(value).toBeCloseTo((30 * Math.PI) / 180, 9)
    const reversed = binding({ zero: 10, direction: -1 })
    const back = twinJointValue('revolute', reversed, point(20, 'deg')).value ?? NaN
    expect(back).toBeCloseTo((-10 * Math.PI) / 180, 9)
    const slid = twinJointValue('prismatic', binding({ zero: 5 }), point(20, 'mm')).value ?? NaN
    expect(slid).toBeCloseTo(0.025, 9)
  })

  it('clamps to the limits, in the point unit', () => {
    const limited = binding({ lower: -45, upper: 45 })
    const high = twinJointValue('revolute', limited, point(90, 'deg')).value ?? NaN
    expect(high).toBeCloseTo(Math.PI / 4, 9)
    const low = twinJointValue('revolute', limited, point(-90, 'deg')).value ?? NaN
    expect(low).toBeCloseTo(-Math.PI / 4, 9)
  })

  it('places a prismatic joint in mm', () => {
    const value = twinJointValue('prismatic', binding(), point(12, 'mm')).value ?? NaN
    expect(value).toBeCloseTo(0.012, 9)
    expect(twinJointValue('prismatic', binding(), point(0.5, 'm'))).toEqual({ value: 0.5 })
  })

  it('names a point with no unit as raw', () => {
    expect(twinJointValue('revolute', binding(), point(1, null))).toEqual({
      value: null,
      label: TWIN_COPY.binding.notAPosition('raw')
    })
  })

  it('places nothing with no point, a non-finite value, or a binding not moved', () => {
    expect(twinJointValue('revolute', binding(), undefined)).toEqual({ value: null, label: null })
    expect(twinJointValue('revolute', binding(), point(NaN, 'deg'))).toEqual({
      value: null,
      label: null
    })
    const notMoved = binding({ status: 'not_moved', reason: 'two_joints' })
    expect(twinJointValue('revolute', notMoved, point(1, 'deg'))).toEqual({
      value: null,
      label: null
    })
    expect(twinJointValue('revolute', binding(), point(1, 'constructor')).value).toBeNull()
  })
})

describe('twinJointValues', () => {
  it('reads the bound channel, or its commanded twin, of each part on the bench', () => {
    const twin = twinOf([...arm().bodies], [joint()], [binding()])
    const part: TwinPartData = {
      points: new Map([
        ['elbow.position', point(90, 'deg')],
        ['elbow.commanded_position', point(45, 'deg')]
      ])
    }
    const parts = new Map([['p1', part]])
    expect(twinJointValues(twin, parts, false).get('j1')).toBeCloseTo(Math.PI / 2, 9)
    expect(twinJointValues(twin, parts, true).get('j1')).toBeCloseTo(Math.PI / 4, 9)
    expect(twinJointValues(twin, new Map(), false).size).toBe(0)
  })
})
