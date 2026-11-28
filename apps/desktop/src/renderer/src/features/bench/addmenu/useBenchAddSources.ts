/**
 * What the add menu reads (live-bench.md §7). The part views are the screen's one read, passed
 * in: the menu, the picker and the windows share it. Runs: the first page, read once each time
 * the menu opens. Board headlines (for the restart confirm) come from the shell's device rows of
 * this project. No entity, hardware part or machine is read here.
 */
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useDeviceStore } from '../../hardware/deviceStore'
import type { PartView } from '../benchScreen.types'
import { listCameras, type LocalCamera, type MediaDevicesLike } from '../media/cameraSource'
import { CT_BINDINGS_MAX, decodeCamerasHere, type CamerasHereAnswer } from '../media/cameraTie'
import { listRuns, type RunSummary } from '../runs/runsApi'
import { ownBindings } from './benchAddMenuModel'

export type AddRunsStatus = 'idle' | 'loading' | 'ready' | 'failed'

export interface BenchAddSources {
  views: readonly PartView[]
  /** The first page of runs of this open; empty until it answers, and after a failure. */
  runs: readonly RunSummary[]
  runsStatus: AddRunsStatus
  /** `device_ref` to the backend's one-line headline, for the boards this machine sees. */
  headlines: ReadonlyMap<string, string>
  /** This computer's cameras (a camera part's row, live-bench.md §7): closed reads none. */
  cameraHere: CameraPresence
}

/** The menu's camera read (P5C, spec 1.8): `any` is P5's video-input check; `answer` is the main
 *  process's answer for `bindings`, the views' own bindings asked at open. */
export interface CameraPresence {
  any: boolean
  answer: CamerasHereAnswer | null
  bindings: readonly string[]
}

export interface BenchAddSourcesDeps {
  /** This computer's video inputs; the browser's by default. */
  listCameras?: () => Promise<LocalCamera[]>
  /** Which cameras answer these bindings; the main process's bridge by default. */
  here?: (bindings: readonly string[]) => Promise<CamerasHereAnswer>
}

interface OpenToken {
  projectId: string | null
  open: boolean
}

interface Held {
  token: OpenToken
  runs: readonly RunSummary[]
  status: 'ready' | 'failed'
}

const NO_RUNS: readonly RunSummary[] = []

function useOpenRuns(
  projectId: string | null,
  open: boolean
): Pick<BenchAddSources, 'runs' | 'runsStatus'> {
  // One token per open (and per project): the read belongs to it, so a reopen reads again.
  const token = useMemo<OpenToken>(() => ({ projectId, open }), [projectId, open])
  const [held, setHeld] = useState<Held | null>(null)
  useEffect(() => {
    const project = token.projectId
    if (!token.open || project === null) return
    let live = true
    const controller = new AbortController()
    listRuns(project, undefined, controller.signal).then(
      (page) => {
        if (live) setHeld({ token, runs: page.runs, status: 'ready' })
      },
      () => {
        if (live) setHeld({ token, runs: NO_RUNS, status: 'failed' })
      }
    )
    return () => {
      live = false
      controller.abort()
    }
  }, [token])
  if (!open || projectId === null) return { runs: NO_RUNS, runsStatus: 'idle' }
  if (held?.token !== token) return { runs: NO_RUNS, runsStatus: 'loading' }
  return { runs: held.runs, runsStatus: held.status }
}

function useHeadlines(projectId: string | null): ReadonlyMap<string, string> {
  const rowsProject = useDeviceStore((state) => state.projectId)
  const devices = useDeviceStore((state) => state.devices)
  return useMemo(() => {
    if (projectId === null || rowsProject !== projectId) return new Map<string, string>()
    const named = devices.flatMap((row) =>
      row.device_ref && row.headline ? [[row.device_ref, row.headline] as const] : []
    )
    return new Map(named)
  }, [projectId, rowsProject, devices])
}

const basBrowserCameras = (): Promise<LocalCamera[]> =>
  listCameras(navigator.mediaDevices as unknown as MediaDevicesLike)

const BAS_CLOSED: CameraPresence = { any: false, answer: null, bindings: [] }
type BasWindow = { solus?: { bench?: { cameras?: { here?: unknown } } } }

/** The main process's bridge, when this window has one. */
function basBridgeHere(): BenchAddSourcesDeps['here'] {
  const cameras = (window as unknown as BasWindow).solus?.bench?.cameras
  return typeof cameras?.here === 'function' ? cameras.here.bind(cameras) : undefined
}

/** The answer read strictly (it is untrusted here too); no bridge `unsupported`, a rejected ask
 *  `unreadable`. */
async function basAsk(
  asked: readonly string[],
  here = basBridgeHere()
): Promise<CamerasHereAnswer> {
  if (here === undefined) return { ok: false, reason: 'unsupported' } as const
  try {
    return decodeCamerasHere(await here(asked), asked.length)
  } catch {
    return { ok: false, reason: 'unreadable' } as const
  }
}

/** Whether this computer lists a video input; a refused list reads none. */
async function basAny(list: () => Promise<LocalCamera[]>): Promise<boolean> {
  try {
    return (await list()).length > 0
  } catch {
    return false
  }
}

interface BasDeps {
  list: () => Promise<LocalCamera[]>
  here?: BenchAddSourcesDeps['here']
}

/** This computer's cameras, asked once per open: P5's video-input check, and which cameras answer
 *  the own bindings of the views given at open (also asked with none). */
function useOpenCameras(open: boolean, views: readonly PartView[], deps: BasDeps): CameraPresence {
  const ask = useRef({ views, deps })
  useLayoutEffect(() => {
    ask.current = { views, deps }
  })
  const token = useMemo(() => ({ open }), [open])
  const [held, setHeld] = useState<{ token: { open: boolean }; read: CameraPresence } | null>(null)
  useEffect(() => {
    if (!token.open) return
    let live = true
    const { views: given, deps: use } = ask.current
    const bindings = ownBindings(given).slice(0, CT_BINDINGS_MAX)
    void Promise.all([basAny(use.list), basAsk(bindings, use.here)]).then(([any, answer]) => {
      if (live) setHeld({ token, read: { any, answer, bindings } })
    })
    return () => {
      live = false
    }
  }, [token])
  return open && held?.token === token ? held.read : BAS_CLOSED
}

export function useBenchAddSources(
  projectId: string | null,
  open: boolean,
  views: readonly PartView[],
  deps: BenchAddSourcesDeps = {}
): BenchAddSources {
  const runs = useOpenRuns(projectId, open)
  const headlines = useHeadlines(projectId)
  const list = deps.listCameras ?? basBrowserCameras
  const cameraHere = useOpenCameras(open, views, { list, here: deps.here })
  return { views, ...runs, headlines, cameraHere }
}
