// SOLUSDEV-330 P2 fixes (entry 26, interface I5): the scene window reads through the one realtime
// source. It publishes the devices its models are bound to, the screen hands them to the realtime
// source, and the scene polls nothing of its own.
import { act, render, renderHook, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  getBenchDeviceRecent,
  listEntities,
  type BenchDeviceRecent
} from '../../../lib/api/resources'
import { BenchRealtimeContext, type BenchRealtimeData } from '../BenchRealtime'
import { listSceneModels } from './sceneApi'
import { publishSceneDeviceIds, sceneBoundDeviceIds, useSceneDeviceIds } from './sceneDeviceIds'
import { ScenePanel } from './ScenePanel'
import type { SceneModel } from './types'
import { useSceneValues } from './useSceneValues'

const viewer = vi.hoisted(() => vi.fn())
vi.mock('./SceneViewer', () => ({
  SceneViewer: (props: { values: Record<string, Record<string, number>> }) => {
    viewer(props.values)
    return <div>3D scene</div>
  }
}))
vi.mock('./sceneApi', () => ({
  listSceneModels: vi.fn(),
  importSceneModel: vi.fn(),
  confirmSceneMapping: vi.fn()
}))
vi.mock('../../../lib/api/resources', () => ({
  listEntities: vi.fn(),
  uploadArtifact: vi.fn(),
  getBenchDeviceRecent: vi.fn()
}))

const model = (id: string, devices: string[], current = true): SceneModel =>
  ({
    id,
    robot_id: 'robot',
    name: id,
    version: 1,
    artifact_id: 'a',
    source_entity_id: null,
    source_revision: null,
    source_current: current,
    model: { links: [], joints: [], warnings: [] },
    bindings: devices.map((device_id, i) => ({
      joint: `j${i}`,
      part_entity_id: 'part',
      device_id,
      signal: 'elbow.position',
      unit: 'rad',
      scale: 1,
      offset: 0
    }))
  }) as SceneModel

const realtime = (
  devices: BenchDeviceRecent[],
  extra: Partial<BenchRealtimeData> = {}
): BenchRealtimeData =>
  ({
    project: 'p',
    ready: true,
    blocked: false,
    clock: 0,
    devices,
    receivedAt: 0,
    focused: null,
    events: [],
    eventsFailed: false,
    ...extra
  }) satisfies BenchRealtimeData

const stream = (deviceId: string, value: number): BenchDeviceRecent => ({
  device_id: deviceId,
  resolved_entity_id: 'part',
  signals: [
    {
      signal: 'elbow.position',
      points: [{ timestamp: new Date().toISOString(), value, unit: 'rad' }]
    }
  ]
})

beforeEach(() => {
  act(() => publishSceneDeviceIds([]))
  vi.mocked(getBenchDeviceRecent).mockReset()
  vi.mocked(listEntities).mockResolvedValue([])
})
afterEach(() => {
  vi.useRealTimers()
})

describe('sceneBoundDeviceIds and the published ids', () => {
  it('lists each device a current model is bound to, once, in order', () => {
    const models = [model('m1', ['b', 'a', 'b']), model('m2', ['c'], false)]
    expect(sceneBoundDeviceIds(models)).toEqual(['a', 'b'])
    expect(sceneBoundDeviceIds([])).toEqual([])
  })

  it('keeps one stable array while the ids do not change', () => {
    const { result } = renderHook(() => useSceneDeviceIds())
    act(() => publishSceneDeviceIds(['b', 'a']))
    const first = result.current
    expect(first).toEqual(['a', 'b'])
    act(() => publishSceneDeviceIds(['a', 'b', 'a']))
    expect(result.current).toBe(first)
    act(() => publishSceneDeviceIds([]))
    expect(result.current).toEqual([])
  })
})

describe('useSceneValues: the one realtime source', () => {
  it('publishes the bound devices while mounted and none after', () => {
    const models = [model('m1', ['dev-x'])]
    const { unmount } = renderHook(() => useSceneValues('p', models))
    expect(renderHook(() => useSceneDeviceIds()).result.current).toEqual(['dev-x'])
    unmount()
    expect(renderHook(() => useSceneDeviceIds()).result.current).toEqual([])
  })

  it('publishes nothing while paused', () => {
    renderHook(() => useSceneValues('p', [model('m1', ['dev-x'])], true))
    expect(renderHook(() => useSceneDeviceIds()).result.current).toEqual([])
  })

  it('reads joint values from the realtime devices', () => {
    const wrapper = ({ children }: { children: ReactNode }): React.JSX.Element => (
      <BenchRealtimeContext.Provider value={realtime([stream('dev-x', 0.5)])}>
        {children}
      </BenchRealtimeContext.Provider>
    )
    const { result } = renderHook(() => useSceneValues('p', [model('m1', ['dev-x'])]), {
      wrapper
    })
    expect(result.current).toEqual({ m1: { j0: 0.5 } })
  })

  it('reads nothing while the realtime source is blocked', () => {
    const wrapper = ({ children }: { children: ReactNode }): React.JSX.Element => (
      <BenchRealtimeContext.Provider value={realtime([stream('dev-x', 0.5)], { blocked: true })}>
        {children}
      </BenchRealtimeContext.Provider>
    )
    const { result } = renderHook(() => useSceneValues('p', [model('m1', ['dev-x'])]), {
      wrapper
    })
    expect(result.current).toEqual({})
  })

  it('never polls telemetry itself, whatever the stream holds', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'setTimeout', 'clearTimeout'] })
    vi.mocked(listSceneModels).mockResolvedValue([model('m1', ['dev-missing'])])
    render(
      <BenchRealtimeContext.Provider value={realtime([], { ready: false })}>
        <ScenePanel projectId="p" compact />
      </BenchRealtimeContext.Provider>
    )
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000)
    })
    expect(screen.getByText('3D scene')).toBeInTheDocument()
    expect(getBenchDeviceRecent).not.toHaveBeenCalled()
    expect(renderHook(() => useSceneDeviceIds()).result.current).toEqual(['dev-missing'])
  })
})
