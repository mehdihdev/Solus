// SOLUSDEV-330 P5C review round 1 (finding 11): the add menu's line "cameras not tied to a part
// you can see" shows only once the part views were read and the read did not fail; before
// that every camera would read as untied. Pure model: no camera, no bridge.
import { describe, expect, it } from 'vitest'
import { BENCH_COPY } from '../benchCopy.constants'
import type { CamerasHereAnswer } from '../media/cameraTie'
import { buildAddMenu, type AddMenuInput } from './benchAddMenuModel'

const R1_NOW = Date.parse('2026-11-23T12:00:00Z')
const R1_TWO: CamerasHereAnswer = { ok: true, cameras: [], unclaimed: 2 }

const r1Untied = (extra: Partial<AddMenuInput>): string | null =>
  buildAddMenu({
    views: [],
    items: [],
    runs: [],
    now: R1_NOW,
    cameraHere: { any: true, answer: R1_TWO, bindings: [] },
    ...extra
  }).untied

describe('the untied cameras line waits for the part views (finding 11)', () => {
  it('is null while the part views were not read, or their read failed', () => {
    expect(r1Untied({ viewsRead: false })).toBeNull()
    expect(r1Untied({})).toBeNull()
  })

  it('an empty bench whose views were read still counts the cameras', () => {
    expect(r1Untied({ viewsRead: true })).toBe(BENCH_COPY.menu.camerasUntied(2))
  })
})
