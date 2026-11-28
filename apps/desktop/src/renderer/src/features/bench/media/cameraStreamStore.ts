// SOLUSDEV-330 P5 (live-bench.md §6, "Camera"; review ruling D1.1): each camera part's live
// capture, as the camera host publishes it. The capture does not live in a window: the host runs
// it per part, keyed by the part id, and a window (or a Cameras tile) reads its part's entry,
// draws its stream and calls its actions. An entry leaves when its runner unmounts. Memory only.
import { create } from 'zustand'
import type { CameraPick } from './cameraPicks'
import type { CameraTie } from './cameraTie'
import type { CameraStreamState } from './useCameraStream'

export interface CameraStreamEntry {
  stream: CameraStreamState
  /** The person's camera for the part, or null: the window shows the pick prompt. */
  pick: CameraPick | null
  choose: (pick: CameraPick) => void
  forget: () => void
  /** The session the runner streams on, null for none (round 1, R2 ruling 1): the keep rule
   *  reads it when the feed names none (a stale list, or one not read yet after a return). */
  sessionId?: string | null
  /** Its stream has said `record on` (round 2, R4 ruling 2): set by the runner from the stream,
   *  false again on a new stream. The away watch seeds a kept camera with it, so a `record off`
   *  heard while the page was shown counts. Absent reads as false. */
  heardRecordOn?: boolean
  /** P5C: the part's own camera (spec 1.4); absent reads `untied` (P5's pick). */
  tie?: CameraTie
  /** Look again: a fresh read of the camera list. */
  again?: () => void
  /** The device the runner opens, null for none. */
  deviceId?: string | null
  /** The devices other parts hold (`takenDevices`): a pick of one is not offered. */
  taken?: readonly string[]
}

export interface CameraStreamStoreState {
  /** Part id to its capture. */
  entries: Readonly<Record<string, CameraStreamEntry>>
  publish: (partId: string, entry: CameraStreamEntry) => void
  remove: (partId: string) => void
}

export const selectCameraStream = (
  state: Pick<CameraStreamStoreState, 'entries'>,
  partId: string
): CameraStreamEntry | null => state.entries[partId] ?? null

function cssSameStream(a: CameraStreamState, b: CameraStreamState): boolean {
  const keys = Object.keys(a) as (keyof CameraStreamState)[]
  return keys.length === Object.keys(b).length && keys.every((key) => a[key] === b[key])
}

const cssSamePick = (a: CameraPick | null, b: CameraPick | null): boolean =>
  a === b || (a !== null && b !== null && a.deviceId === b.deviceId && a.label === b.label)

const cssSameList = (a: unknown, b: unknown): boolean =>
  a === b ||
  (Array.isArray(a) && Array.isArray(b) && a.length === b.length && a.every((x, i) => x === b[i]))

const CSS_UNTIED: CameraTie = { kind: 'untied' }

/** Kind and every field; lists element by element. */
function cssSameTie(a: CameraTie = CSS_UNTIED, b: CameraTie = CSS_UNTIED): boolean {
  const left: Record<string, unknown> = a
  const right: Record<string, unknown> = b
  const keys = Object.keys(left)
  return (
    keys.length === Object.keys(right).length &&
    keys.every((key) => cssSameList(left[key], right[key]))
  )
}

const cssSameTieFields = (a: CameraStreamEntry, b: CameraStreamEntry): boolean =>
  a.again === b.again &&
  a.deviceId === b.deviceId &&
  cssSameList(a.taken, b.taken) &&
  cssSameTie(a.tie, b.tie)

/** True when publishing `next` would change nothing a window reads. */
function cssSame(previous: CameraStreamEntry | undefined, next: CameraStreamEntry): boolean {
  if (previous === undefined) return false
  const sameActions = previous.choose === next.choose && previous.forget === next.forget
  return (
    sameActions &&
    previous.sessionId === next.sessionId &&
    previous.heardRecordOn === next.heardRecordOn &&
    cssSamePick(previous.pick, next.pick) &&
    cssSameStream(previous.stream, next.stream) &&
    cssSameTieFields(previous, next)
  )
}

export const useCameraStreamStore = create<CameraStreamStoreState>()((set) => ({
  entries: {},
  publish: (partId, entry) =>
    set((state) =>
      cssSame(state.entries[partId], entry)
        ? state
        : { entries: { ...state.entries, [partId]: entry } }
    ),
  remove: (partId) =>
    set((state) => {
      if (!(partId in state.entries)) return state
      return {
        entries: Object.fromEntries(Object.entries(state.entries).filter(([id]) => id !== partId))
      }
    })
}))
