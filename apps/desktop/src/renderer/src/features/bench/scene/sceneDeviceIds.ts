/**
 * The devices the scene window's models are bound to (interface I5). The scene reads joint values
 * through the bench's one realtime source (live-bench.md Appendix B): it publishes these ids, and
 * the screen hands them to `useBenchRealtime` as extra devices, whose fallback reads them with its
 * own backoff and 401/403 stop. The scene polls nothing itself.
 */
import { create } from 'zustand'
import type { SceneModel } from './types'

const NONE: readonly string[] = []

const useSceneDeviceStore = create<{ ids: readonly string[] }>()(() => ({ ids: NONE }))

const same = (a: readonly string[], b: readonly string[]): boolean =>
  a.length === b.length && a.every((id, i) => id === b[i])

/** Each device a current model is bound to, once, sorted. */
export function sceneBoundDeviceIds(models: readonly SceneModel[]): string[] {
  const ids = models
    .filter((m) => m.source_current)
    .flatMap((m) => m.bindings.map((b) => b.device_id))
  return [...new Set(ids)].sort()
}

/** Replaces the published ids; the same set keeps the same array (no re-render, no re-read). */
export function publishSceneDeviceIds(ids: readonly string[]): void {
  const next = [...new Set(ids)].sort()
  if (same(useSceneDeviceStore.getState().ids, next)) return
  useSceneDeviceStore.setState({ ids: next.length === 0 ? NONE : next })
}

/** The ids the scene window publishes: one stable array while they do not change. */
export function useSceneDeviceIds(): readonly string[] {
  return useSceneDeviceStore((state) => state.ids)
}
