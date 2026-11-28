import { createContext, useContext, useEffect, useRef, useState } from 'react'
import { apiBaseUrl } from '../../lib/api/client'
import { ApiError } from '../../lib/api/envelope.types'
import {
  getBenchDeviceRecent,
  type BenchDeviceRecent,
  type BenchSession
} from '../../lib/api/resources'
import { useAuthStore } from '../../store/authStore'
import {
  useWorkspaceSessionGeneration,
  workspaceSessionGeneration
} from '../graph/workspaceSession'
import type { ObserverEventOut } from '../../widgets/livebench/telemetry'
import { connectBenchStream } from './benchStream'
import { benchSampleRing } from './data/benchSampleRing'
import { getSignalAnomalies } from './signalAnomalies'

/** The REST fallback (live-bench.md Appendix B): its pace, its backoff ceiling, its batch. */
const FALLBACK_MS = 2500
const FALLBACK_MAX_MS = 30_000
const FALLBACK_BATCH = 16
const FALLBACK_LIMIT = 512
/** The fallback group of the devices that stream with no session (a session id is never empty). */
const EXTRA_GROUP = ''

export interface BenchRealtimeData {
  project: string | null
  ready: boolean
  blocked: boolean
  clock: number
  devices: BenchDeviceRecent[]
  receivedAt: number
  focusId?: string
  focused: BenchDeviceRecent[] | null
  events: ObserverEventOut[]
  eventsFailed: boolean
}
export interface BenchRealtimeOptions {
  /** Devices that stream with no session: the REST fallback reads them too. */
  extraDeviceIds?: readonly string[]
  /** Read the anomaly events (`events`, `eventsFailed`); off by default: the bench reads none. */
  events?: boolean
}
export const BenchRealtimeContext = createContext<BenchRealtimeData | null>(null)
export function useBenchRealtimeData(project: string): BenchRealtimeData | null {
  const value = useContext(BenchRealtimeContext)
  return value?.project === project ? value : null
}
interface Snapshot {
  blocked?: boolean
  devices: BenchDeviceRecent[]
  at: number
  ready: boolean
}
type Snapshots = Record<string, Snapshot>
/** A fallback group: a session id (or `EXTRA_GROUP`) and the device ids read for it. */
type FallbackGroup = readonly [key: string, deviceIds: string[]]

/** The only producer of live bench data: the sockets, the ring and the REST fallback. */
export function useBenchRealtime(
  project: string | null,
  sessions: BenchSession[] | null,
  focusId?: string,
  options: BenchRealtimeOptions = {}
): BenchRealtimeData {
  const generation = useWorkspaceSessionGeneration()
  const clock = useClock()
  const token = useAuthStore((state) => state.accessToken)
  const identity = useAuthStore((state) => `${state.status}:${state.user?.email ?? ''}`)
  const sessionKey = openSessionKey(sessions)
  const scope = JSON.stringify([project, identity, generation, token, sessionKey])
  // The ring's scope is its own: no token and no session list, so a token refresh and a session
  // starting or ending keep every series and every `lastArrival`.
  const ringScope = JSON.stringify([project, identity, generation])
  useRingScope(ringScope)
  const snapshots = useSessionSnapshots({
    project,
    token,
    sessionKey,
    scope,
    ringScope,
    generation
  })
  const groups = fallbackGroups(sessions, snapshots, options.extraDeviceIds ?? [])
  const fallback = useRecentFallback({ project, scope, ringScope, generation, groups })
  const ready = sessionKey !== '' && sessionKey.split('\n').every((id) => snapshots[id]?.ready)
  const devices = withFallbackRows(snapshots, fallback)
  const receivedAt = Math.max(0, ...Object.values(snapshots).map((s) => s.at))
  const signature = JSON.stringify(devices.map((d) => [d.device_id, d.resolved_entity_id]).sort())
  const allowed = useFocusedDevices(project, scope, signature, focusId, generation)
  const evidence = useRealtimeEvidence(project, scope, ready && options.events === true, generation)
  return {
    project,
    ready: ready && (!focusId || allowed !== null),
    blocked: Object.values(snapshots).some((s) => s.blocked),
    clock: Math.max(clock, receivedAt),
    devices,
    receivedAt,
    focusId,
    focused: focusedDevices(devices, focusId, allowed),
    ...evidence
  }
}
function useClock(): number {
  const [clock, setClock] = useState(Date.now)
  useEffect(() => {
    const timer = setInterval(() => setClock(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [])
  return clock
}
function openSessionKey(sessions: readonly BenchSession[] | null): string {
  return [...new Set((sessions ?? []).filter((s) => s.status !== 'ended').map((s) => s.id))]
    .sort()
    .join('\n')
}
/** The ring holds one project's samples: a frame-less ingest only applies its scope rule. */
function useRingScope(ringScope: string): void {
  useEffect(() => {
    benchSampleRing.ingest(ringScope, [], Date.now())
  }, [ringScope])
}
function latestDevices(snapshots: Snapshots): BenchDeviceRecent[] {
  const byDevice = new Map<string, BenchDeviceRecent>()
  Object.values(snapshots)
    .sort((a, b) => a.at - b.at)
    .forEach((snapshot) =>
      snapshot.devices.forEach((device) => byDevice.set(device.device_id, device))
    )
  return [...byDevice.values()]
}
/** One row per device: a ready socket's row wins. A row a dropped socket retained yields to the
 * fallback's row of that device; when that row lost the resolution, it keeps the retained one. */
function withFallbackRows(
  snapshots: Snapshots,
  fallback: readonly BenchDeviceRecent[]
): BenchDeviceRecent[] {
  const read = new Map(fallback.map((device) => [device.device_id, device]))
  const readyIds = new Set(
    Object.values(snapshots)
      .filter((snapshot) => snapshot.ready)
      .flatMap((snapshot) => snapshot.devices.map((device) => device.device_id))
  )
  const socketRows = latestDevices(snapshots).map((device) => {
    const row = read.get(device.device_id)
    if (readyIds.has(device.device_id) || !row) return device
    return row.resolved_entity_id === null && device.resolved_entity_id !== null
      ? { ...row, resolved_entity_id: device.resolved_entity_id }
      : row
  })
  const socketIds = new Set(socketRows.map((device) => device.device_id))
  return [...socketRows, ...[...read.values()].filter((device) => !socketIds.has(device.device_id))]
}
function focusedDevices(
  devices: BenchDeviceRecent[],
  focusId: string | undefined,
  allowed: string[] | null
): BenchDeviceRecent[] | null {
  if (!focusId) return devices
  return allowed === null ? null : devices.filter((d) => allowed.includes(d.device_id))
}
interface StreamScope {
  project: string | null
  token: string | null
  sessionKey: string
  scope: string
  ringScope: string
  generation: number
}
/** One socket per open session; every frame is also handed to the ring. */
function useSessionSnapshots(stream: StreamScope): Snapshots {
  const { project, token, sessionKey, scope, ringScope, generation } = stream
  const [state, setState] = useState<{ scope: string; snapshots: Snapshots } | null>(null)
  useEffect(() => {
    if (!project || !token || !sessionKey) return
    let active = true
    const current = (): boolean =>
      active &&
      workspaceSessionGeneration() === generation &&
      useAuthStore.getState().accessToken === token
    const put = (session: string, next: (previous: Snapshot | undefined) => Snapshot): void =>
      setState((previous) => {
        const known = previous?.scope === scope ? previous.snapshots : {}
        return { scope, snapshots: { ...known, [session]: next(known[session]) } }
      })
    const stops = sessionKey.split('\n').map((session) =>
      connectBenchStream({
        baseUrl: apiBaseUrl,
        project,
        session,
        token,
        receive: (devices) => {
          if (!current()) return
          benchSampleRing.ingest(ringScope, devices, Date.now())
          put(session, () => ({ devices, at: Date.now(), ready: true }))
        },
        unavailable: (blocked = false) => {
          if (!current()) return
          put(session, (previous) => ({
            ...retainedSnapshot(blocked, previous),
            ready: false,
            blocked
          }))
        }
      })
    )
    return () => {
      active = false
      stops.forEach((stop) => stop())
    }
  }, [project, token, sessionKey, scope, ringScope, generation])
  return state?.scope === scope ? state.snapshots : {}
}
/** What the fallback reads: each open session whose socket is neither ready nor blocked, then
 * the extra devices no open session holds. A group with no device is left out. */
function fallbackGroups(
  sessions: readonly BenchSession[] | null,
  snapshots: Snapshots,
  extraDeviceIds: readonly string[]
): FallbackGroup[] {
  const open = [...new Map((sessions ?? []).map((s) => [s.id, s])).values()].filter(
    (session) => session.status !== 'ended'
  )
  const idsOf = (session: BenchSession): string[] => [...new Set(session.device_ids ?? [])].sort()
  const held = new Set(open.flatMap(idsOf))
  const waiting = open.filter(
    (session) => !snapshots[session.id]?.ready && !snapshots[session.id]?.blocked
  )
  const loose = [...new Set(extraDeviceIds)].filter((id) => !held.has(id)).sort()
  const groups: FallbackGroup[] = [
    ...waiting.map((session): FallbackGroup => [session.id, idsOf(session)]),
    [EXTRA_GROUP, loose]
  ]
  return groups.filter(([, ids]) => ids.length > 0)
}
interface FallbackRun {
  /** Groups a 401 or 403 stopped: not read again in this scope. */
  stopped: Set<string>
  current: () => boolean
  receive: (devices: BenchDeviceRecent[]) => void
  /** The rows a group's reads gave this cycle (none for a refused group). */
  keep: (key: string, devices: readonly BenchDeviceRecent[]) => void
}
const isRefusal = (error: unknown): boolean =>
  error instanceof ApiError && (error.status === 401 || error.status === 403)
async function readGroup(
  project: string,
  [key, ids]: FallbackGroup,
  run: FallbackRun
): Promise<void> {
  const rows: BenchDeviceRecent[] = []
  for (let offset = 0; offset < ids.length; offset += FALLBACK_BATCH) {
    const batch = ids.slice(offset, offset + FALLBACK_BATCH)
    const devices = await getBenchDeviceRecent(project, batch, { limit: FALLBACK_LIMIT })
    if (!run.current()) return
    run.receive(devices)
    rows.push(...devices)
  }
  run.keep(key, rows)
}
/** One cycle, a group at a time. False when a read failed for any reason but a refusal. */
async function readGroups(
  project: string,
  groups: readonly FallbackGroup[],
  run: FallbackRun
): Promise<boolean> {
  let ok = true
  for (const group of groups) {
    const [key] = group
    if (run.stopped.has(key)) continue
    try {
      await readGroup(project, group, run)
    } catch (error) {
      if (!isRefusal(error)) ok = false
      else if (run.current()) {
        run.stopped.add(key)
        run.keep(key, [])
      }
    }
    if (!run.current()) return ok
  }
  return ok
}
interface FallbackScope {
  project: string | null
  scope: string
  ringScope: string
  generation: number
  groups: readonly FallbackGroup[]
}
/** The latest rows each fallback group read, in one scope. */
interface FallbackRows {
  scope: string
  rows: Readonly<Record<string, readonly BenchDeviceRecent[]>>
}
/** The rows of the groups still read in this scope, each limited to its group's device ids. */
function heldRows(
  held: FallbackRows | null,
  scope: string,
  groups: readonly FallbackGroup[]
): BenchDeviceRecent[] {
  if (held?.scope !== scope) return []
  return groups.flatMap(([key, ids]) =>
    (held.rows[key] ?? []).filter((device) => ids.includes(device.device_id))
  )
}
/** The held rows without those of the groups that left the plan (the same object when none did). */
function withoutLeftGroups(
  held: FallbackRows | null,
  inPlan: ReadonlySet<string>
): FallbackRows | null {
  if (!held) return held
  const kept = Object.entries(held.rows).filter(([key]) => inPlan.has(key))
  if (kept.length === Object.keys(held.rows).length) return held
  return { scope: held.scope, rows: Object.fromEntries(kept) }
}
/** The batched REST fallback: one cycle at a time, every 2.5 s from the start of the last cycle,
 * into the ring. A failure doubles the wait up to 30 s and a success resets it; a refusal stops
 * its group until the scope changes. Returns the rows the groups still read gave last. */
function useRecentFallback({
  project,
  scope,
  ringScope,
  generation,
  groups
}: FallbackScope): BenchDeviceRecent[] {
  const plan = useRef(groups)
  useEffect(() => {
    plan.current = groups
  })
  const memory = useRef({ scope, stopped: new Set<string>(), wait: FALLBACK_MS, busy: false })
  const [held, setHeld] = useState<FallbackRows | null>(null)
  const active = project !== null && groups.length > 0
  // A group that leaves the plan (its socket came up) loses what it read, so it never comes back.
  const planKeys = JSON.stringify(groups.map(([key]) => key))
  const [seenKeys, setSeenKeys] = useState(planKeys)
  if (seenKeys !== planKeys) {
    setSeenKeys(planKeys)
    setHeld(withoutLeftGroups(held, new Set(groups.map(([key]) => key))))
  }
  useEffect(() => {
    if (!project || !active) return
    if (memory.current.scope !== scope)
      memory.current = { scope, stopped: new Set(), wait: FALLBACK_MS, busy: false }
    const state = memory.current
    let live = true
    let timer: ReturnType<typeof setTimeout> | undefined
    const current = (): boolean => live && workspaceSessionGeneration() === generation
    const receive = (devices: BenchDeviceRecent[]): void =>
      benchSampleRing.ingest(ringScope, devices, Date.now())
    const keep = (key: string, devices: readonly BenchDeviceRecent[]): void => {
      if (!plan.current.some(([planned]) => planned === key)) return
      setHeld((previous) => {
        const known = previous?.scope === scope ? previous.rows : {}
        return { scope, rows: { ...known, [key]: devices } }
      })
    }
    const cycle = async (): Promise<void> => {
      const startedAt = Date.now()
      if (!state.busy) {
        state.busy = true
        const run = { stopped: state.stopped, current, receive, keep }
        const ok = await readGroups(project, plan.current, run).finally(() => {
          state.busy = false
        })
        state.wait = ok ? FALLBACK_MS : Math.min(state.wait * 2, FALLBACK_MAX_MS)
      }
      // Paced from the cycle's start, so a series fed only here arrives every 2.5 s.
      const wait = Math.max(0, startedAt + state.wait - Date.now())
      if (current()) timer = setTimeout(() => void cycle(), wait)
    }
    void cycle()
    return () => {
      live = false
      clearTimeout(timer)
    }
  }, [project, active, scope, ringScope, generation])
  return heldRows(held, scope, groups)
}
function useFocusedDevices(
  project: string | null,
  scope: string,
  signature: string,
  focusId: string | undefined,
  generation: number
): string[] | null {
  const key = JSON.stringify([scope, signature, focusId])
  const [state, setState] = useState<{ key: string; ids: string[] } | null>(null)
  useEffect(() => {
    if (!project || !focusId) return
    let active = true
    const ids = (JSON.parse(signature) as [string, string | null][]).map(([id]) => id)
    const load = async (): Promise<void> => {
      try {
        const authorized: string[] = []
        for (let offset = 0; offset < ids.length; offset += 16) {
          const rows = await getBenchDeviceRecent(project, ids.slice(offset, offset + 16), {
            focusEntityId: focusId,
            limit: 1
          })
          if (!active || generation !== workspaceSessionGeneration()) return
          authorized.push(...rows.map((d) => d.device_id))
        }
        if (active && generation === workspaceSessionGeneration())
          setState({ key, ids: authorized })
      } catch {
        /* Fail closed until a new focus or topology projection succeeds. */
      }
    }
    void load()
    return () => {
      active = false
    }
  }, [project, key, signature, focusId, generation])
  return state?.key === key ? state.ids : null
}
function useRealtimeEvidence(
  project: string | null,
  scope: string,
  ready: boolean,
  generation: number
): { events: ObserverEventOut[]; eventsFailed: boolean } {
  const [state, setState] = useState<{ scope: string; events: ObserverEventOut[] | null } | null>(
    null
  )
  useEffect(() => {
    if (!project || !ready) return
    let active = true,
      busy = false
    const poll = async (): Promise<void> => {
      if (busy) return
      busy = true
      const events = await getSignalAnomalies(project).catch(() => null)
      if (active && generation === workspaceSessionGeneration()) setState({ scope, events })
      busy = false
    }
    void poll()
    const timer = setInterval(() => void poll(), 5000)
    return () => {
      active = false
      clearInterval(timer)
    }
  }, [project, ready, scope, generation])
  return {
    events: state?.scope === scope ? (state.events ?? []) : [],
    eventsFailed: state?.scope !== scope || state.events === null
  }
}

function retainedSnapshot(
  blocked: boolean,
  previous: Snapshot | undefined
): Pick<Snapshot, 'devices' | 'at'> {
  return { devices: blocked ? [] : (previous?.devices ?? []), at: previous?.at ?? 0 }
}
