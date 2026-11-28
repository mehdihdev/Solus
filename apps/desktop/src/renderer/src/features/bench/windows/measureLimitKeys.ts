/**
 * The measure limit keys a camera or lidar part is missing (SOLUSDEV-330 P5, live-bench.md §6;
 * decision 25), read from its check: the `sensor_out_of_range` fact needs `<quantity>.limit` of a
 * stream measure, mapped to that quantity's config keys. `MeasureLimitForm` asks for them.
 */
import type { MeasureLimitKey } from '../benchScreen.types'
import type { PartCheck, UnmetNeed } from '../data/benchChecksApi'

const MLK_RULE = 'sensor_out_of_range'
const MLK_SLOT = '.limit'
/** Each measure's config keys (spec 1.8 `MEASURE_KEYS`), by quantity. */
const MLK_KEYS: ReadonlyMap<string, readonly MeasureLimitKey[]> = new Map([
  ['frame_rate', ['frame_rate_min_hz']],
  ['brightness', ['brightness_min_pct', 'brightness_max_pct']],
  ['closest_range', ['closest_range_min_m']]
])
const MLK_ORDER: readonly MeasureLimitKey[] = [...MLK_KEYS.values()].flat()

function mlkKeysOf(need: UnmetNeed): readonly MeasureLimitKey[] {
  if (need.rule_id !== MLK_RULE || need.kind !== 'fact' || !need.name.endsWith(MLK_SLOT)) return []
  return MLK_KEYS.get(need.name.slice(0, -MLK_SLOT.length)) ?? []
}

/** The measure limit keys a part's check lists as unmet, each once, in config order. */
export function unmetLimitKeys(check: PartCheck | undefined): MeasureLimitKey[] {
  const keys = new Set((check?.unmet ?? []).flatMap(mlkKeysOf))
  return MLK_ORDER.filter((key) => keys.has(key))
}
