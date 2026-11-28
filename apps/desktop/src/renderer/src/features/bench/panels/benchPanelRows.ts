/**
 * The panels' row helpers (live-bench.md §6, "Raw channels" and "Topology"), apart from the
 * windows that draw them: the raw rows of the devices that resolve to no part, and whether a link
 * carries a part.
 */
import type { BenchDeviceRecent } from '../../../lib/api/resources'
import type { PartView, SessionLink } from '../benchScreen.types'
import type { RawChannelRow } from './RawChannelsWindow'

/** The most rows the window lists; the stream bounds unresolved devices long before this. */
const MAX_RAW_ROWS = 128
/** A part's device key below its board's ref (`hardware/config.py:PART_SEPARATOR`). */
const PART_SEPARATOR = '/'

/** Every signal of a device that resolves to no part, in stream order. */
export function rawChannelRows(devices: readonly BenchDeviceRecent[]): RawChannelRow[] {
  return devices
    .filter((device) => device.resolved_entity_id === null)
    .flatMap((device) =>
      device.signals.map((series) => ({ deviceId: device.device_id, signal: series.signal }))
    )
    .slice(0, MAX_RAW_ROWS)
}

/** True when a device key is the link's source or sits under it. */
const linkCarriesKey = (link: SessionLink, key: string): boolean =>
  key === link.source || key.startsWith(link.source + PART_SEPARATOR)

/** True when one of the part's device keys is the link's source or sits under it. */
export function linkCarries(link: SessionLink, view: PartView): boolean {
  return view.device_keys.some((key) => linkCarriesKey(link, key))
}
