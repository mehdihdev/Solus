// SOLUSDEV-326 P4 (Design B5): at most one badge in a canvas card's title row.
export type CardBadge = 'source changed' | 'brain' | 'live'

export interface CardBadgeFacts {
  /** Its source changed (the Live Bench branch writes it). */
  sourceChanged?: boolean
  /** A hardware brain (P9 adds KiCad boards). */
  brain?: boolean
  /** Telemetry from it in the last 15 s. */
  live?: boolean
}

/** One badge per node, by priority: source changed, then brain, then live. */
export function cardBadge({ sourceChanged, brain, live }: CardBadgeFacts): CardBadge | null {
  if (sourceChanged) return 'source changed'
  if (brain) return 'brain'
  return live ? 'live' : null
}
