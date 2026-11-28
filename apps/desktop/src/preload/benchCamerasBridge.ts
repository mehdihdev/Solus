// SOLUSDEV-330 P5C: the renderer end of `bench:cameras:here`, exposed as
// window.solus.bench.cameras. A pure factory over an injected ipcRenderer (the
// diagnosticsBridge pattern). Sends only the bindings and `fresh`; never rejects.
import { CAMERAS_HERE_CHANNEL, type CamerasHereAnswer } from '../main/media/cameraPorts.types'

export interface BenchCamerasIpc {
  invoke(channel: string, ...args: unknown[]): Promise<unknown>
}

export interface BenchCamerasBridge {
  here(bindings: readonly string[], fresh?: boolean): Promise<CamerasHereAnswer>
}

const isAnswer = (v: unknown): v is CamerasHereAnswer =>
  typeof v === 'object' &&
  v !== null &&
  !Array.isArray(v) &&
  typeof (v as { ok?: unknown }).ok === 'boolean'

export function createBenchCamerasBridge(ipc: BenchCamerasIpc): BenchCamerasBridge {
  return {
    here: async (bindings, fresh) => {
      try {
        const copy = [...bindings]
        const ask = fresh === true ? { bindings: copy, fresh: true } : { bindings: copy }
        const answer = await ipc.invoke(CAMERAS_HERE_CHANNEL, ask)
        return isAnswer(answer) ? answer : { ok: false, reason: 'unreadable' }
      } catch {
        return { ok: false, reason: 'unreadable' }
      }
    }
  }
}
