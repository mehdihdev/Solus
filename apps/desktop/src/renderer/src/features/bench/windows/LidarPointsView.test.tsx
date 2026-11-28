// SOLUSDEV-330 P5-10: the lidar window's point cloud viewer (live-bench.md §6, "Lidar"): a
// renderer that cannot be made reads `noPoints`; the cloud reaches the scene capped at 65,536
// points; unmounting releases the graphics context. The renderer is injected: no GPU here.
import { act, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BufferGeometry, Material, Object3D, Points, Scene } from 'three'
import { BENCH_COPY } from '../benchCopy.constants'
import { LidarPointsView, type PointsRenderer } from './LidarPointsView'
import { MAX_SCAN_POINTS } from './lidarScan'

interface FakeRenderer extends PointsRenderer {
  render: ReturnType<typeof vi.fn>
  dispose: ReturnType<typeof vi.fn>
  forceContextLoss: ReturnType<typeof vi.fn>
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

let frames: FrameRequestCallback[] = []
const disconnect = vi.fn()

/** Runs the animation frames asked so far, once. */
function nextFrame(): void {
  const due = frames
  frames = []
  act(() => due.forEach((callback) => callback(0)))
}

beforeEach(() => {
  frames = []
  disconnect.mockClear()
  vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => frames.push(callback))
  vi.stubGlobal('cancelAnimationFrame', () => {
    frames = []
  })
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe = (): void => undefined
      unobserve = (): void => undefined
      disconnect = disconnect
    }
  )
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

function cloudOf(renderer: FakeRenderer): Points {
  const scene = renderer.render.mock.calls[renderer.render.mock.calls.length - 1][0] as Scene
  const found = scene.children.find((child: Object3D) => child.type === 'Points')
  if (!found) throw new Error('the scene holds no points')
  return found as Points
}

const drawn = (cloud: Points): number => (cloud.geometry as BufferGeometry).drawRange.count

describe('LidarPointsView', () => {
  it('reads noPoints when the renderer cannot be made', async () => {
    const makeRenderer = vi.fn(() => {
      throw new Error('No GPU')
    })
    render(<LidarPointsView xyz={new Float32Array(9)} makeRenderer={makeRenderer} />)
    expect(await screen.findByText(BENCH_COPY.lidar.noPoints)).toBeInTheDocument()
    expect(makeRenderer).toHaveBeenCalledTimes(1)
  })

  it('puts the renderer canvas in the page and draws the cloud it is given', () => {
    const renderer = fakeRenderer()
    const { container } = render(
      <LidarPointsView
        xyz={Float32Array.from([1, 0, 0, 0, 2, 0, 0, 0, 3])}
        makeRenderer={() => renderer}
      />
    )
    expect(container.contains(renderer.domElement)).toBe(true)
    expect(screen.queryByText(BENCH_COPY.lidar.noPoints)).toBeNull()
    nextFrame()
    expect(renderer.render).toHaveBeenCalled()
    const cloud = cloudOf(renderer)
    expect(drawn(cloud)).toBe(3)
    const positions = (cloud.geometry as BufferGeometry).getAttribute('position')
    expect(Array.from(positions.array.slice(0, 9))).toEqual([1, 0, 0, 0, 2, 0, 0, 0, 3])
  })

  it('follows a newer cloud at its next frame', () => {
    const renderer = fakeRenderer()
    const { rerender } = render(
      <LidarPointsView xyz={new Float32Array(6)} makeRenderer={() => renderer} />
    )
    nextFrame()
    expect(drawn(cloudOf(renderer))).toBe(2)
    rerender(<LidarPointsView xyz={new Float32Array(12)} makeRenderer={() => renderer} />)
    nextFrame()
    expect(drawn(cloudOf(renderer))).toBe(4)
  })

  it('draws at most 65,536 points of a larger cloud', () => {
    const renderer = fakeRenderer()
    render(
      <LidarPointsView
        xyz={new Float32Array(3 * (MAX_SCAN_POINTS + 100))}
        makeRenderer={() => renderer}
      />
    )
    nextFrame()
    expect(drawn(cloudOf(renderer))).toBe(MAX_SCAN_POINTS)
  })

  it('draws the points in the colour of --ok', () => {
    const renderer = fakeRenderer()
    vi.spyOn(window, 'getComputedStyle').mockReturnValue({
      getPropertyValue: (name: string) => (name === '--ok' ? 'green' : '')
    } as CSSStyleDeclaration)
    render(<LidarPointsView xyz={new Float32Array(3)} makeRenderer={() => renderer} />)
    nextFrame()
    const material = cloudOf(renderer).material as Material & { color: { getStyle(): string } }
    expect(material.color.getStyle()).toBe('rgb(0,128,0)')
  })

  it('releases the graphics context when it unmounts', () => {
    const renderer = fakeRenderer()
    const { container, unmount } = render(
      <LidarPointsView xyz={new Float32Array(3)} makeRenderer={() => renderer} />
    )
    nextFrame()
    unmount()
    expect(renderer.dispose).toHaveBeenCalledTimes(1)
    expect(renderer.forceContextLoss).toHaveBeenCalledTimes(1)
    expect(container.contains(renderer.domElement)).toBe(false)
    expect(disconnect).toHaveBeenCalled()
    expect(frames).toHaveLength(0)
  })
})
