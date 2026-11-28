/**
 * The joint values of the scene's models, read from the bench's one realtime source. The scene
 * polls nothing itself: it publishes the devices its models are bound to (`sceneDeviceIds.ts`)
 * and the realtime source reads them, with its own backoff and 401/403 stop.
 */
import { useEffect } from 'react'
import type { BenchDeviceRecent } from '../../../lib/api/resources'
import { useBenchRealtimeData } from '../BenchRealtime'
import { jointValue } from './kinematics'
import { publishSceneDeviceIds, sceneBoundDeviceIds } from './sceneDeviceIds'
import type { SceneModel } from './types'

type SceneValues = Record<string, Record<string, number>>

/** Publishes the bound devices while mounted and not paused; none once it unmounts. */
function usePublishedDevices(models: readonly SceneModel[], paused: boolean): void {
  const key = paused ? '' : sceneBoundDeviceIds(models).join('\n')
  useEffect(() => {
    publishSceneDeviceIds(key === '' ? [] : key.split('\n'))
  }, [key])
  useEffect(() => () => publishSceneDeviceIds([]), [])
}

export function useSceneValues(project: string, models: SceneModel[], paused = false): SceneValues {
  const realtime = useBenchRealtimeData(project)
  usePublishedDevices(models, paused)
  if (paused || !realtime || realtime.blocked) return {}
  return valuesForModels(models, realtime.devices)
}

function valuesForModels(models: SceneModel[], devices: BenchDeviceRecent[]): SceneValues {
  const next: SceneValues = {}
  for (const model of models) {
    next[model.id] = {}
    for (const binding of model.bindings) {
      const point = devices
        .find((d) => d.device_id === binding.device_id)
        ?.signals.find((s) => s.signal === binding.signal)
        ?.points.at(-1)
      const value = jointValue(binding, point, model.source_current, Date.now())
      if (value !== null) next[model.id][binding.joint] = value
    }
  }
  return next
}
