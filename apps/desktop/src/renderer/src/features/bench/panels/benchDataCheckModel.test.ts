// SOLUSDEV-330 P2-20: the Data check chips (live-bench.md §6, "Data check"): every chip comes from
// the checks read, the session's links and the open findings, never from a renderer rule.
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'
import type { Finding } from '../../../lib/api/findings'
import type { SessionLink, WindowKind } from '../benchScreen.types'
import type { PartCheck, UnmetNeed } from '../data/benchChecksApi'
import {
  anyReference,
  dataCheckChips,
  setAsideLine,
  unmetLines,
  type DataCheckChip
} from './benchDataCheckModel'

const ELBOW = '00000000-0000-4000-8000-000000000012'
const ROOT = '00000000-0000-4000-8000-000000000010'

const check = (extra: Partial<PartCheck> = {}): PartCheck => ({
  part_id: ELBOW,
  root_id: ROOT,
  channels: [
    { name: 'elbow.position', unit: 'deg' },
    { name: 'elbow.current', unit: 'A' }
  ],
  references: [
    { channel: null, quantity: 'position', slot: 'rate', source: 'config', judged: true }
  ],
  unmet: [],
  dropped: { off_unit: [], future: [] },
  rules_skipped: 0,
  truncated: false,
  ...extra
})
const link = (dropped: number | null): SessionLink => ({
  source: 'serial:ttyUSB0',
  device_ref: 'serial:ttyUSB0',
  label: null,
  carrier: 'serial',
  status: 'connected',
  rate_hz: 50,
  packets: 500,
  dropped,
  lost_pct: dropped === null ? null : 0,
  last_at: '2026-11-18T10:00:02Z',
  resolved: true,
  brain_id: null,
  delay_ms: null,
  resets: 0,
  wraps: 0,
  clock: null
})
const need = (rule_id: string, extra: Partial<UnmetNeed> = {}): UnmetNeed => ({
  rule_id,
  kind: 'fact',
  name: 'expected rate',
  set_in: "the part's config",
  text: "expected rate (set it in the part's config)",
  ...extra
})
const finding = (rule_id: string, extra: Partial<Finding> = {}): Finding => ({
  id: 'fa',
  rule_id,
  severity: 'warning',
  source: 'observer',
  status: 'open',
  headline: 'elbow streams off its expected rate',
  explanation: '',
  detail: null,
  subjects: [ELBOW],
  evidence: {},
  count: 1,
  first_seen: '2026-11-18T10:00:00Z',
  last_seen: '2026-11-18T10:00:00Z',
  matrix_cell: null,
  domain: null,
  dismissed_until: null,
  created_at: '2026-11-18T10:00:00Z',
  updated_at: '2026-11-18T10:00:00Z',
  ...extra
})

const chip = (chips: DataCheckChip[], key: DataCheckChip['key']): DataCheckChip | undefined =>
  chips.find((entry) => entry.key === key)

describe('dataCheckChips: units, references and drops', () => {
  it('reads Units known when every channel has a unit, else counts the missing ones', () => {
    expect(chip(dataCheckChips([check()], [], []), 'units')).toMatchObject({
      label: 'Units known',
      look: 'met'
    })
    const missing = check({
      channels: [
        { name: 'elbow.position', unit: null },
        { name: 'elbow.current', unit: null },
        { name: 'elbow.load', unit: '%' }
      ]
    })
    expect(chip(dataCheckChips([missing], [], []), 'units')).toMatchObject({
      label: 'Unit missing on 2 signals',
      look: 'problem'
    })
  })

  it('draws no units chip when no channel was checked', () => {
    expect(chip(dataCheckChips([check({ channels: [] })], [], []), 'units')).toBeUndefined()
    expect(dataCheckChips([], [], [])).toEqual([
      { key: 'rate', look: 'unchecked', label: 'Rate not checked', findingId: null },
      { key: 'drops', look: 'unchecked', label: 'Drops not counted', findingId: null }
    ])
  })

  it('reads No reference yet when a part has no reference, and nothing when all have one', () => {
    const bare = check({ part_id: ROOT, references: [] })
    expect(chip(dataCheckChips([check(), bare], [], []), 'reference')).toMatchObject({
      label: 'No reference yet',
      look: 'unchecked'
    })
    expect(chip(dataCheckChips([check()], [], []), 'reference')).toBeUndefined()
  })

  it('reads the drops from the links: none, a count, or not counted', () => {
    expect(chip(dataCheckChips([], [link(0), link(0)], []), 'drops')).toMatchObject({
      label: 'No drops',
      look: 'met'
    })
    expect(chip(dataCheckChips([], [link(1), link(2)], []), 'drops')).toMatchObject({
      label: '3 dropped',
      look: 'problem'
    })
    expect(chip(dataCheckChips([], [link(0), link(null)], []), 'drops')).toMatchObject({
      label: 'Drops not counted',
      look: 'unchecked'
    })
    expect(chip(dataCheckChips([], [], []), 'drops')?.label).toBe('Drops not counted')
  })
})

describe('dataCheckChips: the rate chip and the looks', () => {
  it('reads Rate steady only with a rate reference, no unmet rate row and no rate finding', () => {
    expect(chip(dataCheckChips([check()], [], []), 'rate')).toMatchObject({
      label: 'Rate steady',
      look: 'met'
    })
  })

  it('reads Rate not checked with no check, no rate reference or an unmet rate row', () => {
    const notChecked = { label: 'Rate not checked', look: 'unchecked', findingId: null }
    expect(chip(dataCheckChips([], [], []), 'rate')).toMatchObject(notChecked)
    const limitOnly = check({
      references: [
        { channel: null, quantity: 'position', slot: 'limit', source: 'config', judged: true }
      ]
    })
    expect(chip(dataCheckChips([limitOnly], [], []), 'rate')).toMatchObject(notChecked)
    for (const rule of ['rate_drift', 'stream_gap']) {
      const unmet = check({ unmet: [need(rule)] })
      expect(chip(dataCheckChips([check({ part_id: ROOT }), unmet], [], []), 'rate')).toMatchObject(
        notChecked
      )
    }
  })

  it('reads Rate not checked while the findings are not known, and still shows a read finding', () => {
    expect(chip(dataCheckChips([check()], [], [], false), 'rate')).toMatchObject({
      label: 'Rate not checked',
      look: 'unchecked'
    })
    expect(chip(dataCheckChips([check()], [], [finding('rate_drift')], false), 'rate')).toEqual({
      key: 'rate',
      look: 'problem',
      label: null,
      findingId: 'fa'
    })
  })

  it('makes the rate chip a problem that carries the open finding of those rules', () => {
    for (const rule of ['rate_drift', 'stream_gap']) {
      expect(chip(dataCheckChips([check()], [], [finding(rule)]), 'rate')).toEqual({
        key: 'rate',
        look: 'problem',
        label: null,
        findingId: 'fa'
      })
    }
    expect(chip(dataCheckChips([check()], [], [finding('position_drift')]), 'rate')?.label).toBe(
      'Rate steady'
    )
    const resolved = finding('rate_drift', { status: 'resolved' })
    expect(chip(dataCheckChips([check()], [], [resolved]), 'rate')?.look).toBe('met')
  })

  it('gives every chip one of the three looks', () => {
    const chips = dataCheckChips(
      [check({ references: [], channels: [{ name: 'x', unit: null }] })],
      [link(4)],
      [finding('stream_gap')]
    )
    expect(chips.map((entry) => entry.look)).toEqual(['problem', 'problem', 'problem', 'unchecked'])
    for (const entry of chips) expect(['met', 'unchecked', 'problem']).toContain(entry.look)
  })

  it('compares no sample with any bound', () => {
    expect(dataCheckChips.length).toBe(3)
    const source = fs.readFileSync(
      path.join(path.dirname(fileURLToPath(import.meta.url)), 'benchDataCheckModel.ts'),
      'utf8'
    )
    expect(source).not.toMatch(/\.(lo|hi|v)\b/)
    expect(source).not.toMatch(/benchSampleRing|useBenchSeries/)
  })
})

describe('anyReference', () => {
  it('is true when some part has a reference', () => {
    expect(anyReference([check({ references: [] }), check()])).toBe(true)
    expect(anyReference([check({ references: [] })])).toBe(false)
    expect(anyReference([])).toBe(false)
  })
})

describe('unmetLines', () => {
  const needs = check({
    unmet: [
      need('rate_drift'),
      need('stream_gap', { kind: 'channel', name: 'position', text: 'position channel' }),
      need('joint_slip', { kind: 'relation', name: 'drives', text: 'drives relation' })
    ]
  })

  it('lists every unmet need with its own sentence in Guide mode', () => {
    expect(unmetLines([needs], 'Guide')).toEqual([
      "expected rate (set it in the part's config)",
      'position channel',
      'drives relation'
    ])
  })

  it('lists every unmet need in the terse form in Expert mode', () => {
    expect(unmetLines([needs], 'Expert')).toEqual([
      'rate_drift · no expected rate',
      'stream_gap · no position channel',
      'joint_slip · no drives relation'
    ])
  })

  it('lists a need two parts share once', () => {
    expect(unmetLines([needs, { ...needs, part_id: ROOT }], 'Expert')).toHaveLength(3)
    expect(unmetLines([check()], 'Guide')).toEqual([])
  })

  it('draws the names the server writes in backticks as plain text, in both modes (entry 236)', () => {
    const velocity = need('tracking_error_stall', {
      name: '`velocity.limit`',
      text: "velocity.limit (set it in the part's limits (`velocity_max`) in the part's config)"
    })
    const marked = check({ unmet: [velocity] })
    expect(unmetLines([marked], 'Guide')).toEqual([
      "velocity.limit (set it in the part's limits (velocity_max) in the part's config)"
    ])
    expect(unmetLines([marked], 'Expert')).toEqual(['tracking_error_stall · no velocity.limit'])
  })

  it('keeps a lone backtick, which marks nothing', () => {
    const odd = check({ unmet: [need('rate_drift', { text: 'the ` sign stays' })] })
    expect(unmetLines([odd], 'Guide')).toEqual(['the ` sign stays'])
  })
})

// SOLUSDEV-330 P5B-09: at most one quiet line for the rules set aside (spec 1.2, decision 33).
describe('setAsideLine', () => {
  const CAM = '00000000-0000-4000-8000-000000000021'
  const CAM_TWO = '00000000-0000-4000-8000-000000000022'
  const LIDAR = '00000000-0000-4000-8000-000000000023'
  const kinds = new Map<string, WindowKind>([
    [ELBOW, 'actuator'],
    [ROOT, 'imu'],
    [CAM, 'camera'],
    [CAM_TWO, 'camera'],
    [LIDAR, 'lidar']
  ])
  const CAMERA_LINE = "Actuator checks don't apply to cameras."
  const LIDAR_LINE = "Actuator checks don't apply to lidars."

  it('says the camera line for one camera, and the same one line for two', () => {
    expect(setAsideLine([check({ part_id: CAM, set_aside: 11 })], kinds)).toBe(CAMERA_LINE)
    const two = [check({ part_id: CAM, set_aside: 11 }), check({ part_id: CAM_TWO, set_aside: 3 })]
    expect(setAsideLine(two, kinds)).toBe(CAMERA_LINE)
  })

  it('says the lidar line only when no camera has any set aside', () => {
    const lidar = check({ part_id: LIDAR, set_aside: 13 })
    expect(setAsideLine([lidar], kinds)).toBe(LIDAR_LINE)
    expect(setAsideLine([lidar, check({ part_id: CAM, set_aside: 0 })], kinds)).toBe(LIDAR_LINE)
    expect(setAsideLine([lidar, check({ part_id: CAM, set_aside: 1 })], kinds)).toBe(CAMERA_LINE)
  })

  it('says nothing for an actuator, an IMU or a scalar part, whatever their count', () => {
    const scalar = '00000000-0000-4000-8000-000000000024'
    const others = new Map<string, WindowKind>([...kinds, [scalar, 'scalar']])
    const checks = [
      check({ part_id: ELBOW, set_aside: 1 }),
      check({ part_id: ROOT, set_aside: 13 }),
      check({ part_id: scalar, set_aside: 256 })
    ]
    expect(setAsideLine(checks, others)).toBeNull()
  })

  it('says nothing when no part sets anything aside or the key is absent', () => {
    expect(setAsideLine([], kinds)).toBeNull()
    expect(setAsideLine([check({ part_id: CAM })], kinds)).toBeNull()
    expect(setAsideLine([check({ part_id: CAM, set_aside: 0 })], kinds)).toBeNull()
  })

  it('says nothing for a part whose kind is not known', () => {
    expect(setAsideLine([check({ part_id: CAM, set_aside: 11 })], new Map())).toBeNull()
  })
})
