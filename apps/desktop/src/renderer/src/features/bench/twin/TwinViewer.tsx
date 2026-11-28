/** The Digital twin's canvas (SOLUSDEV-330 P8, live-bench.md §6): bodies painted by state from CSS
 *  variables read once, the ghost, the tag anchors, the camera framed on the focus (eased; under
 *  reduced motion it jumps). The window's words and tags are the twin window's. */
import { useEffect, useRef, type ReactNode, type RefObject } from 'react'
import {
  AmbientLight,
  Color,
  DirectionalLight,
  LineBasicMaterial,
  PerspectiveCamera,
  Scene,
  Vector3,
  WebGLRenderer
} from 'three'
import { OrbitControls } from 'three/addons/controls/OrbitControls.js'
import type { PointsRenderer } from '../windows/LidarPointsView'
import type { Twin, TwinMeshJson } from './twin.types'
import {
  applyTwinJoints,
  buildTwinScene,
  disposeTwinScene,
  inTwinFocus,
  paintTwinMaterial,
  twinFraming,
  twinJointValues,
  type BuiltTwin,
  type TwinFraming
} from './twinScene'
import { twinGhost, type TwinPartData, type TwinStates } from './twinStates'

const CAMERA = { fovDeg: 45, near: 0.001, far: 10_000, pixelRatio: 2, tagOffsetPx: 8 } as const
const LIGHT = { direct: 2, ambient: 1.5 } as const
const FOCUS = { ease: 0.2, settledM: 1e-4, stale: 0.5, unfocused: 0.2 } as const
const REDUCED_MOTION = '(prefers-reduced-motion: reduce)'
const COLOUR_VARIABLES = { live: '--sw', design: '--mut', finding: '--err', ghost: '--tx' } as const
const FILL = { position: 'relative', width: '100%', height: '100%' } as const

type Palette = Record<keyof typeof COLOUR_VARIABLES, Color | null>

/** The part of a WebGL renderer the viewer uses (the lidar window's). */
export type TwinRenderer = PointsRenderer

/** Something drawn over a body (its F tag): at the body's joint, or its box's centre. */
export interface TwinAnchor {
  cadNodeId: string
  node: ReactNode
}

export interface TwinViewerProps {
  twin: Twin
  /** Fetched mesh JSON by mesh id; the parts on the bench and their newest points. */
  meshes: ReadonlyMap<string, TwinMeshJson>
  states: TwinStates
  parts: ReadonlyMap<string, TwinPartData>
  /** A group id or a root id the camera frames (the rest dim); null: the whole twin. */
  focus: string | null
  anchors?: readonly TwinAnchor[]
  /** Throws when this computer cannot draw. Tests inject a fake. */
  makeRenderer?: () => TwinRenderer
  onUnavailable?: () => void
}

const defaultRenderer = (): TwinRenderer => new WebGLRenderer({ antialias: true, alpha: true })

interface Viewer {
  twin: Twin
  live: BuiltTwin
  ghost: BuiltTwin
  palette: Palette
  camera: PerspectiveCamera
  controls: OrbitControls
  focus: string | null | undefined
  goal: TwinFraming | null
  ghostFor: { states: TwinStates | null } & ReturnType<typeof twinGhost>
}

function readPalette(element: HTMLElement): Palette {
  const style = getComputedStyle(element)
  // An unset variable leaves the material's own default: no colour is typed here.
  const [live, design, finding, ghost] = Object.values(COLOUR_VARIABLES)
    .map((name) => style.getPropertyValue(name).trim())
    .map((value) => (value === '' ? null : new Color(value)))
  return { live, design, finding, ghost }
}

function paintBodies(viewer: Viewer, props: TwinViewerProps): void {
  for (const body of viewer.twin.bodies) {
    const state = props.states.bodies.get(body.cadNodeId)
    const colour = viewer.palette[state?.state ?? 'design']
    const focused = inTwinFocus(body, props.focus) ? 1 : FOCUS.unfocused
    const opacity = (state?.dimmed ? FOCUS.stale : 1) * focused
    const materials = viewer.live.bodies.get(body.cadNodeId)?.materials ?? []
    materials.forEach((material) => paintTwinMaterial(material, colour, opacity))
  }
  paintRoots(viewer, props.states) // a finding with no part subject outlines its root
}

function paintRoots({ live, palette }: Viewer, states: TwinStates): void {
  for (const [rootId, outline] of live.rootOutlines) {
    outline.visible = states.outlinedRoots.includes(rootId)
    if (palette.finding) (outline.material as LineBasicMaterial).color.copy(palette.finding)
  }
}

/** The ghost: the commanded joints' moving subtrees at their command, the rest at the live pose. */
function poseGhost(
  viewer: Viewer,
  props: TwinViewerProps,
  live: ReadonlyMap<string, number>
): void {
  if (viewer.ghostFor.states !== props.states)
    viewer.ghostFor = { states: props.states, ...twinGhost(viewer.twin, props.states) }
  const { shown, joints } = viewer.ghostFor
  const values = new Map(live)
  for (const [joint, value] of twinJointValues(viewer.twin, props.parts, true))
    if (joints.has(joint)) values.set(joint, value)
  applyTwinJoints(viewer.ghost, values)
  viewer.ghost.bodies.forEach((drawn, id) => (drawn.object.visible = shown.has(id)))
}

/** A new focus frames the camera on it: at once the first time and under reduced motion. */
function refocus(viewer: Viewer, focus: string | null): void {
  const jump = viewer.focus === undefined || (window.matchMedia?.(REDUCED_MOTION).matches ?? false)
  viewer.focus = focus
  const goal = twinFraming(viewer.live, viewer.twin, focus)
  viewer.goal = jump ? null : goal
  if (!jump || !goal) return
  viewer.camera.position.copy(goal.position)
  viewer.controls.target.copy(goal.target)
}

function frameCamera(viewer: Viewer, focus: string | null): void {
  if (viewer.focus !== focus) refocus(viewer, focus)
  const goal = viewer.goal
  if (!goal) return
  viewer.camera.position.lerp(goal.position, FOCUS.ease)
  viewer.controls.target.lerp(goal.target, FOCUS.ease)
  if (viewer.camera.position.distanceTo(goal.position) < FOCUS.settledM) viewer.goal = null
}

function placeAnchors(viewer: Viewer, labels: Map<string, HTMLElement>, host: HTMLElement): void {
  for (const [id, label] of labels) {
    const anchor = viewer.live.bodies.get(id)?.anchor
    const point = anchor?.getWorldPosition(new Vector3()).project(viewer.camera)
    label.style.display = !point || point.z < -1 || point.z > 1 ? 'none' : 'block'
    if (!point) continue
    label.style.left = `${((point.x + 1) * host.clientWidth) / 2 + CAMERA.tagOffsetPx}px`
    label.style.top = `${((1 - point.y) * host.clientHeight) / 2}px`
  }
}

function makeViewer(host: HTMLElement, renderer: TwinRenderer, props: TwinViewerProps): Viewer {
  const camera = new PerspectiveCamera(CAMERA.fovDeg, 1, CAMERA.near, CAMERA.far)
  camera.up.set(0, 0, 1)
  const { twin, meshes } = props
  const [palette, ghost] = [readPalette(host), buildTwinScene(twin, meshes, { ghost: true })]
  ghost.bodies.forEach((drawn) =>
    drawn.materials.forEach((m) => paintTwinMaterial(m, palette.ghost, m.opacity))
  )
  const controls = new OrbitControls(camera, renderer.domElement)
  const ghostFor = { states: null, shown: new Set<string>(), joints: new Set<string>() }
  const live = buildTwinScene(twin, meshes)
  return { twin, live, ghost, palette, camera, controls, focus: undefined, goal: null, ghostFor }
}

function drawFrame(viewer: Viewer, props: TwinViewerProps): void {
  const live = twinJointValues(viewer.twin, props.parts, false)
  applyTwinJoints(viewer.live, live)
  poseGhost(viewer, props, live)
  paintBodies(viewer, props)
  frameCamera(viewer, props.focus)
  viewer.controls.update()
}

/** Builds the scene in `host` and starts its frame loop; the returned function releases all. */
function startViewer(
  host: HTMLElement,
  renderer: TwinRenderer,
  latest: RefObject<TwinViewerProps>,
  labels: RefObject<Map<string, HTMLElement>>
): () => void {
  const viewer = makeViewer(host, renderer, latest.current)
  const scene = new Scene()
  const light = new DirectionalLight(0xffffff, LIGHT.direct)
  light.position.set(2, -2, 4)
  scene.add(new AmbientLight(0xffffff, LIGHT.ambient), light, viewer.live.root, viewer.ghost.root)
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, CAMERA.pixelRatio))
  host.appendChild(renderer.domElement)
  const resize = (): void => {
    renderer.setSize(Math.max(host.clientWidth, 1), Math.max(host.clientHeight, 1))
    viewer.camera.aspect = Math.max(host.clientWidth, 1) / Math.max(host.clientHeight, 1)
    viewer.camera.updateProjectionMatrix()
  }
  resize()
  const observer = new ResizeObserver(resize)
  observer.observe(host)
  let frame = 0
  let disposed = false
  const draw = (): void => {
    if (disposed) return
    drawFrame(viewer, latest.current)
    scene.updateMatrixWorld(true)
    placeAnchors(viewer, labels.current, host)
    renderer.render(scene, viewer.camera)
    frame = requestAnimationFrame(draw)
  }
  frame = requestAnimationFrame(draw)
  return () => {
    disposed = true
    cancelAnimationFrame(frame)
    observer.disconnect()
    viewer.controls.dispose()
    disposeTwinScene(viewer.live)
    disposeTwinScene(viewer.ghost)
    renderer.dispose()
    renderer.forceContextLoss()
    renderer.domElement.remove()
  }
}

export function TwinViewer(props: TwinViewerProps): React.JSX.Element {
  const { twin, meshes, anchors = [], makeRenderer = defaultRenderer } = props
  const host = useRef<HTMLDivElement>(null)
  const latest = useRef(props)
  const labels = useRef(new Map<string, HTMLElement>())
  useEffect(() => {
    latest.current = props
  }, [props])
  useEffect(() => {
    const element = host.current
    if (!element) return
    let renderer: TwinRenderer
    try {
      renderer = makeRenderer()
    } catch {
      queueMicrotask(() => latest.current.onUnavailable?.())
      return
    }
    return startViewer(element, renderer, latest, labels)
  }, [twin, meshes, makeRenderer])
  const keep = (id: string) => (element: HTMLDivElement | null) => {
    if (element) labels.current.set(id, element)
    else labels.current.delete(id)
  }
  return (
    <div style={FILL}>
      <div ref={host} style={{ ...FILL, overflow: 'hidden' }} />
      {anchors.map((anchor) => (
        <div
          key={anchor.cadNodeId}
          className="bench-twin__anchor"
          style={{ position: 'absolute', display: 'none' }}
          ref={keep(anchor.cadNodeId)}
        >
          {anchor.node}
        </div>
      ))}
    </div>
  )
}
