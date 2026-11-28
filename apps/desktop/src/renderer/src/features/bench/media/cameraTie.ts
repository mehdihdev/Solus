// SOLUSDEV-330 P5C (spec 1.3, 1.4; live-bench.md §6 "The part's own camera"): which of this
// computer's cameras is a camera part's own. The main process says which cameras answer the
// bindings the renderer holds (label and port, never a serial); Chromium's device list gives
// the device ids. A serial tie opens with nobody choosing; a port tie names a USB port, so it
// opens only once the person confirms it (P5's remembered pick); every doubt asks the person.
// Pure functions: no camera is opened and no bridge is called here.
import type { PartView } from '../benchScreen.types'
import type { CameraPick } from './cameraPicks'
import type { LocalCamera } from './cameraSource'
import type { CameraStreamEntry } from './cameraStreamStore'

export const CT_KEY_PREFIX = 'uvc:'
export const CT_PORT_PREFIX = 'port-'
export const CT_BINDING = /^[^/\s\p{C}]{1,128}$/u
export const CT_PORT = /^\d{1,3}-\d{1,3}(?:\.\d{1,3}){0,6}$/
export const CT_BINDINGS_MAX = 32
export const CT_CAMERAS_MAX = 16
export const CT_LABEL_MAX = 160
export const CT_SETTLE_MS = 750

export type CamerasHereAnswer = Awaited<ReturnType<Window['solus']['bench']['cameras']['here']>>
type CtCamera = Extract<CamerasHereAnswer, { ok: true }>['cameras'][number]
export type PartBinding = { kind: 'none' } | { kind: 'bad' } | { kind: 'ok'; binding: string }
export type CameraTie =
  | { kind: 'untied' } // no uvc: key of its own: P5's pick
  | { kind: 'looking' } // before the first answer for the current bindings
  | { kind: 'unknown' } // this computer gives no ports (answer not ok)
  | { kind: 'cannotTell' }
  | { kind: 'here'; deviceId: string; label: string; port: string } // by serial
  | { kind: 'atPort'; deviceId: string; label: string; port: string } // by port: confirmed once
  | { kind: 'absent'; port: string | null }
  | { kind: 'twins'; port: string; options: readonly string[] }
  | { kind: 'shared'; options: readonly string[] }

const UNTIED: CameraTie = { kind: 'untied' }
const LOOKING: CameraTie = { kind: 'looking' }
const UNKNOWN: CameraTie = { kind: 'unknown' }
const CANNOT_TELL: CameraTie = { kind: 'cannotTell' }
const UNREADABLE: CamerasHereAnswer = { ok: false, reason: 'unreadable' }
const CT_REASONS: ReadonlySet<unknown> = new Set(['unsupported', 'refused', 'unreadable'])

/** Only the part's own key binds (`device_keys[0]`, the server lists it first); an alias a
 *  recording wrote after it never does. */
export function partBinding(view: Pick<PartView, 'device_keys'>): PartBinding {
  // a view kept by the shell may carry no key list: untied, never a crash in the camera host
  const keys: unknown = view.device_keys
  const key: unknown = Array.isArray(keys) ? keys[0] : undefined
  if (typeof key !== 'string' || !key.startsWith(CT_KEY_PREFIX)) return { kind: 'none' }
  const binding = key.slice(CT_KEY_PREFIX.length)
  return CT_BINDING.test(binding) ? { kind: 'ok', binding } : { kind: 'bad' }
}

/** A key that names a ROS topic or a device path (P6's device ids, a robot computer's
 *  `/dev/video<N>`): never a camera of this computer, which is keyed `uvc:` or `usb:`. */
const CT_ROBOT_KEY = '/'

/** A camera part its robot streams (P10, a robot computer's topic or device): its own key
 *  (`device_keys[0]`, as `partBinding` reads it) names a topic or a device path and no key is
 *  this computer's `uvc:` binding. An alias written after the own key (an import,
 *  `bench.map_channel`) never makes a local camera its robot's. Such a part is no camera of this
 *  computer: its words are its part view's status and it starts with its robot's session
 *  (live-bench.md §6 Camera, "Live from a robot computer"). Any other part stays this computer's. */
export function robotStreamedCamera(view: Pick<PartView, 'device_keys'>): boolean {
  const keys: unknown = view.device_keys
  if (!Array.isArray(keys)) return false
  const own: unknown = keys[0]
  if (typeof own !== 'string' || !own.startsWith(CT_ROBOT_KEY)) return false
  return !keys.some((key) => typeof key === 'string' && key.startsWith(CT_KEY_PREFIX))
}

/** Chromium's label as the main process writes it: one line, no control characters, bounded. */
export function cleanLabel(label: string): string {
  const [line] = label.split(/\r\n|\r|\n/)
  return line.replace(/\p{C}/gu, '').trim().slice(0, CT_LABEL_MAX)
}

/** How a label is compared, here and in the main process (`answerOf`'s `sameLabel`): cleaned,
 *  every whitespace run one space. What the person sees stays `cleanLabel`'s. */
export const labelKey = (label: string): string => cleanLabel(label).replace(/\s+/gu, ' ')

/** The bindings asked about: the ok ones, in order, the first `CT_BINDINGS_MAX`. */
export function okBindings(bindings: readonly PartBinding[]): string[] {
  return bindings.flatMap((b) => (b.kind === 'ok' ? [b.binding] : [])).slice(0, CT_BINDINGS_MAX)
}

function ctPortOf(binding: string): string | null {
  if (!binding.startsWith(CT_PORT_PREFIX)) return null
  const port = binding.slice(CT_PORT_PREFIX.length)
  return CT_PORT.test(port) ? port : null
}

const ctDevicesOf = (devices: readonly LocalCamera[], labels: readonly string[]): string[] => {
  const keys = new Set(labels.map(labelKey))
  return devices.filter((d) => keys.has(labelKey(d.label))).map((d) => d.deviceId)
}

function ctMatchedTie(
  binding: string,
  matched: readonly CtCamera[],
  devices: readonly LocalCamera[]
): CameraTie {
  if (matched.length === 0) return { kind: 'absent', port: ctPortOf(binding) }
  if (matched.length > 1) {
    const labels = matched.flatMap((c) => (c.label === null ? [] : [c.label]))
    const options = ctDevicesOf(devices, labels)
    return {
      kind: 'shared',
      options: options.length > 0 ? options : devices.map((d) => d.deviceId)
    }
  }
  const [camera] = matched
  if (camera.claims.length !== 1 || camera.label === null) return CANNOT_TELL
  const { label, port } = camera
  const ids = ctDevicesOf(devices, [label])
  if (ids.length === 0) return CANNOT_TELL
  if (ids.length > 1) return { kind: 'twins', port, options: ids }
  // one device of the label names this camera only when it is the one camera of that label
  // present (the lists may disagree, e.g. during an unplug): else the person is asked
  if (camera.sameLabel !== 1) return CANNOT_TELL
  const kind = binding.startsWith(CT_PORT_PREFIX) ? 'atPort' : 'here'
  return { kind, deviceId: ids[0], label, port }
}

function ctTieOne(
  binding: PartBinding,
  i: number,
  answer: CamerasHereAnswer | null,
  devices: readonly LocalCamera[] | null
): CameraTie {
  if (binding.kind === 'none') return UNTIED
  if (binding.kind === 'bad' || i >= CT_BINDINGS_MAX) return CANNOT_TELL
  if (answer === null || devices === null) return LOOKING
  if (!answer.ok) return UNKNOWN
  const matched = answer.cameras.filter((camera) => camera.claims.includes(i))
  return ctMatchedTie(binding.binding, matched, devices)
}

/** Each part's tie; `i` is a part's index among the ok bindings (the claim index). */
export function tieParts(
  bindings: readonly PartBinding[],
  answer: CamerasHereAnswer | null,
  devices: readonly LocalCamera[] | null
): CameraTie[] {
  const okBefore = (at: number): number =>
    bindings.slice(0, at).filter((b) => b.kind === 'ok').length
  return bindings.map((binding, at) => ctTieOne(binding, okBefore(at), answer, devices))
}

const ctFree = (pick: CameraPick | null, taken: ReadonlySet<string>): string | null =>
  pick !== null && !taken.has(pick.deviceId) ? pick.deviceId : null

const ctAmong = (device: string | null, options: readonly string[]): string | null =>
  device !== null && options.includes(device) ? device : null

/** A port tie's remembered pick confirms only the same camera: its device and its label. */
const ctConfirmed = (tie: { deviceId: string; label: string }, pick: CameraPick | null): boolean =>
  pick !== null && pick.deviceId === tie.deviceId && labelKey(pick.label) === labelKey(tie.label)

/** The device the part's runner opens: a serial tie always; a port tie once confirmed; else
 *  the person's pick when no other part holds it (among the options when there are some). */
export function streamDevice(
  tie: CameraTie,
  pick: CameraPick | null,
  taken: ReadonlySet<string>
): string | null {
  if (tie.kind === 'here') return tie.deviceId
  if (tie.kind === 'atPort') return ctConfirmed(tie, pick) ? tie.deviceId : null
  if (tie.kind === 'looking' || tie.kind === 'absent') return null
  const free = ctFree(pick, taken)
  if (tie.kind === 'twins' || tie.kind === 'shared') return ctAmong(free, tie.options)
  return free
}

/** The devices other parts' serial and port ties name, in this render (before they publish). */
export function tiedDevices(ties: ReadonlyMap<string, CameraTie>, partId: string): string[] {
  return [...ties].flatMap(([id, tie]) =>
    id !== partId && (tie.kind === 'here' || tie.kind === 'atPort') ? [tie.deviceId] : []
  )
}

/** A capture holds its camera only while it is opening or live (review r2, 3; r3, 1): an ended
 *  or failed one, earlier or later, holds nothing. */
const CT_HOLDING: ReadonlySet<string> = new Set(['opening', 'live'])

/** The device the entry's capture streams (opening or live), else null. */
const ctStreams = (entry: CameraStreamEntry | undefined): string | null =>
  typeof entry?.deviceId === 'string' && CT_HOLDING.has(entry.stream?.phase) ? entry.deviceId : null

/** This part's published device (`device`, streaming or dead) and whether its capture there
 *  ended or failed (`dead`). */
interface CtOwn {
  device: string | null
  dead: boolean
}

function ctOwn(entry: CameraStreamEntry | undefined): CtOwn {
  const device = typeof entry?.deviceId === 'string' ? entry.deviceId : null
  return { device, dead: device !== null && ctStreams(entry) === null }
}

/** The device an earlier part holds against this one. Published: the one it streams, unless
 *  this part's own capture there ended or failed (review r4, R2: it stays on it). Not published
 *  yet: the one it would open with nothing taken (review r2, 1: when a holder lets go, only the
 *  earliest waiting part takes it), unless this part has published that device. */
function ctEarlierHolds(entry: CameraStreamEntry, own: CtOwn): string | null {
  if (typeof entry.deviceId === 'string') {
    const device = ctStreams(entry)
    return own.dead && device === own.device ? null : device
  }
  const device = streamDevice(entry.tie ?? UNTIED, entry.pick, new Set())
  return device === own.device ? null : device
}

/** The device another part holds against this one. A later part: the one it streams, unless
 *  this part has published it (it streams it too and comes earlier, or its capture there is
 *  dead). */
function ctHeldBy(entry: CameraStreamEntry, isEarlier: boolean, own: CtOwn): string | null {
  if (isEarlier) return ctEarlierHolds(entry, own)
  const device = ctStreams(entry)
  return device === own.device ? null : device
}

/** What other parts hold against this one ("streams" is opening or live):
 *  - every other part's serial or port tie holds its device, whatever its phase;
 *  - another part that streams a device holds it, unless this part already has it: (a) this
 *    part streams it too and comes earlier (the earlier keeps it, the later yields), or (b) this
 *    part's own capture on that device ended or failed (it stays on it and holds nothing);
 *  - an earlier part with no device published yet holds the device it would open with nothing
 *    taken, unless that is the device this part has published (streaming or dead);
 *  - a capture that ended or failed holds nothing against any other part, earlier or later.
 *  So a part never takes a camera another streams, two waiting parts never both take a released
 *  one, a dead capture never moves or reopens by itself, and nothing flips (review r4, R2). */
export function takenDevices(
  entries: Readonly<Record<string, CameraStreamEntry>>,
  partId: string,
  earlier: readonly string[]
): string[] {
  const tied = Object.entries(entries).flatMap(([id, entry]) =>
    id !== partId && (entry.tie?.kind === 'here' || entry.tie?.kind === 'atPort')
      ? [entry.tie.deviceId]
      : []
  )
  const own = ctOwn(entries[partId])
  const opened = Object.entries(entries).flatMap(([id, entry]) => {
    const device = id === partId ? null : ctHeldBy(entry, earlier.includes(id), own)
    return device === null ? [] : [device]
  })
  return [...new Set([...tied, ...opened])].sort()
}

const ctRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)

const ctLabelOk = (label: unknown): label is string | null =>
  label === null || (typeof label === 'string' && label.length > 0 && cleanLabel(label) === label)

const ctClaimsOk = (claims: unknown, asked: number): claims is number[] =>
  Array.isArray(claims) &&
  claims.length > 0 &&
  claims.every(
    (c: unknown, k) =>
      Number.isInteger(c) &&
      (c as number) >= 0 &&
      (c as number) < asked &&
      (k === 0 || (c as number) > claims[k - 1])
  )

/** How many cameras present carry the label: 1 to the most cameras the main process lists. */
const ctSameLabelOk = (n: unknown): n is number =>
  Number.isSafeInteger(n) && (n as number) >= 1 && (n as number) <= CT_CAMERAS_MAX

function ctCamera(raw: unknown, asked: number): CtCamera | null {
  if (!ctRecord(raw)) return null
  const { label, port, claims, sameLabel } = raw
  if (!ctLabelOk(label) || typeof port !== 'string' || !CT_PORT.test(port)) return null
  if (!ctSameLabelOk(sameLabel)) return null
  return ctClaimsOk(claims, asked) ? { label, port, claims: [...claims], sameLabel } : null
}

/** The main process's answer, read strictly: anything malformed is `unreadable`, never thrown;
 *  only the known fields are kept. `asked` is how many bindings were asked about. */
export function decodeCamerasHere(raw: unknown, asked: number): CamerasHereAnswer {
  if (!ctRecord(raw)) return UNREADABLE
  if (raw.ok === false) {
    return CT_REASONS.has(raw.reason)
      ? ({ ok: false, reason: raw.reason } as CamerasHereAnswer)
      : UNREADABLE
  }
  const { cameras, unclaimed } = raw
  if (raw.ok !== true || !Array.isArray(cameras) || cameras.length > CT_CAMERAS_MAX)
    return UNREADABLE
  if (!Number.isSafeInteger(unclaimed) || (unclaimed as number) < 0) return UNREADABLE
  const read = cameras.map((camera: unknown) => ctCamera(camera, asked))
  if (read.some((camera) => camera === null)) return UNREADABLE
  return { ok: true, cameras: read as CtCamera[], unclaimed: unclaimed as number }
}
