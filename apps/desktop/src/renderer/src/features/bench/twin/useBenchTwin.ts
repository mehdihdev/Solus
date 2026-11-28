/**
 * The bench's Digital twin (SOLUSDEV-330 P8, live-bench.md §6 "Digital twin"): its roots are the
 * bench's `cad` and robot items, its parts the parts on the bench. The twin is read once when
 * either changes, and again by itself only while geometry is on its way (bounded: every 5 s, at
 * most 24 times); a body with no mesh and no refusal reason is asked for once per read;
 * each ready mesh is fetched once and held in memory for the bench's life, never in a cache.
 * Nothing here calls a connector, and nothing publishes a device id: a CAD twin's bodies move from
 * the parts on the bench, whose devices the one realtime source already reads.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useStore } from 'zustand'
import { ApiError } from '../../../lib/api/envelope.types'
import type { BenchDeviceRecent } from '../../../lib/api/resources'
import { useSyncMarks } from '../../graph/sync/useSyncMarks'
import type { BenchItem, BenchPart, PartView } from '../benchScreen.types'
import { resolvePartSignals } from '../data/benchPartSignals'
import { useBenchRing, type BenchSampleRing } from '../data/benchSampleRing'
import { useBenchLayoutStore } from '../layout/benchLayoutStore'
import { useBenchDevices } from '../windows/benchWindowData'
import type { Twin, TwinBody, TwinMeshJson, TwinReason } from './twin.types'
import { fetchTwinMesh, getTwin, requestTwinMeshes } from './twinApi'
import type { TwinPartData, TwinPoint } from './twinStates'
import { useTwinPin } from './useTwinPin'

/** The bounds of spec 1.2: roots one read takes, parts it is sent, node ids one request asks. */
const MAX_ROOTS = 8
const MAX_PARTS = 64
const MESH_REQUEST_MAX = 128
const TEAM_BUSY = 'twin_mesh_team_busy'
/** A body with no mesh row is asked for; every other reason is a refusal or no geometry at all. */
const ASKABLE: ReadonlySet<TwinReason | null> = new Set([null, 'no_stored_geometry'])
/** While geometry is on its way the twin is read again this often, at most this many times for
 *  one request (two minutes); a change of the request, a reload or a remount starts a new count. */
export const TWIN_PREPARE_REREAD_MS = 5_000
export const TWIN_PREPARE_REREADS = 24

export interface TwinRequest {
  roots: string[]
  parts: string[]
}

export interface BenchTwin {
  /** The last good read (null before the first, or while the bench is empty). */
  twin: Twin | null
  /** Fetched mesh JSON by mesh id. */
  meshes: ReadonlyMap<string, TwinMeshJson>
  /** Each `cad` item's CAD node name, by its id (the picker's row, the bench label). */
  cadNames: ReadonlyMap<string, string>
  /** The last mesh request was refused for the team's queue (`TWIN_COPY.teamBusy`). */
  teamBusy: boolean
  /** Reads the twin again now (a zero written or cleared), starting a new re-read count. */
  reload: () => void
}

interface TwinRead {
  twin: Twin | null
  teamBusy: boolean
}

const NO_READ: TwinRead = { twin: null, teamBusy: false }
const NO_MESHES: ReadonlyMap<string, TwinMeshJson> = new Map()
const NO_NAMES: ReadonlyMap<string, string> = new Map()
/** The read's key while the bench's parts are unknown: an empty request reads nothing. */
const NOT_READY = JSON.stringify({ roots: [], parts: [] })

/** The roots and parts one read is sent: the `cad` and robot items, the parts, once each. */
export function twinRequest(items: readonly BenchItem[], parts: readonly BenchPart[]): TwinRequest {
  const roots = items.filter((i) => i.kind === 'cad' || i.kind === 'robot').map((i) => i.id)
  return {
    roots: [...new Set(roots)].slice(0, MAX_ROOTS),
    parts: [...new Set(parts.map((part) => part.partId))].slice(0, MAX_PARTS)
  }
}

/** The bodies whose mesh the bench asks for: no mesh row yet, and no refusal reason. */
export function missingMeshes(twin: Twin): string[] {
  return twin.bodies
    .filter((body) => body.mesh === null && ASKABLE.has(body.reason))
    .map((body) => body.cadNodeId)
    .slice(0, MESH_REQUEST_MAX)
}

/** Each ready mesh once, with the first body it is read for. */
function readyMeshes(twin: Twin): Map<string, string> {
  const found = new Map<string, string>()
  for (const { mesh, cadNodeId } of twin.bodies)
    if (mesh?.status === 'ready' && !found.has(mesh.meshId)) found.set(mesh.meshId, cadNodeId)
  return found
}

/** What one ask for the missing meshes came to: nothing asked or queued, the server queued at
 *  least one, or the team's queue refused them (a 429 `twin_mesh_team_busy`). */
type MeshAsk = 'none' | 'queued' | 'busy'

/** The last good read and what its ask came to, inside one request's effect. */
interface LastRead {
  twin: Twin | null
  ask: MeshAsk
}

const NO_LAST: LastRead = { twin: null, ask: 'none' }

/** Asks for the missing meshes and says what came of it. */
async function askMeshes(projectId: string, twin: Twin): Promise<MeshAsk> {
  const missing = missingMeshes(twin)
  if (missing.length === 0) return 'none'
  try {
    const { queued } = await requestTwinMeshes(projectId, missing)
    return queued > 0 ? 'queued' : 'none'
  } catch (error) {
    // Any other refusal leaves the outline boxes with their reason; the next read tells more.
    const busy = error instanceof ApiError && error.status === 429 && error.code === TEAM_BUSY
    return busy ? 'busy' : 'none'
  }
}

/** A body drawn `Preparing geometry`: its reason says so, or its mesh row queues with none. */
function preparing(body: TwinBody): boolean {
  if (body.mesh?.status === 'ready') return false
  return body.reason === 'preparing' || (body.reason === null && body.mesh?.status === 'queued')
}

/** Geometry is on its way: the ask was queued or the team's queue is busy, or a body prepares.
 *  A pinned twin's geometry is what its run pinned: never on its way. */
function onItsWay({ twin, ask }: LastRead): boolean {
  if (twin === null || twin.pinned) return false
  return ask !== 'none' || twin.bodies.some(preparing)
}

/** The read on a change of the roots or the parts, or on `reads` moving (a reload); a failed
 *  read keeps the last good one. While geometry is on its way it reads again by itself, every
 *  `TWIN_PREPARE_REREAD_MS`, at most `TWIN_PREPARE_REREADS` times for one request. */
function useTwinRead(projectId: string, key: string, reads: number): TwinRead {
  const [read, setRead] = useState<TwinRead>(NO_READ)
  useEffect(() => {
    const request = JSON.parse(key) as TwinRequest
    if (request.roots.length === 0 && request.parts.length === 0) return
    let live = true
    let timer: ReturnType<typeof setTimeout> | undefined
    let rereads = 0
    let last: LastRead = NO_LAST
    const again = (): void => {
      if (!live || !onItsWay(last) || rereads >= TWIN_PREPARE_REREADS) return
      timer = setTimeout(() => {
        rereads += 1
        readOnce()
      }, TWIN_PREPARE_REREAD_MS)
    }
    const readOnce = (): void => {
      getTwin(projectId, request.roots, request.parts).then(async (twin) => {
        if (!live) return
        useBenchLayoutStore.getState().noteTwin(twin.roots.length > 0 ? Date.now() : null)
        // A re-read keeps the team's line until its own ask answers (no flicker).
        const shown = rereads > 0 && last.ask === 'busy'
        setRead({ twin, teamBusy: shown })
        const ask = await askMeshes(projectId, twin)
        const busy = ask === 'busy'
        if (live && busy !== shown) setRead({ twin, teamBusy: busy })
        last = { twin, ask }
        again()
      }, again)
    }
    readOnce()
    return () => {
      live = false
      clearTimeout(timer)
    }
  }, [projectId, key, reads])
  return read
}

/** Each ready mesh fetched once for the hook's life; a failed fetch leaves its body a box. A
 *  pinned twin's meshes are read through its run (`runId`), the live twin's with none. */
export function useTwinMeshes(
  projectId: string,
  twin: Twin | null,
  runId: string | null = null
): ReadonlyMap<string, TwinMeshJson> {
  const [meshes, setMeshes] = useState(NO_MESHES)
  const asked = useRef(new Set<string>())
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])
  useEffect(() => {
    if (twin === null) return
    for (const [meshId, nodeId] of readyMeshes(twin)) {
      if (asked.current.has(meshId)) continue
      asked.current.add(meshId)
      fetchTwinMesh(projectId, meshId, nodeId, runId).then(
        (mesh) => {
          if (mounted.current) setMeshes((held) => new Map([...held, [meshId, mesh]]))
        },
        () => undefined
      )
    }
  }, [projectId, twin, runId])
  return meshes
}

/** The newest point of each of a part's signals (and their commands), from one ring. */
function partData(
  view: PartView,
  devices: readonly BenchDeviceRecent[],
  ring: BenchSampleRing
): TwinPartData {
  const points = new Map<string, TwinPoint>()
  const read = (deviceId: string, name: string): void => {
    const series = ring.series(deviceId, name)
    const last = series?.points.at(-1)
    if (last) points.set(name, { t: last.t, v: last.v, unit: series?.unit ?? null })
  }
  for (const { deviceId, signal, commanded } of resolvePartSignals(view, devices, ring.signals)) {
    if (deviceId === null) continue
    read(deviceId, signal)
    if (commanded !== null) read(deviceId, commanded)
  }
  return { points }
}

/** The bench's parts as the twin reads them, from the nearest ring, again each time it moves. */
export function useTwinParts(parts: readonly BenchPart[]): ReadonlyMap<string, TwinPartData> {
  const { ring } = useBenchRing()
  const devices = useBenchDevices()
  useStore(ring.useVersion, (state) => state.version)
  return new Map(parts.map((part) => [part.partId, partData(part.view, devices, ring)]))
}

/** Any body's CAD node in a marked unit (the sync marks, P8-34): the window's `Source changed`
 *  badge. Read once, again on `graph.changed`, never polled; a null project (a replay) reads none. */
export function useTwinSourceChanged(projectId: string | null, twin: Twin): boolean {
  const marked = useSyncMarks(projectId)
  return marked.size > 0 && twin.bodies.some((body) => marked.has(body.cadNodeId))
}

export function useBenchTwin(
  projectId: string,
  items: readonly BenchItem[],
  parts: readonly BenchPart[],
  /** False while the parts on the bench are not known yet: one read, sent everything at once. */
  ready = true
): BenchTwin {
  const request = twinRequest(items, parts)
  const empty = request.roots.length === 0 && request.parts.length === 0
  const [reads, setReads] = useState(0)
  const reload = useCallback(() => setReads((n) => n + 1), [])
  const read = useTwinRead(projectId, ready ? JSON.stringify(request) : NOT_READY, reads)
  const twin = empty ? null : read.twin
  useTwinPin(projectId, request.roots, request.parts, (twin?.roots.length ?? 0) > 0)
  const meshes = useTwinMeshes(projectId, twin)
  const cadNames = useMemo(
    () =>
      twin === null
        ? NO_NAMES
        : new Map(twin.roots.filter((r) => r.kind === 'cad').map((r) => [r.id, r.name])),
    [twin]
  )
  return { twin, meshes, cadNames, teamBusy: !empty && read.teamBusy, reload }
}
