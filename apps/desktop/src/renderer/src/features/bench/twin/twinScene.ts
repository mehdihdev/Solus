/**
 * The Digital twin as a three.js group (SOLUSDEV-330 P8, live-bench.md §6 "Digital twin"). Every
 * matrix is in its root's frame: a body sits in its parent's frame; a body on a moving joint sits
 * in a frame re-based about the pivot (`originM`, a moving group, an offset by `-originM`), so the
 * joint turns the child subtree about the pivot. A ready, fetched mesh draws its triangles; any
 * other body with a size draws an outline box; no size draws nothing. No colour is typed here. */
import {
  Box3,
  Box3Helper,
  BoxGeometry,
  BufferGeometry,
  EdgesGeometry,
  Float32BufferAttribute,
  Group,
  LineBasicMaterial,
  LineDashedMaterial,
  LineSegments,
  Matrix4,
  Mesh,
  MeshStandardMaterial,
  Object3D,
  Vector3,
  type Color
} from 'three'
import { TWIN_UNIT_FACTOR } from './twinApi'
import { TWIN_COPY } from './twinCopy.constants'
import type {
  JointKind,
  Twin,
  TwinBinding,
  TwinBody,
  TwinJoint,
  TwinMeshJson,
  TwinReason
} from './twin.types'
import { commandedChannel, type TwinPartData, type TwinPoint } from './twinStates'

const MESH_ROUGHNESS = 0.65
const GHOST_FILL_OPACITY = 0.25
/** The ghost's dashed outline: `--tx` at 55 % (live-bench.md §6). */
const GHOST_LINE = { dashSize: 0.01, gapSize: 0.01, transparent: true, opacity: 0.55 } as const
const FLOATS_PER_VERTEX = 3
const RAW_UNIT = 'raw'
const MIN_FRAME_SIZE_M = 0.3
const CAMERA_HEIGHT_SHARE = 0.8

type Meshes = ReadonlyMap<string, TwinMeshJson>
export type TwinMaterial = MeshStandardMaterial | LineBasicMaterial | LineDashedMaterial

export interface BuiltTwinBody {
  /** Holds the body's content, placed by its matrix; its children are the body's drawing only. */
  object: Group
  /** Where a tag sits: the joint's pivot for a jointed body, else the box's centre. */
  anchor: Object3D
  drawn: 'mesh' | 'box' | 'none'
  materials: readonly TwinMaterial[]
  reason: TwinReason | null
}

export interface BuiltTwin {
  root: Group
  bodies: ReadonlyMap<string, BuiltTwinBody>
  /** The moving group of each joint, with its joint. */
  joints: ReadonlyMap<string, { moving: Group; joint: TwinJoint }>
  /** A box around each root's bodies, hidden until a finding outlines the root. */
  rootOutlines: ReadonlyMap<string, Box3Helper>
}

export interface TwinBuildOptions {
  /** The expected pose's copy: translucent fill, a dashed outline. */
  ghost?: boolean
}

export interface TwinFraming {
  position: Vector3
  target: Vector3
}

/** Where a joint goes: `value` in radians or metres, or none with what to say. */
export type TwinPlacement = { value: number } | { value: null; label: string | null }

const vec = (xyz: readonly number[]): Vector3 => new Vector3(xyz[0], xyz[1], xyz[2])

function boxSize(body: TwinBody): { size: Vector3; centre: Vector3 } | null {
  if (body.reason === 'no_size' || !body.bboxMinM || !body.bboxMaxM) return null
  const min = vec(body.bboxMinM)
  const max = vec(body.bboxMaxM)
  const size = max.clone().sub(min)
  if (!(size.x > 0 && size.y > 0 && size.z > 0)) return null
  return { size, centre: min.add(max).multiplyScalar(1 / 2) }
}

function outlineBox(size: Vector3, centre: Vector3, ghost: boolean): LineSegments {
  const box = new BoxGeometry(size.x, size.y, size.z)
  const edges = new EdgesGeometry(box)
  box.dispose()
  const material = ghost ? new LineDashedMaterial(GHOST_LINE) : new LineBasicMaterial()
  const lines = new LineSegments(edges, material)
  if (ghost) lines.computeLineDistances()
  lines.position.copy(centre)
  return lines
}

function meshOf(vertices: readonly number[], ghost: boolean): Mesh {
  const geometry = new BufferGeometry()
  geometry.setAttribute('position', new Float32BufferAttribute(vertices, FLOATS_PER_VERTEX))
  geometry.computeVertexNormals()
  const material = new MeshStandardMaterial({ roughness: MESH_ROUGHNESS })
  if (ghost)
    Object.assign(material, { transparent: true, opacity: GHOST_FILL_OPACITY, depthWrite: false })
  return new Mesh(geometry, material)
}

function pieceOf(body: TwinBody, meshes: Meshes): readonly number[] | null {
  if (body.mesh?.status !== 'ready') return null
  const { meshId, key } = body.mesh
  const json = meshes.get(meshId)
  const piece = json && Object.hasOwn(json, key) ? json[key] : undefined
  return piece && piece.vertices.length > 0 ? piece.vertices : null
}

function drawBody(body: TwinBody, meshes: Meshes, ghost: boolean): BuiltTwinBody {
  const object = new Group()
  object.name = `${ghost ? 'twin-ghost' : 'twin-body'}:${body.cadNodeId}`
  new Matrix4()
    .set(...(body.matrix as Parameters<Matrix4['set']>))
    .decompose(object.position, object.quaternion, object.scale)
  const box = boxSize(body)
  const vertices = pieceOf(body, meshes)
  const parts: (Mesh | LineSegments)[] = []
  if (vertices) parts.push(meshOf(vertices, ghost))
  if (box && (!vertices || ghost)) parts.push(outlineBox(box.size, box.centre, ghost))
  const anchor = new Object3D()
  if (box) anchor.position.copy(box.centre)
  object.add(...parts, anchor)
  return {
    object,
    anchor,
    drawn: vertices ? 'mesh' : box ? 'box' : 'none',
    materials: parts.map((part) => part.material as TwinMaterial),
    reason: body.reason
  }
}

interface FrameBuild {
  twin: Twin
  byId: ReadonlyMap<string, TwinBody>
  roots: ReadonlyMap<string, Group>
  top: Group
  frames: Map<string, Group>
  joints: Map<string, { moving: Group; joint: TwinJoint }>
  pivots: Map<string, Group>
}

/** The pivot, moving and offset groups of `joint` in `parent`; answers the child's frame. */
function jointFrame(build: FrameBuild, parent: Group, joint: TwinJoint): Group {
  const pivot = new Group()
  const moving = new Group()
  const offset = new Group()
  pivot.position.copy(vec(joint.originM))
  offset.position.copy(vec(joint.originM).negate())
  parent.add(pivot)
  pivot.add(moving)
  moving.add(offset)
  build.joints.set(joint.id, { moving, joint })
  build.pivots.set(joint.childBody, pivot)
  return offset
}

function rootFrameOf(build: FrameBuild, body: TwinBody | undefined): Group {
  return (body && build.roots.get(body.rootId)) ?? build.top
}

/** The body's parent when it is a row of this twin and no cycle reaches it, else null. */
function parentOf(build: FrameBuild, body: TwinBody, visiting: Set<string>): string | null {
  const parentId = body.parentBody
  return parentId !== null && build.byId.has(parentId) && !visiting.has(body.cadNodeId)
    ? parentId
    : null
}

/** The frame a body and its fixed children sit in; a cycle or a lost parent falls to the root. */
function frameOf(build: FrameBuild, id: string, visiting: Set<string>): Group {
  const known = build.frames.get(id)
  if (known) return known
  const body = build.byId.get(id)
  const parentId = body ? parentOf(build, body, visiting) : null
  if (!body || parentId === null) {
    const rootFrame = rootFrameOf(build, body)
    build.frames.set(id, rootFrame)
    return rootFrame
  }
  visiting.add(id)
  const parent = frameOf(build, parentId, visiting)
  const joint = build.twin.joints.find((j) => j.id === body.jointId && j.childBody === id)
  const frame = joint ? jointFrame(build, parent, joint) : parent
  build.frames.set(id, frame)
  return frame
}

function outlineRoots(
  top: Group,
  bodies: BuiltTwin['bodies'],
  twin: Twin
): Map<string, Box3Helper> {
  top.updateMatrixWorld(true)
  const outlines = new Map<string, Box3Helper>()
  for (const root of twin.roots) {
    const box = new Box3()
    for (const body of twin.bodies)
      if (body.rootId === root.id)
        box.union(new Box3().setFromObject(bodies.get(body.cadNodeId)!.object))
    if (box.isEmpty()) continue
    const helper = new Box3Helper(box)
    helper.visible = false
    top.add(helper)
    outlines.set(root.id, helper)
  }
  return outlines
}

export function buildTwinScene(
  twin: Twin,
  meshes: Meshes,
  options: TwinBuildOptions = {}
): BuiltTwin {
  const top = new Group()
  const roots = new Map(twin.roots.map((root) => [root.id, new Group()]))
  roots.forEach((group, id) => {
    group.name = `twin-root:${id}`
    top.add(group)
  })
  const build: FrameBuild = {
    twin,
    byId: new Map(twin.bodies.map((b) => [b.cadNodeId, b])),
    roots,
    top,
    frames: new Map(),
    joints: new Map(),
    pivots: new Map()
  }
  const bodies = new Map<string, BuiltTwinBody>()
  for (const body of twin.bodies) {
    const drawn = drawBody(body, meshes, options.ghost ?? false)
    frameOf(build, body.cadNodeId, new Set()).add(drawn.object)
    const pivot = build.pivots.get(body.cadNodeId)
    bodies.set(body.cadNodeId, pivot ? { ...drawn, anchor: pivot } : drawn)
  }
  return { root: top, bodies, joints: build.joints, rootOutlines: outlineRoots(top, bodies, twin) }
}

/** Turns or slides each joint by its value (radians or metres); a joint with none rests at zero. */
export function applyTwinJoints(built: BuiltTwin, values: ReadonlyMap<string, number>): void {
  for (const [id, { moving, joint }] of built.joints) {
    moving.position.set(0, 0, 0)
    moving.quaternion.identity()
    const value = values.get(id)
    if (value === undefined || !Number.isFinite(value)) continue
    const axis = vec(joint.axis).normalize()
    if (joint.kind === 'prismatic') moving.position.copy(axis.multiplyScalar(value))
    else moving.quaternion.setFromAxisAngle(axis, value)
  }
}

const NONE: TwinPlacement = { value: null, label: null }

function factorOf(kind: JointKind, unit: string | null): number | undefined {
  const table = TWIN_UNIT_FACTOR[kind]
  return unit !== null && Object.hasOwn(table, unit) ? table[unit] : undefined
}

function clamp(value: number, lower: number | null, upper: number | null, factor: number): number {
  const low = lower === null ? value : Math.max(lower * factor, value)
  return upper === null ? low : Math.min(upper * factor, low)
}

/** The point's position clamped to the part's limits (its unit), times the direction, plus the
 *  zero (twin unit), in radians or metres; a unit not an angle or a length places nothing. */
export function twinJointValue(
  kind: JointKind,
  binding: TwinBinding,
  point: TwinPoint | undefined
): TwinPlacement {
  if (binding.status !== 'bound' || !point || !Number.isFinite(point.v)) return NONE
  const factor = factorOf(kind, point.unit)
  if (factor === undefined)
    // A point with no unit is the `raw` calibration mode's (spec 6.B19).
    return { value: null, label: TWIN_COPY.binding.notAPosition(point.unit ?? RAW_UNIT) }
  const zeroFactor =
    kind === 'revolute' ? TWIN_UNIT_FACTOR.revolute.deg : TWIN_UNIT_FACTOR.prismatic.mm
  const position = clamp(point.v * factor, binding.lower, binding.upper, factor)
  const value = binding.direction * position + binding.zero * zeroFactor
  return Number.isFinite(value) ? { value } : NONE
}

/** Each bound joint's value from the parts on the bench: their position, or their command. */
export function twinJointValues(
  twin: Twin,
  parts: ReadonlyMap<string, TwinPartData>,
  commanded: boolean
): Map<string, number> {
  const kinds = new Map(twin.joints.map((joint) => [joint.id, joint.kind]))
  const values = new Map<string, number>()
  for (const binding of twin.bindings) {
    const kind = binding.jointId === null ? undefined : kinds.get(binding.jointId)
    const part = parts.get(binding.partId)
    if (!kind || !part || binding.channel === null) continue
    const channel = commanded ? commandedChannel(binding.channel) : binding.channel
    const placed = twinJointValue(kind, binding, part.points.get(channel))
    if (placed.value !== null) values.set(binding.jointId!, placed.value)
  }
  return values
}

export const inTwinFocus = (body: TwinBody, focus: string | null): boolean =>
  focus === null || body.groupId === focus || body.rootId === focus

/** Where the camera looks at the focus (a group or a root; null: all) from, as drawn now. */
export function twinFraming(
  built: BuiltTwin,
  twin: Twin,
  focus: string | null
): TwinFraming | null {
  built.root.updateMatrixWorld(true)
  const box = new Box3()
  for (const body of twin.bodies) {
    const drawn = built.bodies.get(body.cadNodeId)
    if (drawn && inTwinFocus(body, focus)) box.union(new Box3().setFromObject(drawn.object))
  }
  if (box.isEmpty()) return focus === null ? null : twinFraming(built, twin, null)
  const target = box.getCenter(new Vector3())
  const size = Math.max(box.getSize(new Vector3()).length(), MIN_FRAME_SIZE_M)
  const standoff = new Vector3(size, -size, size * CAMERA_HEIGHT_SHARE)
  return { target, position: target.clone().add(standoff) }
}

export function paintTwinMaterial(
  material: TwinMaterial,
  colour: Color | null,
  opacity: number
): void {
  if (colour) material.color.copy(colour)
  if (material.transparent !== opacity < 1) material.needsUpdate = true
  material.transparent = opacity < 1
  material.opacity = opacity
}

export function disposeTwinScene(built: BuiltTwin): void {
  built.root.traverse((object) => {
    if (object instanceof Mesh || object instanceof LineSegments) {
      ;(object.geometry as BufferGeometry).dispose()
      const materials = Array.isArray(object.material) ? object.material : [object.material]
      materials.forEach((material) => material.dispose())
    }
  })
  built.root.clear()
}
