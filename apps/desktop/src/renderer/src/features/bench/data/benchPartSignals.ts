/**
 * A part's signals (live-bench.md Appendix B): what a window's signal select lists. Live signals
 * come from the frames of the devices that resolved to the part; a signal the ring still holds
 * under one of the part's device keys, and a declared channel with no live series, are listed
 * too, marked `live: false`. Nothing here reads a value or detects anything.
 */
import type { BenchDeviceRecent, BenchSignalSeries } from '../../../lib/api/resources'
import type { PartSignal, PartView, PartViewChannel } from '../benchScreen.types'
import { partitionSignals } from '../primarySignals'
import { benchSampleRing } from './benchSampleRing'

/** The signals the ring holds a series for, for one device id. */
export type HeldSignals = (deviceId: string) => readonly string[]

const COMMANDED = 'commanded_'

/** The last segment of a channel name: `elbow.commanded_position` gives `commanded_position`. */
const lastSegment = (signal: string): string => signal.slice(signal.lastIndexOf('.') + 1)

/** `Position`, `Load ratio`: the quantity in sentence case, else the name itself. */
function quantityLabel(signal: string): string {
  const words = lastSegment(signal).toLowerCase().replaceAll('_', ' ').trim()
  return words === '' ? signal : words[0].toUpperCase() + words.slice(1)
}

function liveSignal(
  deviceId: string,
  series: BenchSignalSeries,
  channel: PartViewChannel | undefined
): PartSignal {
  return {
    deviceId,
    signal: series.signal,
    label: quantityLabel(series.signal),
    unit: channel?.unit ?? null,
    display: series.display ?? 'plot',
    range: series.range ?? null,
    role: series.display_role ?? null,
    live: true,
    commanded: null
  }
}

function declaredSignal(deviceId: string | null, channel: PartViewChannel): PartSignal {
  return {
    deviceId,
    signal: channel.name,
    label: quantityLabel(channel.name),
    unit: channel.unit,
    display: channel.display,
    range: channel.range,
    role: channel.role,
    live: false,
    commanded: null
  }
}

/** A signal the ring holds for the part that its config does not list and no device streams. */
function heldSignal(deviceId: string, signal: string): PartSignal {
  return {
    deviceId,
    signal,
    label: quantityLabel(signal),
    unit: null,
    display: 'plot',
    range: null,
    role: null,
    live: false,
    commanded: null
  }
}

const newestAt = (series: BenchSignalSeries): number => {
  const last = series.points[series.points.length - 1]
  const t = last ? Date.parse(last.timestamp) : Number.NaN
  return Number.isFinite(t) ? t : Number.NEGATIVE_INFINITY
}

/** One live series per signal name of the part: the device with the newest point, else the first. */
function newestPerSignal(
  view: PartView,
  devices: readonly BenchDeviceRecent[]
): (readonly [deviceId: string, series: BenchSignalSeries])[] {
  const chosen = new Map<string, readonly [string, BenchSignalSeries]>()
  for (const device of devices) {
    if (device.resolved_entity_id !== view.entity_id) continue
    for (const series of device.signals) {
      const known = chosen.get(series.signal)
      if (!known || newestAt(series) > newestAt(known[1]))
        chosen.set(series.signal, [device.device_id, series])
    }
  }
  return [...chosen.values()]
}

/** Each signal the ring holds under a device key of the part, on the first key that holds it. A
 * key a live device now resolves to another part holds nothing for the part; an unresolved device
 * (a sim alias the recent read cannot resolve) still does. */
function heldKeys(
  view: PartView,
  devices: readonly BenchDeviceRecent[],
  held: HeldSignals
): Map<string, string> {
  const elsewhere = new Set(
    devices
      .filter(
        (device) =>
          device.resolved_entity_id !== null && device.resolved_entity_id !== view.entity_id
      )
      .map((device) => device.device_id)
  )
  const keyOf = new Map<string, string>()
  for (const key of view.device_keys) {
    if (elsewhere.has(key)) continue
    for (const signal of held(key)) if (!keyOf.has(signal)) keyOf.set(signal, key)
  }
  return keyOf
}

/** Every live signal of the part (one per name), then every signal the ring still holds for it,
 * then every declared channel with neither (`live: false`). */
function listed(
  view: PartView,
  devices: readonly BenchDeviceRecent[],
  held: HeldSignals
): PartSignal[] {
  const channels = new Map(view.channels.map((channel) => [channel.name, channel]))
  const live = newestPerSignal(view, devices).map(([deviceId, series]) =>
    liveSignal(deviceId, series, channels.get(series.signal))
  )
  const streaming = new Set(live.map((entry) => entry.signal))
  const keyOf = heldKeys(view, devices, held)
  const kept = [...keyOf]
    .filter(([signal]) => !streaming.has(signal))
    .map(([signal, key]) => {
      const channel = channels.get(signal)
      return channel ? declaredSignal(key, channel) : heldSignal(key, signal)
    })
  const silent = view.channels
    .filter(
      (channel) => channel.declared && !streaming.has(channel.name) && !keyOf.has(channel.name)
    )
    .map((channel) => declaredSignal(view.device_keys[0] ?? null, channel))
  return [...live, ...kept, ...silent]
}

/** The measured signal a `commanded_<q>` signal is drawn under, else null. */
function measuredName(signal: string): string | null {
  const segment = lastSegment(signal)
  if (!segment.startsWith(COMMANDED) || segment.length === COMMANDED.length) return null
  return signal.slice(0, signal.length - segment.length) + segment.slice(COMMANDED.length)
}

/** A `commanded_<q>` entry becomes the `commanded` of the part's `<q>` entry, when it has one. */
function paired(entries: readonly PartSignal[]): PartSignal[] {
  const commandedBy = new Map<PartSignal, string>()
  const taken = new Set<PartSignal>()
  for (const entry of entries) {
    const measured = measuredName(entry.signal)
    if (measured === null) continue
    const twins = entries.filter((other) => other.signal === measured)
    const twin = twins.find((other) => other.deviceId === entry.deviceId) ?? twins[0]
    if (!twin || commandedBy.has(twin)) continue
    commandedBy.set(twin, entry.signal)
    taken.add(entry)
  }
  return entries
    .filter((entry) => !taken.has(entry))
    .map((entry) => ({ ...entry, commanded: commandedBy.get(entry) ?? null }))
}

/** Two entries that would share a label keep their full channel names instead. */
function labelled(entries: readonly PartSignal[]): PartSignal[] {
  const uses = new Map<string, number>()
  entries.forEach((entry) => uses.set(entry.label, (uses.get(entry.label) ?? 0) + 1))
  return entries.map((entry) =>
    (uses.get(entry.label) ?? 0) > 1 ? { ...entry, label: entry.signal } : entry
  )
}

/** The primary role first, then the part view's channel order, then the name. */
function ordered(view: PartView, entries: readonly PartSignal[]): PartSignal[] {
  const place = new Map(view.channels.map((channel, index) => [channel.name, index]))
  const rank = (entry: PartSignal): number => place.get(entry.signal) ?? Number.MAX_SAFE_INTEGER
  const sorted = [...entries].sort((a, b) => rank(a) - rank(b) || a.signal.localeCompare(b.signal))
  const rows = sorted.map((entry) => ({
    series: { signal: entry.signal, display_role: entry.role },
    entry
  }))
  const { primary, diagnostics } = partitionSignals(rows)
  return [...primary, ...diagnostics].map((row) => row.entry)
}

/** `held` lists the signals the ring holds a series for, per device; it defaults to the ring. */
export function resolvePartSignals(
  view: PartView,
  devices: readonly BenchDeviceRecent[],
  held: HeldSignals = benchSampleRing.signals
): PartSignal[] {
  return ordered(view, labelled(paired(listed(view, devices, held))))
}
