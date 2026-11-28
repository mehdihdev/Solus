/**
 * The lidar window's point cloud viewer (live-bench.md §6, "Lidar"): a `THREE.Points` cloud in
 * the scene window's manner (a ResizeObserver, a requestAnimationFrame loop, `dispose` with
 * `forceContextLoss`). The cloud is drawn in `--ok`. A computer that cannot make a WebGL
 * renderer reads `noPoints`. The renderer is injected so tests run with no graphics device.
 */
import { useEffect, useRef, useState, type JSX, type RefObject } from 'react'
import {
  BufferAttribute,
  BufferGeometry,
  PerspectiveCamera,
  Points,
  PointsMaterial,
  Scene,
  WebGLRenderer
} from 'three'
import { BENCH_COPY } from '../benchCopy.constants'
import { MAX_SCAN_POINTS } from './lidarScan'

const FLOATS_PER_POINT = 3
const MAX_PIXEL_RATIO = 2
const POINT_SIZE_PX = 2
const CAMERA_FOV_DEG = 45
const CAMERA_NEAR = 0.01
const CAMERA_FAR = 10_000
/** How many extents away the camera stands, and the least distance it keeps. */
const CAMERA_STANDOFF = 2.2
const CAMERA_MIN_DISTANCE = 1
const CAMERA_HEIGHT_SHARE = 0.8
const COLOUR_VARIABLE = '--ok'

/** The part of a WebGL renderer the viewer uses. */
export interface PointsRenderer {
  readonly domElement: HTMLElement
  setPixelRatio(ratio: number): void
  setSize(width: number, height: number): void
  render(scene: Scene, camera: PerspectiveCamera): void
  dispose(): void
  forceContextLoss(): void
}

export interface LidarPointsViewProps {
  /** The cloud, x y z in metres; at most 65,536 points are drawn. */
  xyz: Float32Array
  /** Makes the renderer; throws when this computer cannot draw. Tests inject a fake. */
  makeRenderer?: () => PointsRenderer
}

const defaultRenderer = (): PointsRenderer => new WebGLRenderer({ antialias: false, alpha: true })

interface Cloud {
  points: Points
  positions: BufferAttribute
  geometry: BufferGeometry
  material: PointsMaterial
}

function createCloud(colour: string): Cloud {
  const positions = new BufferAttribute(new Float32Array(MAX_SCAN_POINTS * FLOATS_PER_POINT), 3)
  const geometry = new BufferGeometry()
  geometry.setAttribute('position', positions)
  geometry.setDrawRange(0, 0)
  const material = new PointsMaterial({ size: POINT_SIZE_PX, sizeAttenuation: false })
  // An unset variable leaves the material's own default: no colour is typed here.
  if (colour !== '') material.color.set(colour)
  const points = new Points(geometry, material)
  // The bounds are never recomputed as the cloud changes: it is always drawn.
  points.frustumCulled = false
  return { points, positions, geometry, material }
}

/** Copies the cloud in (at most the cap) and returns its largest finite coordinate. */
function loadCloud(cloud: Cloud, xyz: Float32Array): number {
  const count = Math.min(Math.floor(xyz.length / FLOATS_PER_POINT), MAX_SCAN_POINTS)
  const held = xyz.subarray(0, count * FLOATS_PER_POINT)
  const target = cloud.positions.array as Float32Array
  target.set(held)
  cloud.positions.needsUpdate = true
  cloud.geometry.setDrawRange(0, count)
  let extent = 0
  for (const value of held) if (Number.isFinite(value)) extent = Math.max(extent, Math.abs(value))
  return extent
}

function fitCamera(camera: PerspectiveCamera, extent: number): void {
  const distance = Math.max(extent * CAMERA_STANDOFF, CAMERA_MIN_DISTANCE)
  camera.position.set(0, -distance, distance * CAMERA_HEIGHT_SHARE)
  camera.lookAt(0, 0, 0)
}

function disposeCloud(cloud: Cloud): void {
  cloud.geometry.dispose()
  cloud.material.dispose()
}

/**
 * Builds the scene in `element` and starts its frame loop; the returned function stops it and
 * releases the renderer. The loop reads the newest cloud from `latest` and copies it in only
 * when it is a new array.
 */
function startViewer(
  element: HTMLElement,
  renderer: PointsRenderer,
  latest: RefObject<Float32Array>
): () => void {
  const scene = new Scene()
  const camera = new PerspectiveCamera(CAMERA_FOV_DEG, 1, CAMERA_NEAR, CAMERA_FAR)
  camera.up.set(0, 0, 1)
  const cloud = createCloud(getComputedStyle(element).getPropertyValue(COLOUR_VARIABLE).trim())
  scene.add(cloud.points)
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, MAX_PIXEL_RATIO))
  element.appendChild(renderer.domElement)
  const resize = (): void => {
    const width = Math.max(element.clientWidth, 1)
    const height = Math.max(element.clientHeight, 1)
    renderer.setSize(width, height)
    camera.aspect = width / height
    camera.updateProjectionMatrix()
  }
  resize()
  const observer = new ResizeObserver(resize)
  observer.observe(element)
  let frame = 0
  let disposed = false
  let shown: Float32Array | null = null
  const draw = (): void => {
    if (disposed) return
    if (latest.current !== shown) {
      shown = latest.current
      fitCamera(camera, loadCloud(cloud, shown))
    }
    renderer.render(scene, camera)
    frame = requestAnimationFrame(draw)
  }
  frame = requestAnimationFrame(draw)
  return () => {
    disposed = true
    cancelAnimationFrame(frame)
    observer.disconnect()
    disposeCloud(cloud)
    renderer.dispose()
    renderer.forceContextLoss()
    renderer.domElement.remove()
  }
}

export function LidarPointsView(props: LidarPointsViewProps): JSX.Element {
  const { xyz, makeRenderer = defaultRenderer } = props
  const host = useRef<HTMLDivElement>(null)
  const latest = useRef(xyz)
  const [unavailable, setUnavailable] = useState(false)
  useEffect(() => {
    latest.current = xyz
  }, [xyz])
  useEffect(() => {
    const element = host.current
    if (!element) return
    let renderer: PointsRenderer
    try {
      renderer = makeRenderer()
    } catch {
      queueMicrotask(() => setUnavailable(true))
      return
    }
    return startViewer(element, renderer, latest)
  }, [makeRenderer])
  return (
    <div className="bench-lidar__view">
      <div className="bench-lidar__points" ref={host} />
      {unavailable && (
        <p className="bench-window__empty" role="status">
          {BENCH_COPY.lidar.noPoints}
        </p>
      )}
    </div>
  )
}
