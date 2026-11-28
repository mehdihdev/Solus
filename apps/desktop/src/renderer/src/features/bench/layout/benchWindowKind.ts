/**
 * The derived window kind of a part (live-bench.md Appendix B). Pure and deterministic: it reads
 * channel names and displays only, never a category, a role or a model name, and is never stored.
 */
import type { WindowKind } from '../benchScreen.types'

export interface KindChannel {
  name: string
  display?: string | null
}

const COMMANDED_PREFIX = 'commanded_'
const AXIS_SUFFIX = /_[xyzw]$/
const ATTITUDE = new Set(['roll', 'pitch', 'yaw', 'orientation', 'quat'])
const LIDAR_DISPLAYS = new Set(['scan', 'points'])

/** The text after the last `.`, lower-cased, without a leading `commanded_` and one axis suffix. */
export function channelQuantity(name: string): string {
  const last = name.slice(name.lastIndexOf('.') + 1).toLowerCase()
  const bare = last.startsWith(COMMANDED_PREFIX) ? last.slice(COMMANDED_PREFIX.length) : last
  return bare.replace(AXIS_SUFFIX, '')
}

function isImu(displays: ReadonlySet<string>, quantities: ReadonlySet<string>): boolean {
  if (displays.has('orientation')) return true
  if ([...quantities].some((q) => ATTITUDE.has(q))) return true
  return quantities.has('accel') && quantities.has('gyro')
}

export function deriveWindowKind(channels: readonly KindChannel[]): WindowKind {
  const displays = new Set(channels.map((c) => c.display ?? ''))
  const quantities = new Set(channels.map((c) => channelQuantity(c.name)))
  if (displays.has('video')) return 'camera'
  if ([...displays].some((d) => LIDAR_DISPLAYS.has(d))) return 'lidar'
  if (isImu(displays, quantities)) return 'imu'
  if (displays.has('angle') || quantities.has('position')) return 'actuator'
  return 'scalar'
}
