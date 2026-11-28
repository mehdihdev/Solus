/**
 * The one order of the names the bench lists (live-bench.md §4, §7, §10): numbers inside a name
 * count as numbers, so `servo 2` comes before `servo 10` and `F2` before `F10`; case is ignored.
 */
const NAMES = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' })

/** Two names in natural order (an `Array.sort` comparator). */
export const compareNames = (a: string, b: string): number => NAMES.compare(a, b)

/** A robot's parts by name in natural order, ties by id; a new array, the input left alone. */
export function inPartOrder<T>(
  items: readonly T[],
  nameOf: (item: T) => string,
  idOf: (item: T) => string
): T[] {
  return [...items].sort((a, b) => {
    const byName = compareNames(nameOf(a), nameOf(b))
    if (byName !== 0) return byName
    const [x, y] = [idOf(a), idOf(b)]
    return x === y ? 0 : x < y ? -1 : 1
  })
}
