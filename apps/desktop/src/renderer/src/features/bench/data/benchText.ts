/**
 * The one string cap of the bench's decoders (live-bench.md Appendix B): `min` to `max` code
 * points, counted as the server counts (an emoji is one, not two UTF-16 units). A string past
 * twice the cap in UTF-16 units is refused before it is split.
 */
export function withinCodePoints(value: unknown, max: number, min = 1): value is string {
  if (typeof value !== 'string' || value.length > 2 * max) return false
  const points = Array.from(value).length
  return points >= min && points <= max
}
