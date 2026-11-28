// SOLUSDEV-330 P2-20: the Data check window (live-bench.md §6, "Data check"): chips in three looks,
// the no-reference sentence, the before-anything line, and every unmet need in both SOL modes. The
// checks, links and findings come in as props: the window reads nothing itself.
import { act, cleanup, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from 'vitest'
import { api } from '../../../lib/api/client'
import type { Finding } from '../../../lib/api/findings'
import { useSettingsStore } from '../../../store/settingsStore'
import type { SessionLink, WindowKind } from '../benchScreen.types'
import type { PartCheck } from '../data/benchChecksApi'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import { DataCheckWindow, type DataCheckWindowProps } from './DataCheckWindow'

const ELBOW = '00000000-0000-4000-8000-000000000012'
const ROOT = '00000000-0000-4000-8000-000000000010'
const HEADLINE = 'elbow streams off its expected rate'

const check = (extra: Partial<PartCheck> = {}): PartCheck => ({
  part_id: ELBOW,
  root_id: ROOT,
  channels: [{ name: 'elbow.position', unit: 'deg' }],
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
  lost_pct: null,
  last_at: '2026-11-18T10:00:02Z',
  resolved: true,
  brain_id: null,
  delay_ms: null,
  resets: 0,
  wraps: 0,
  clock: null
})
const rateFinding: Finding = {
  id: 'fa',
  rule_id: 'rate_drift',
  severity: 'warning',
  source: 'observer',
  status: 'open',
  headline: HEADLINE,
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
  updated_at: '2026-11-18T10:00:00Z'
}
const NEEDY = check({
  part_id: ROOT,
  references: [],
  unmet: [
    {
      rule_id: 'rate_drift',
      kind: 'fact',
      name: 'expected rate',
      set_in: "the part's config",
      text: "expected rate (set it in the part's config)"
    },
    {
      rule_id: 'joint_slip',
      kind: 'channel',
      name: 'position',
      set_in: null,
      text: 'position channel'
    }
  ]
})

const show = (props: Partial<DataCheckWindowProps> = {}): void => {
  render(
    <DataCheckWindow
      checks={[check()]}
      assessed
      links={[link(0)]}
      findings={[]}
      span={3}
      {...props}
    />
  )
}
const chipOf = (text: string): HTMLElement => {
  const chip = screen.getByText(text).closest('li')
  if (!chip) throw new Error(`no chip for ${text}`)
  return chip
}

let request: MockInstance<typeof api.request>
beforeEach(() => {
  request = vi.spyOn(api, 'request')
  act(() => {
    useSettingsStore.setState({ solMode: 'Guide' })
    useBenchFindingFocusStore.getState().resetScope()
    useBenchFindingFocusStore.getState().setFindings([{ id: 'fa', at: 1 }])
  })
})
afterEach(() => {
  request.mockRestore()
})

describe('DataCheckWindow', () => {
  it('is a frame titled Data check with the checks kind word', () => {
    show()
    const frame = screen.getByRole('region', { name: 'Data check' })
    expect(frame).toHaveAttribute('data-kind', 'datacheck')
    expect(frame).toHaveAttribute('data-span', '3')
    expect(within(frame).getByText('checks')).toBeInTheDocument()
  })

  it('draws the chips with their three looks', () => {
    show({ checks: [check(), check({ part_id: ROOT, references: [] })], links: [link(3)] })
    expect(chipOf('Rate steady')).toHaveAttribute('data-look', 'met')
    expect(chipOf('Units known')).toHaveAttribute('data-look', 'met')
    expect(chipOf('No reference yet')).toHaveAttribute('data-look', 'unchecked')
    expect(chipOf('3 dropped')).toHaveAttribute('data-look', 'problem')
  })

  it('shows the tag on a problem chip, never the headline', () => {
    show({ findings: [rateFinding] })
    const tag = screen.getByRole('button', { name: 'Finding F1' })
    expect(tag.closest('li')).toHaveAttribute('data-look', 'problem')
    expect(screen.queryByText(HEADLINE)).toBeNull()
    expect(screen.queryByText('Rate steady')).toBeNull()
  })

  it('says the no-reference sentence only when no part has a reference', () => {
    const sentence =
      'There is no expected value to compare against. A datasheet or a first recorded session would give one.'
    show({ checks: [NEEDY] })
    expect(screen.getByText(sentence)).toBeInTheDocument()
  })

  it('leaves the no-reference sentence out while some part has one', () => {
    show({ checks: [check(), NEEDY] })
    expect(screen.queryByText(/There is no expected value/)).toBeNull()
  })

  it('says nothing can be checked before the first assessment', () => {
    show({ assessed: false, checks: [] })
    expect(
      screen.getByText('Nothing has arrived yet, so nothing can be checked.')
    ).toBeInTheDocument()
    expect(screen.queryByRole('listitem')).toBeNull()
  })

  it('lists every unmet need with its own sentence in Guide mode', () => {
    show({ checks: [check(), NEEDY] })
    const needs = screen.getByRole('list', { name: 'Cannot be checked yet' })
    expect(
      within(needs)
        .getAllByRole('listitem')
        .map((item) => item.textContent)
    ).toEqual(["expected rate (set it in the part's config)", 'position channel'])
  })

  it('lists every unmet need in the terse form in Expert mode', () => {
    act(() => {
      useSettingsStore.setState({ solMode: 'Expert' })
    })
    show({ checks: [check(), NEEDY] })
    const needs = screen.getByRole('list', { name: 'Cannot be checked yet' })
    expect(
      within(needs)
        .getAllByRole('listitem')
        .map((item) => item.textContent)
    ).toEqual(['rate_drift · no expected rate', 'joint_slip · no position channel'])
  })

  it('draws no "Cannot be checked yet" list when every need is met', () => {
    show()
    expect(screen.queryByText('Cannot be checked yet')).toBeNull()
  })

  it('reads nothing itself', () => {
    show({ checks: [check(), NEEDY], findings: [rateFinding] })
    expect(request).not.toHaveBeenCalled()
  })
})

describe('DataCheckWindow: what could not be read', () => {
  it('says the checks could not be read, never that nothing arrived', () => {
    show({ assessed: false, checks: [], failed: true })
    expect(screen.getByText('The checks could not be read.')).toHaveClass('bench-check__line')
    expect(screen.queryByText(/Nothing has arrived yet/)).toBeNull()
  })

  it('still says nothing arrived before the first assessment when no read failed', () => {
    show({ assessed: false, checks: [], failed: false })
    expect(
      screen.getByText('Nothing has arrived yet, so nothing can be checked.')
    ).toBeInTheDocument()
    expect(screen.queryByText('The checks could not be read.')).toBeNull()
  })

  it('never reads Rate steady while the findings are not known', () => {
    show({ findingsKnown: false })
    expect(chipOf('Rate not checked')).toHaveAttribute('data-look', 'unchecked')
    expect(screen.queryByText('Rate steady')).toBeNull()
  })
})

// SOLUSDEV-330 P5B-09: at most one quiet line for the rules set aside (spec 1.2, decision 33).
describe('DataCheckWindow: the rules set aside', () => {
  const CAM = '00000000-0000-4000-8000-000000000021'
  const CAM_TWO = '00000000-0000-4000-8000-000000000022'
  const LIDAR = '00000000-0000-4000-8000-000000000023'
  const SCALAR = '00000000-0000-4000-8000-000000000024'
  const partKinds = new Map<string, WindowKind>([
    [ELBOW, 'actuator'],
    [ROOT, 'imu'],
    [CAM, 'camera'],
    [CAM_TWO, 'camera'],
    [LIDAR, 'lidar'],
    [SCALAR, 'scalar']
  ])
  const CAMERA_LINE = "Actuator checks don't apply to cameras."
  const LIDAR_LINE = "Actuator checks don't apply to lidars."
  const camera = check({ part_id: CAM, set_aside: 11, unmet: NEEDY.unmet })
  const asideLines = (): HTMLElement[] => screen.queryAllByText(/^Actuator checks don't apply/)

  it('says the camera line once for one camera, quietly, after the unmet list', () => {
    show({ checks: [camera], partKinds })
    const [line] = asideLines()
    expect(asideLines()).toHaveLength(1)
    expect(line).toHaveTextContent(CAMERA_LINE)
    expect(line).toHaveClass('bench-check__line')
    const needs = screen.getByRole('list', { name: 'Cannot be checked yet' })
    expect(needs.compareDocumentPosition(line) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('still says one line for two cameras, and in Expert mode the same words', () => {
    act(() => {
      useSettingsStore.setState({ solMode: 'Expert' })
    })
    show({ checks: [camera, check({ part_id: CAM_TWO, set_aside: 11 })], partKinds })
    expect(asideLines().map((line) => line.textContent)).toEqual([CAMERA_LINE])
  })

  it('says it also when nothing is unmet', () => {
    show({ checks: [check({ part_id: CAM, set_aside: 11 })], partKinds })
    expect(screen.queryByText('Cannot be checked yet')).toBeNull()
    expect(asideLines().map((line) => line.textContent)).toEqual([CAMERA_LINE])
  })

  it('says the lidar line only when no camera has any set aside', () => {
    const lidar = check({ part_id: LIDAR, set_aside: 13 })
    show({ checks: [lidar, check({ part_id: CAM, set_aside: 0 })], partKinds })
    expect(asideLines().map((line) => line.textContent)).toEqual([LIDAR_LINE])
  })

  it('says nothing for an actuator, an IMU or a scalar part, whatever their count', () => {
    const checks = [
      check({ part_id: ELBOW, set_aside: 1 }),
      check({ part_id: ROOT, set_aside: 13 }),
      check({ part_id: SCALAR, set_aside: 256 })
    ]
    show({ checks, partKinds })
    expect(asideLines()).toEqual([])
  })

  it('says nothing before the first assessment or with no part kinds given', () => {
    show({ assessed: false, checks: [], partKinds })
    expect(asideLines()).toEqual([])
    cleanup()
    show({ checks: [camera] })
    expect(asideLines()).toEqual([])
  })

  it('keeps the line with the last good checks when a later read fails', () => {
    show({ checks: [camera], partKinds, failed: true })
    expect(asideLines().map((line) => line.textContent)).toEqual([CAMERA_LINE])
    expect(screen.queryByText('The checks could not be read.')).toBeNull()
  })
})

describe('DataCheckWindow: the server’s need text (entry 236)', () => {
  it('shows no backtick of the server’s need text', () => {
    const marked = check({
      part_id: ROOT,
      unmet: [
        {
          rule_id: 'tracking_error_stall',
          kind: 'fact',
          name: 'velocity.limit',
          set_in: "the part's limits (`velocity_max`)",
          text: "velocity.limit (set it in the part's limits (`velocity_max`) in the part's config)"
        }
      ]
    })
    show({ checks: [check(), marked] })
    const needs = screen.getByRole('list', { name: 'Cannot be checked yet' })
    expect(needs).toHaveTextContent('velocity_max')
    expect(document.body.textContent).not.toContain('`')
  })
})
