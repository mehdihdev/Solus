// SOLUSDEV-330: the board, in 3D, to orbit like KiCad's own 3D viewer — drag to turn it, right-drag
// to move it, scroll to zoom. The GLB is parsed in memory (never a URL), and the loader may read
// nothing beyond the model's own embedded data (`boardModel.ts:modelUrl`). Built like the Live
// Bench's SceneViewer: one renderer per mount, everything disposed on unmount.
import { useEffect, useRef, useState } from 'react'
import {
  AmbientLight,
  Box3,
  DirectionalLight,
  LoadingManager,
  type Material,
  type Mesh,
  type Object3D,
  PerspectiveCamera,
  Scene,
  Vector3,
  WebGLRenderer
} from 'three'
import { OrbitControls } from 'three/addons/controls/OrbitControls.js'
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js'
import { modelUrl } from './boardModel'

interface BoardModelViewProps {
  readonly model: ArrayBuffer
  readonly title: string
  /** Changing it puts the camera back where it started. */
  readonly resetKey: number
}

/** Where the camera starts: above and in front of the board, the whole of it in view. */
function frame(root: Object3D, camera: PerspectiveCamera, controls: OrbitControls): void {
  const box = new Box3().setFromObject(root)
  if (box.isEmpty()) return
  const center = box.getCenter(new Vector3())
  const size = Math.max(box.getSize(new Vector3()).length(), 1e-3)
  camera.near = size / 100
  camera.far = size * 100
  camera.position.copy(center).add(new Vector3(size * 0.55, size * 0.75, size * 0.85))
  camera.updateProjectionMatrix()
  controls.target.copy(center)
  controls.minDistance = size * 0.1
  controls.maxDistance = size * 8
  controls.update()
}

function dispose(root: Object3D): void {
  root.traverse((node) => {
    const mesh = node as Mesh
    mesh.geometry?.dispose()
    const materials: Material[] = Array.isArray(mesh.material)
      ? mesh.material
      : mesh.material
        ? [mesh.material]
        : []
    materials.forEach((material) => material.dispose())
  })
}

export function BoardModelView({ model, title, resetKey }: BoardModelViewProps): React.JSX.Element {
  const host = useRef<HTMLDivElement>(null)
  const refit = useRef<(() => void) | null>(null)
  const [state, setState] = useState<'loading' | 'ready' | 'no-gpu' | 'bad-model'>('loading')

  useEffect(() => {
    const element = host.current
    if (!element) return
    let renderer: WebGLRenderer
    try {
      renderer = new WebGLRenderer({ antialias: true, alpha: true })
    } catch {
      queueMicrotask(() => setState('no-gpu'))
      return
    }
    const scene = new Scene()
    const camera = new PerspectiveCamera(40, 1, 0.001, 1000)
    const controls = new OrbitControls(camera, renderer.domElement)
    controls.enableDamping = true
    const key = new DirectionalLight(0xffffff, 2.4)
    key.position.set(1, 2, 1.5)
    const fill = new DirectionalLight(0xffffff, 0.8)
    fill.position.set(-1.5, 1, -1)
    scene.add(new AmbientLight(0xffffff, 1.1), key, fill)
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2))
    renderer.domElement.setAttribute('aria-label', `${title}, in 3D`)
    element.appendChild(renderer.domElement)

    let root: Object3D | null = null
    let frameId = 0
    let disposed = false
    const manager = new LoadingManager()
    manager.setURLModifier(modelUrl)
    new GLTFLoader(manager).parse(
      model.slice(0),
      '',
      (gltf) => {
        if (disposed) return
        root = gltf.scene
        scene.add(root)
        frame(root, camera, controls)
        refit.current = () => root && frame(root, camera, controls)
        setState('ready')
      },
      () => !disposed && setState('bad-model')
    )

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
    const render = (): void => {
      if (disposed) return
      controls.update()
      renderer.render(scene, camera)
      frameId = requestAnimationFrame(render)
    }
    render()
    return () => {
      disposed = true
      refit.current = null
      cancelAnimationFrame(frameId)
      observer.disconnect()
      controls.dispose()
      if (root) dispose(root)
      renderer.dispose()
      renderer.forceContextLoss()
      renderer.domElement.remove()
    }
  }, [model, title])

  useEffect(() => {
    refit.current?.()
  }, [resetKey])

  return (
    <div className="sol-viewer-model">
      <div ref={host} className="sol-viewer-canvas" />
      {state === 'loading' && <p className="sol-viewer-note">Building the 3D view…</p>}
      {state === 'no-gpu' && (
        <p role="status" className="sol-viewer-note">
          The 3D view is unavailable on this graphics device. The picture in the chat still shows
          the board.
        </p>
      )}
      {state === 'bad-model' && (
        <p role="status" className="sol-viewer-note">
          This model could not be read. Ask SOL for the board again to export a fresh one.
        </p>
      )}
    </div>
  )
}
