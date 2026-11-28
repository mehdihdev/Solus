// SOLUSDEV-330 P5C (spec 1.4; live-bench.md §6 "The part's own camera"): the camera host's
// ties. While the page is shown and a part has a `uvc:` binding, it asks the main process
// (default: the preload's bridge) and lists Chromium's cameras on the first render, a changed
// binding list, Look again and a device change (once more `CT_SETTLE_MS` later). An answer
// applies only to the list it was asked for. Off the page nothing reads; the last ties hold.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { BenchPart } from '../benchScreen.types'
import { listCameras, type LocalCamera, type MediaDevicesLike } from './cameraSource'
import {
  CT_SETTLE_MS,
  decodeCamerasHere,
  okBindings,
  partBinding,
  tieParts,
  type CameraTie,
  type CamerasHereAnswer,
  type PartBinding
} from './cameraTie'

/** Defaults: the preload's bridge, `listCameras(navigator.mediaDevices)`, its devicechange. */
export interface CameraTieDeps {
  here?: (bindings: readonly string[], fresh?: boolean) => Promise<CamerasHereAnswer>
  listCameras?: () => Promise<LocalCamera[]>
  onDeviceChange?: (listener: () => void) => () => void
}

export interface CameraTies {
  ties: ReadonlyMap<string, CameraTie>
  again: () => void
}

type CthHeld = { binding: string; tie: CameraTie } // a part's last tie and its binding
type CthHeldMap = ReadonlyMap<string, CthHeld>
type CthRead = { answer: CamerasHereAnswer; devices: readonly LocalCamera[] }
interface CthLive {
  parts: readonly BenchPart[]
  asked: readonly string[]
  key: string // the asked list, as text
  active: boolean
  deps: CameraTieDeps
}
type CthWindow = { solus?: { bench?: { cameras?: { here?: unknown } } } }
const CTH_UNSUPPORTED: CamerasHereAnswer = { ok: false, reason: 'unsupported' }
const CTH_UNREADABLE: CamerasHereAnswer = { ok: false, reason: 'unreadable' }

/** The preload's bridge, when this window has one. */
function cthBridgeHere(): CameraTieDeps['here'] {
  const cameras = (window as unknown as CthWindow).solus?.bench?.cameras
  return typeof cameras?.here === 'function' ? cameras.here.bind(cameras) : undefined
}

/** The answer read strictly; no bridge is `unsupported`, a rejected ask `unreadable`. */
async function cthAsk({ deps, asked }: CthLive, fresh: boolean): Promise<CamerasHereAnswer> {
  const here = deps.here ?? cthBridgeHere()
  if (here === undefined) return CTH_UNSUPPORTED
  try {
    return decodeCamerasHere(await here(asked, fresh), asked.length)
  } catch {
    return CTH_UNREADABLE
  }
}

async function cthList(deps: CameraTieDeps): Promise<readonly LocalCamera[]> {
  try {
    if (deps.listCameras !== undefined) return await deps.listCameras()
    const media = (navigator as unknown as { mediaDevices?: MediaDevicesLike }).mediaDevices
    return media === undefined ? [] : await listCameras(media)
  } catch {
    return []
  }
}

/** The browser's camera list changed (`devicechange`); a no-op where there is no such event. */
export function cthOnDeviceChange(listener: () => void): () => void {
  const media = (navigator as unknown as { mediaDevices?: Partial<EventTarget> }).mediaDevices
  const { addEventListener: add, removeEventListener: remove } = media ?? {}
  if (typeof add !== 'function' || typeof remove !== 'function') return () => undefined
  add.call(media, 'devicechange', listener)
  return () => remove.call(media, 'devicechange', listener)
}

const cthBindings = (parts: readonly BenchPart[]): PartBinding[] =>
  parts.map((part) => partBinding(part.view))

/** The part's held tie when it was read for the binding the part has now. */
function cthKept(held: CthHeldMap, partId: string, binding: PartBinding): CthHeld | undefined {
  const last = held.get(partId)
  return binding.kind === 'ok' && last?.binding === binding.binding ? last : undefined
}

/** The ties a read gives the parts with a binding; a failed read keeps each one's last tie. */
function cthHeldFrom(parts: readonly BenchPart[], read: CthRead, previous: CthHeldMap): CthHeldMap {
  const bindings = cthBindings(parts)
  const ties = tieParts(bindings, read.answer, read.devices)
  const failed = !read.answer.ok && read.answer.reason === 'unreadable'
  return new Map(
    parts.flatMap((part, k): [string, CthHeld][] => {
      const binding = bindings[k]
      if (binding.kind !== 'ok') return []
      const last = failed ? cthKept(previous, part.partId, binding) : undefined
      return [[part.partId, last ?? { binding: binding.binding, tie: ties[k] }]]
    })
  )
}

/** The held ties of the parts still given (the same map when none left). */
function cthPrune(held: CthHeldMap, parts: readonly BenchPart[]): CthHeldMap {
  const ids = new Set(parts.map((part) => part.partId))
  if ([...held.keys()].every((id) => ids.has(id))) return held
  return new Map([...held].filter(([id]) => ids.has(id)))
}

/** A part looking for its camera shows its held tie while that was read for its binding. */
function cthTies(parts: readonly BenchPart[], held: CthHeldMap): ReadonlyMap<string, CameraTie> {
  const bindings = cthBindings(parts)
  const base = tieParts(bindings, null, null)
  const tieOf = (k: number): CameraTie =>
    base[k].kind === 'looking'
      ? (cthKept(held, parts[k].partId, bindings[k])?.tie ?? base[k])
      : base[k]
  return new Map(parts.map((part, k) => [part.partId, tieOf(k)]))
}

/** One read at a time; triggers during one queue one more (fresh if any was); see the header. */
class CthReader {
  private alive = true
  private inFlight = false
  private pending: boolean | null = null
  constructor(
    private readonly live: { readonly current: CthLive },
    private readonly setHeld: (update: (previous: CthHeldMap) => CthHeldMap) => void
  ) {}
  /** Mounted (again): its answers land. */
  wake(): void {
    this.alive = true
  }
  /** Unmounted, or between two runs of its effect: an answer in flight is dropped. */
  sleep(): void {
    this.alive = false
  }
  request(fresh: boolean): void {
    if (!this.alive || !this.live.current.active) return
    if (this.inFlight) this.pending = this.pending === true || fresh
    else void this.read(fresh)
  }
  private async read(fresh: boolean): Promise<void> {
    this.inFlight = true
    const asked = this.live.current
    const [answer, devices] = await Promise.all([cthAsk(asked, fresh), cthList(asked.deps)])
    this.inFlight = false
    const now = this.live.current
    if (this.alive && now.active && now.key === asked.key)
      this.setHeld((previous) => cthHeldFrom(now.parts, { answer, devices }, previous))
    const next = this.pending
    this.pending = null
    if (next !== null) this.request(next)
  }
}

export function useCameraTies(
  parts: readonly BenchPart[],
  shown: boolean,
  deps: CameraTieDeps = {}
): CameraTies {
  const asked = okBindings(cthBindings(parts))
  const askedKey = JSON.stringify(asked)
  const active = shown && asked.length > 0
  const [held, setHeld] = useState<CthHeldMap>(() => new Map())
  const pruned = cthPrune(held, parts)
  if (pruned !== held) setHeld(pruned)
  const live = useRef<CthLive>({ parts, asked, key: askedKey, active, deps })
  // The latest, for the reader: written after the commit (never during render), before the
  // effects below that read it in the same commit.
  useEffect(() => {
    live.current = { parts, asked, key: askedKey, active, deps }
  })
  const [reader] = useState(() => new CthReader(live, setHeld))
  useEffect(() => {
    reader.wake()
    if (active) reader.request(false)
    return () => {
      reader.sleep() // woken again at once unless the hook unmounted
    }
  }, [reader, askedKey, active])
  useEffect(() => {
    if (!active) return undefined
    let settle: ReturnType<typeof setTimeout> | undefined
    const changed = (): void => {
      reader.request(true)
      clearTimeout(settle)
      settle = setTimeout(() => reader.request(true), CT_SETTLE_MS)
    }
    const stop = (live.current.deps.onDeviceChange ?? cthOnDeviceChange)(changed)
    return () => {
      stop()
      clearTimeout(settle)
    }
  }, [reader, active])
  const again = useCallback(() => reader.request(true), [reader])
  const ties = useMemo(() => cthTies(parts, pruned), [parts, pruned])
  return useMemo(() => ({ ties, again }), [ties, again])
}
